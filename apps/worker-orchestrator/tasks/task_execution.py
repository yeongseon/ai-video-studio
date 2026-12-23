"""Synchronous delivery boundary and execution-scoped failure policy."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

from celery.exceptions import Ignore, SoftTimeLimitExceeded
from creator_provider.exceptions import ProviderTimeoutError, RateLimitError
from creator_domain.models.stage import RunStage

if TYPE_CHECKING:
    from creator_service.task_tracking_storage import BillingOutcome
    from tasks.task_runner import TaskContext, TaskResult, TaskRunnerConfig


class TaskInputError(ValueError):
    """An explicitly rejected task prerequisite or argument; keep the run editable."""


class TaskRequest(Protocol):
    retries: int


class TaskDelivery(Protocol):
    request: TaskRequest
    max_retries: int


def run_task(
    celery_self: TaskDelivery,
    run_id: int,
    config: TaskRunnerConfig,
    execute: Callable[[TaskContext], Awaitable[TaskResult]],
) -> dict[str, object]:
    """Reject invalid deliveries; apply guarded failure only after execution starts."""
    # Lazy access preserves the task_runner dependency-injection seams and re-export.
    from tasks import task_runner as runner

    request = getattr(celery_self, "request", None)
    raw_args = getattr(request, "args", None)
    raw_kwargs = getattr(request, "kwargs", None)
    if raw_args is None:
        raw_args = ()
    if raw_kwargs is None:
        raw_kwargs = {}
    if not isinstance(raw_args, (list, tuple)):
        raise ValueError(
            f"Malformed broker message: args is {type(raw_args).__name__}, expected list/tuple"
        )
    if not isinstance(raw_kwargs, dict):
        raise ValueError(
            f"Malformed broker message: kwargs is {type(raw_kwargs).__name__}, expected dict"
        )
    message = {
        "run_id": run_id,
        "task_name": config.task_name,
        "args": list(raw_args),
        "kwargs": dict(raw_kwargs),
    }
    validated_message = runner.validate_task_message(message)
    validated_run_id = validated_message["run_id"]
    task_id = str(getattr(request, "id", None) or f"run-{validated_run_id}")
    safe_failure_stages = config.safe_failure_stages or config.safe_stages
    billing_outcome = runner.BillingOutcome.NOT_STARTED
    claimed = False
    reclaimed_failure: tuple[str, str] | None = None
    from creator_service.task_tracking_service import TaskTrackingService

    claim_token = None
    if not task_id.startswith("run-") and isinstance(
        runner._task_tracking_service, TaskTrackingService
    ):
        delivery_claim_token = getattr(request, "claim_token", None)
        claim_token = (
            delivery_claim_token if isinstance(delivery_claim_token, str) else uuid4().hex
        )
        setattr(request, "claim_token", claim_token)

    def mark_claimed(earlier_failure: tuple[str, str] | None) -> None:
        nonlocal claimed, reclaimed_failure
        claimed = True
        reclaimed_failure = earlier_failure

    def finalize_unstarted() -> None:
        """End the reservation of a delivery that did not reach the provider.

        An earlier delivery of the same task may have authorized a provider attempt before Celery
        retried it, so the durable attempt history decides: settle if any attempt exists,
        otherwise cancel unbilled.
        """
        from creator_service.usage_service import usage_service

        try:
            runner.run_in_worker_loop(usage_service.finalize_revoked_owned(task_id))
        except Exception:
            runner.logger.warning("Failed to finalize owned quota reservation", exc_info=True)

    async def settle_owned_in_worker_loop(*, billable_unknown: bool = False) -> None:
        from creator_service.usage_service import usage_service

        settlement = (
            usage_service.settle_owned_unknown(task_id)
            if billable_unknown
            else usage_service.settle_owned(task_id)
        )
        await settlement

    def settle_owned(*, billable_unknown: bool = False) -> None:
        try:
            runner.run_in_worker_loop(
                settle_owned_in_worker_loop(billable_unknown=billable_unknown)
            )
        except Exception:
            runner.logger.warning("Failed to settle owned quota reservation", exc_info=True)

    def finalize_owned() -> None:
        match billing_outcome:
            case runner.BillingOutcome.NOT_STARTED:
                finalize_unstarted()
            case runner.BillingOutcome.ACCOUNTED:
                settle_owned()
            case runner.BillingOutcome.UNKNOWN:
                settle_owned(billable_unknown=True)

    def storage_billing_outcome() -> BillingOutcome | None:
        """The outcome for the storage finalizer, where None means the attempt history decides."""
        if billing_outcome is runner.BillingOutcome.NOT_STARTED:
            return None
        return billing_outcome

    async def execute_owned(ctx: TaskContext) -> TaskResult:
        nonlocal billing_outcome
        ctx.delivery_attempt = getattr(celery_self.request, "retries", 0)
        try:
            return await execute(ctx)
        finally:
            billing_outcome = ctx.billing_outcome

    async def execute_and_settle() -> dict[str, object]:
        result = await runner._run_task_inner(
            validated_run_id, task_id, config, execute_owned,
            claim_token=claim_token, on_claim=mark_claimed,
        )
        await settle_owned_in_worker_loop()
        return result

    try:
        return runner.run_in_worker_loop(execute_and_settle())
    except runner.StageGuardError:
        try:
            tracking = runner._task_tracking_service
            if reclaimed_failure is not None:
                # The claim cleared a failure this task had already recorded. A redelivery that may
                # not run adds nothing to it, so the reason the user needs is put back.
                code, message = reclaimed_failure
                rejection = (
                    tracking.mark_failed_if_claimed(task_id, claim_token, code, message)
                    if claim_token is not None
                    else tracking.mark_failed_if_running(task_id, code, message)
                )
            elif claim_token is not None:
                rejection = tracking.mark_rejected_if_claimed(task_id, claim_token)
            else:
                rejection = tracking.mark_rejected(task_id, "stage_guard")
            runner.run_in_worker_loop(rejection)
        except Exception:
            runner.logger.warning("Failed to record task rejection", exc_info=True)
        finalize_unstarted()
        if config.raise_on_stage_guard:
            raise
        raise Ignore()
    except SoftTimeLimitExceeded as exc:
        runner.logger.error("Task %s timed out for run %s", config.task_name, validated_run_id)
        if claim_token is not None:
            try:
                from creator_service.usage_service import usage_service

                code, message = runner._safe_failure_record(exc)
                outcome = runner.run_in_worker_loop(
                    runner._task_tracking_service.fail_claimed_and_cancel_quota(
                        task_id,
                        claim_token,
                        usage_service.storage,
                        code,
                        message,
                        runner._run_service.storage,
                        validated_run_id,
                        safe_failure_stages,
                        storage_billing_outcome(),
                    )
                )
            except Exception:
                runner.logger.warning("Failed to record task timeout", exc_info=True)
                raise
            if not outcome:
                raise
        elif not claimed:
            raise
        finalize_owned()
        raise
    except Ignore:
        raise
    except Exception as exc:
        if (
            isinstance(exc, (ProviderTimeoutError, RateLimitError))
            and getattr(celery_self.request, "retries", 0)
            < getattr(celery_self, "max_retries", 0)
        ):
            # Failed tracking remains reclaimable by Celery's retried delivery.
            try:
                code, message = runner._safe_failure_record(exc)
                if claim_token is not None:
                    runner.run_in_worker_loop(
                        runner._task_tracking_service.mark_failed_if_claimed(task_id, claim_token, code, message)
                    )
                else:
                    runner.run_in_worker_loop(
                        runner._task_tracking_service.mark_failed_if_running(task_id, code, message)
                    )
            except Exception:
                runner.logger.warning("Failed to mark task as failed before retry", exc_info=True)
            raise
        if isinstance(exc, config.no_fail_transition_exceptions):
            outcome: bool | None = True
            try:
                code, message = runner._safe_failure_record(exc)
                if claim_token is not None:
                    outcome = runner.run_in_worker_loop(
                        runner._task_tracking_service.mark_failed_if_claimed(task_id, claim_token, code, message)
                    )
                else:
                    outcome = runner.run_in_worker_loop(
                        runner._task_tracking_service.mark_failed_if_running(task_id, code, message)
                    )
            except Exception:
                runner.logger.warning("Failed to record task failure", exc_info=True)
            if claim_token is not None and outcome is None:
                raise
            finalize_owned()
            raise
        try:
            from creator_service.usage_service import usage_service

            finalized = runner.run_in_worker_loop(
                runner._handle_general_failure(
                    task_id,
                    validated_run_id,
                    config.task_name,
                    safe_failure_stages,
                    exc,
                    usage_service.storage,
                    claim_token,
                    storage_billing_outcome(),
                )
            )
            if claim_token is None and finalized:
                # A claimed delivery ends its reservation in the transaction above; the
                # compatibility path without a claim token has to do it here.
                finalize_owned()
        except Exception:
            runner.logger.exception("Failed error cleanup for run %d", validated_run_id)
        raise
