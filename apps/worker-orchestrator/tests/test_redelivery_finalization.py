"""What a delivery that never reached the provider leaves behind: quota exposure and failure record."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from billiard.exceptions import SoftTimeLimitExceeded
from creator_provider.exceptions import ProviderTimeoutError
from creator_service.actionable_errors import failure_summary_from_code
from creator_service.postgres_task_tracking_storage import PostgresTaskTrackingStorage
from creator_service.postgres_usage_storage import PostgresUsageStorage
from creator_service.usage_service import InMemoryUsageStorage, UsageService
from tasks import task_runner
from tasks.task_execution import TaskInputError
from worker_loop import run_in_worker_loop

from .terminal_postgres_support import terminal_pool as terminal_pool  # noqa: F401
from .terminal_validation_support import RunnerCase, runner_case as runner_case  # noqa: F401

Execute = Callable[[task_runner.TaskContext], Awaitable[task_runner.TaskResult]]


@pytest.fixture
def quota_case(runner_case: RunnerCase, monkeypatch: pytest.MonkeyPatch) -> UsageService:
    postgres = isinstance(runner_case.tracking.storage, PostgresTaskTrackingStorage)
    service = UsageService(PostgresUsageStorage() if postgres else InMemoryUsageStorage())
    monkeypatch.setattr("creator_service.usage_service.usage_service", service)
    return service


def _raising(failure: Exception) -> Execute:
    async def execute(_ctx: task_runner.TaskContext) -> task_runner.TaskResult:
        raise failure

    return execute


async def _never(_ctx: task_runner.TaskContext) -> task_runner.TaskResult:
    pytest.fail("a rejected delivery executed")


def _reserve_exact_budget(quota: UsageService) -> None:
    """Room for exactly two `llm` reservations (0.10 each), both taken."""
    run_in_worker_loop(quota.set_quota(1, monthly_llm_calls=2, monthly_cost_usd=0.2))
    assert run_in_worker_loop(quota.reserve_owned(1, "llm", "validation-task"))
    assert run_in_worker_loop(quota.reserve_owned(1, "llm", "other-task"))


def _lose_first_provider_answer(case: RunnerCase, quota: UsageService) -> None:
    async def first_delivery(ctx: task_runner.TaskContext) -> task_runner.TaskResult:
        assert await quota.authorize_owned_attempt(ctx.reservation_owner_id or "", "attempt-1", "0.01")
        ctx.mark_provider_started()
        raise ProviderTimeoutError("response lost")

    with pytest.raises(ProviderTimeoutError):
        task_runner.run_task(case.delivery(retries=0), case.run_id, case.config, first_delivery)


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("failure"), TaskInputError("missing input"), SoftTimeLimitExceeded()],
    ids=["general", "task-input", "soft-timeout"],
)
def test_retry_that_fails_before_the_provider_keeps_the_earlier_attempts_exposure(
    runner_case: RunnerCase, quota_case: UsageService, failure: Exception,
) -> None:
    # Given an authorized provider attempt whose answer was lost, left for Celery's retry.
    _reserve_exact_budget(quota_case)
    _lose_first_provider_answer(runner_case, quota_case)
    # When the retried delivery fails before it calls the provider.
    with pytest.raises(type(failure)):
        task_runner.run_task(
            runner_case.delivery(retries=1), runner_case.run_id, runner_case.config, _raising(failure),
        )
    # Then the attempt stays charged, so the budget has no room for a replacement.
    assert not run_in_worker_loop(quota_case.reserve_owned(1, "llm", "replacement"))


def test_retry_rejected_by_the_stage_guard_keeps_the_earlier_attempts_exposure(
    runner_case: RunnerCase, quota_case: UsageService,
) -> None:
    # Given a lost provider answer and a run that was cancelled before the retry.
    _reserve_exact_budget(quota_case)
    _lose_first_provider_answer(runner_case, quota_case)
    run_in_worker_loop(runner_case.runs.storage.update_run(runner_case.run_id, {"status": "cancelled"}))
    # When the stage guard rejects the retried delivery.
    with pytest.raises(task_runner.StageGuardError):
        task_runner.run_task(runner_case.delivery(retries=1), runner_case.run_id, runner_case.config, _never)
    # Then the attempt stays charged.
    assert not run_in_worker_loop(quota_case.reserve_owned(1, "llm", "replacement"))


def _synthetic(case: RunnerCase) -> object:
    delivery = case.delivery()
    delivery.request.id = None
    return delivery


def test_a_failed_synthetic_delivery_releases_its_unbilled_reservation(
    runner_case: RunnerCase, quota_case: UsageService,
) -> None:
    # Given a reservation owned by the synthetic id of a delivery without a request id.
    owner = f"run-{runner_case.run_id}"
    assert run_in_worker_loop(quota_case.reserve_owned(1, "llm", owner))
    # When it fails before any provider call.
    with pytest.raises(RuntimeError):
        task_runner.run_task(
            _synthetic(runner_case), runner_case.run_id, runner_case.config, _raising(RuntimeError("failure")),
        )
    # Then the reservation is already finalized and the run failed.
    assert not run_in_worker_loop(quota_case.cancel_owned(owner))
    run = run_in_worker_loop(runner_case.runs.storage.get_run(runner_case.run_id))
    assert run["current_stage"] == "FAILED"


def test_a_failed_synthetic_delivery_keeps_an_unknown_provider_outcome_charged(
    runner_case: RunnerCase, quota_case: UsageService,
) -> None:
    # Given a budget with room for the synthetic reservation only.
    owner = f"run-{runner_case.run_id}"
    run_in_worker_loop(quota_case.set_quota(1, monthly_llm_calls=2, monthly_cost_usd=0.1))
    assert run_in_worker_loop(quota_case.reserve_owned(1, "llm", owner))

    async def execute(ctx: task_runner.TaskContext) -> task_runner.TaskResult:
        ctx.mark_provider_started()
        raise RuntimeError("failure")

    # When it fails after the provider call started.
    with pytest.raises(RuntimeError):
        task_runner.run_task(_synthetic(runner_case), runner_case.run_id, runner_case.config, execute)
    # Then it is finalized as charged, not returned to the budget.
    assert not run_in_worker_loop(quota_case.cancel_owned(owner))
    assert not run_in_worker_loop(quota_case.reserve_owned(1, "llm", "replacement"))


def test_a_synthetic_delivery_that_no_longer_owns_its_task_row_leaves_the_reservation(
    runner_case: RunnerCase, quota_case: UsageService,
) -> None:
    # Given a synthetic delivery whose task row was revoked while it ran.
    owner = f"run-{runner_case.run_id}"
    assert run_in_worker_loop(quota_case.reserve_owned(1, "llm", owner))

    async def execute(_ctx: task_runner.TaskContext) -> task_runner.TaskResult:
        await runner_case.tracking.mark_revoked(owner)
        raise RuntimeError("failure")

    # When it fails.
    with pytest.raises(RuntimeError):
        task_runner.run_task(_synthetic(runner_case), runner_case.run_id, runner_case.config, execute)
    # Then, like a lost claim, it does not finalize a reservation it no longer owns.
    assert run_in_worker_loop(quota_case.cancel_owned(owner))


@pytest.mark.parametrize("synthetic", [False, True], ids=["claimed", "synthetic"])
def test_a_rejected_redelivery_keeps_the_recorded_failure(runner_case: RunnerCase, synthetic: bool) -> None:
    # Given a delivery whose terminal failure is recorded on the task and the run.
    def deliver(execute: Execute) -> None:
        delivery = _synthetic(runner_case) if synthetic else runner_case.delivery()
        task_runner.run_task(delivery, runner_case.run_id, runner_case.config, execute)

    with pytest.raises(RuntimeError):
        deliver(_raising(RuntimeError("failure")))
    [recorded] = run_in_worker_loop(runner_case.tracking.list_run_tasks(runner_case.run_id))
    assert (recorded.status, recorded.error_code) == ("failed", "INTERNAL")
    # When the broker delivers the same task again and the stage guard rejects it.
    with pytest.raises(task_runner.StageGuardError):
        deliver(_never)
    # Then the user still sees why the task failed.
    [task] = run_in_worker_loop(runner_case.tracking.list_run_tasks(runner_case.run_id))
    assert (task.status, task.error_code, task.error_message) == (
        "rejected", recorded.error_code, recorded.error_message,
    )
    assert failure_summary_from_code(task.error_code) is not None
    assert task.finished_at is not None


def test_a_rejected_redelivery_cannot_run_after_the_run_is_restarted(runner_case: RunnerCase) -> None:
    # Given a failed task whose redelivery was rejected.
    with pytest.raises(RuntimeError):
        task_runner.run_task(
            runner_case.delivery(), runner_case.run_id, runner_case.config, _raising(RuntimeError("failure")),
        )
    with pytest.raises(task_runner.StageGuardError):
        task_runner.run_task(runner_case.delivery(), runner_case.run_id, runner_case.config, _never)
    # When the user restarts the run and one more duplicate of the old task arrives.
    run_in_worker_loop(runner_case.runs.storage.update_run(
        runner_case.run_id, {"current_stage": "SCRIPT_GENERATING", "status": "running"},
    ))
    result = task_runner.run_task(runner_case.delivery(), runner_case.run_id, runner_case.config, _never)
    # Then it is skipped, and the restarted run belongs to its new task alone.
    assert result["idempotent_skip"] is True
    run = run_in_worker_loop(runner_case.runs.storage.get_run(runner_case.run_id))
    assert (run["current_stage"], run["status"]) == ("SCRIPT_GENERATING", "running")


def test_a_failed_task_is_still_reclaimed_by_a_retried_delivery(runner_case: RunnerCase) -> None:
    # Given a retryable provider failure.
    with pytest.raises(ProviderTimeoutError):
        task_runner.run_task(
            runner_case.delivery(), runner_case.run_id, runner_case.config, _raising(ProviderTimeoutError("t")),
        )

    async def succeed(_ctx: task_runner.TaskContext) -> task_runner.TaskResult:
        return task_runner.TaskResult()

    # When the retry succeeds.
    task_runner.run_task(runner_case.delivery(retries=1), runner_case.run_id, runner_case.config, succeed)
    # Then the row carries the success, not the earlier failure.
    [task] = run_in_worker_loop(runner_case.tracking.list_run_tasks(runner_case.run_id))
    assert (task.status, task.error_code) == ("success", None)
