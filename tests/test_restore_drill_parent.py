"""The drill's parent process: no proxy for loopback traffic, bounded Docker calls, reported cleanup (#1077)."""
from __future__ import annotations

import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).parent))
import restore_drill
import restore_drill_process
import restore_drill_runtime
from restore_drill_fake import DrillSandbox
from restore_drill_runtime import DrillError
from test_restore_drill_isolation import sandbox as sandbox  # noqa: F401


@pytest.fixture
def servers() -> Iterator[dict[str, tuple[int, list[str]]]]:
    """A stand-in API and a stand-in operator proxy that record the requests they see."""
    running: list[HTTPServer] = []
    seen: dict[str, tuple[int, list[str]]] = {}
    for name, status in (("api", 200), ("proxy", 502)):
        requests: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            log = requests
            answer = status

            def do_GET(self) -> None:
                self.log.append(f"{self.path} {self.headers.get('X-API-Key')}")
                self.send_response(self.answer)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        seen[name] = (server.server_port, requests)
    yield seen
    for server in running:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("variable", ["http_proxy", "HTTP_PROXY", "all_proxy", "https_proxy", "HTTPS_PROXY"])
def test_loopback_requests_never_reach_an_exported_proxy(
    servers: dict[str, tuple[int, list[str]]], monkeypatch: pytest.MonkeyPatch, variable: str,
) -> None:
    # Given an operator shell that exports a proxy and no exception for loopback.
    for name in ("no_proxy", "NO_PROXY", "http_proxy", "HTTP_PROXY", "REQUEST_METHOD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, f"http://127.0.0.1:{servers['proxy'][0]}")
    # When the parent calls the restored API with a synthetic key.
    status, _ = restore_drill_runtime.api_request(servers["api"][0], "/healthz", {"X-API-Key": "synthetic"})
    # Then the API answered and the proxy saw nothing.
    assert status == 200
    assert servers["api"][1] == ["/healthz synthetic"]
    assert servers["proxy"][1] == []


def test_every_docker_call_of_the_drill_has_a_timeout(
    sandbox: DrillSandbox, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    # Given the whole drill against recorded external processes.
    unbounded: list[object] = []
    docker_calls = 0

    def record(command, **options):
        nonlocal docker_calls
        docker_calls += command[0] == "docker"
        if command[0] == "docker" and not options.get("timeout"):
            unbounded.append(command)
        return sandbox.run(command, **options)

    monkeypatch.setattr("restore_drill.subprocess.run", record)
    # When it runs to completion, then no Docker call could hang it.
    assert restore_drill.main() == 0
    assert docker_calls > 0
    assert unbounded == []


def test_a_hanging_readiness_probe_is_retried_until_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a Docker daemon that stops answering, on a clock that each probe advances.
    clock = [0.0]

    def hang(command, **options):
        clock[0] += options["timeout"]
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(restore_drill_runtime.subprocess, "run", hang)
    monkeypatch.setattr(restore_drill_runtime.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(restore_drill_runtime.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    # When waiting for PostgreSQL, then the wait ends with the drill's own error in bounded time.
    with pytest.raises(DrillError, match="did not become ready"):
        restore_drill_runtime.wait_for_postgres("container")
    assert clock[0] <= 75


@pytest.mark.parametrize("failure", ["exit", "timeout"])
def test_a_failed_container_removal_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str,
) -> None:
    # Given a removal that Docker refuses or never finishes.
    def remove(command, **options):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return subprocess.CompletedProcess(command, 1, "", "synthetic removal refusal")

    monkeypatch.setattr(restore_drill_process.subprocess, "run", remove)
    # When cleaning up while the drill's own error is propagating.
    with pytest.raises(DrillError, match="the original error"):
        try:
            raise DrillError("the original error")
        finally:
            restore_drill_process.cleanup_containers(("a", "b"), ["a", "b"], "nonce")
    # Then the operator learns which containers are left, and the original error survives.
    message = capsys.readouterr().err
    assert "restore drill container cleanup failed" in message
    assert "a b" in message
    if failure == "exit":
        assert "synthetic removal refusal" in message
