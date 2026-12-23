"""The API bounds a request body before the framework parses or spools it (#1088)."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request, UploadFile
from fastapi.testclient import TestClient
from shorts_api.app_factory import create_app
from shorts_api.auth import CurrentUser, require_workspace_access
from shorts_api.middleware.body_limit import DEFAULT_GENERAL_LIMIT, MIB, BodyLimitMiddleware, body_limit_for, general_limit_from_env
from shorts_api.schemas.creator_script import ImportJsonRequest, ImportMarkdownRequest
from starlette.datastructures import UploadFile as SpoolingUploadFile

ROOT = Path(__file__).resolve().parents[3]
BOUNDARY = "synthetic"
IMAGE, AUDIO, VIDEO = (f"/api/creator/workspaces/1/assets{suffix}" for suffix in ("", "/audio", "/videos"))


@pytest.fixture
def spooled(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Bytes the multipart parser wrote to its spool file, one entry per write."""
    written: list[int] = []
    write = SpoolingUploadFile.write

    async def record(self: SpoolingUploadFile, data: bytes) -> None:
        written.append(len(data))
        await write(self, data)

    monkeypatch.setattr(SpoolingUploadFile, "write", record)
    return written


def _part(size: int) -> bytes:
    head = f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="a.png"\r\n\r\n'.encode()
    return head + b"x" * size + f"\r\n--{BOUNDARY}--\r\n".encode()


@pytest.fixture
def client() -> Iterator[TestClient]:
    application = create_app()

    async def allow(workspace_id: int) -> CurrentUser:
        return CurrentUser(user_id=1, workspace_id=workspace_id)

    application.dependency_overrides[require_workspace_access] = allow
    # Only the authentication lookup is replaced; every other layer is the shipped one.
    with pytest.MonkeyPatch.context() as patch:
        async def pass_through(self, request, call_next):
            return await call_next(request)

        patch.setattr("shorts_api.auth.ApiKeyMiddleware.dispatch", pass_through)
        with TestClient(application) as test_client:
            yield test_client


HEADERS = {"content-type": f"multipart/form-data; boundary={BOUNDARY}"}


def test_a_declared_oversized_upload_is_refused_before_it_is_read(client: TestClient, spooled: list[int]) -> None:
    # Given a body that declares more than the image route accepts.
    consumed = 0

    def body() -> Iterator[bytes]:
        nonlocal consumed
        for _ in range(27):
            consumed += MIB
            yield b"x" * MIB

    response = client.post(IMAGE, content=body(), headers={**HEADERS, "content-length": str(27 * MIB)})
    # Then it is refused with 413 and nothing reached temporary storage.
    assert response.status_code == 413
    assert response.json() == {"detail": "Request body is too large"}
    assert spooled == []


@pytest.mark.asyncio
async def test_a_chunked_oversized_upload_stops_at_the_limit(client: TestClient, spooled: list[int]) -> None:
    # Given a body without a length that keeps growing past the limit (TestClient would join it).
    async def body() -> AsyncIterator[bytes]:
        yield _part(0)[:-len(f"\r\n--{BOUNDARY}--\r\n")]
        for _ in range(60):
            yield b"x" * MIB

    transport = httpx.ASGITransport(app=client.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as streaming:
        response = await streaming.post(IMAGE, content=body(), headers=HEADERS)
    # Then it is refused and the spool never holds more than the limit.
    assert response.status_code == 413
    assert 0 < sum(spooled) <= 26 * MIB


def test_an_upload_within_the_limit_reaches_the_route(client: TestClient, spooled: list[int]) -> None:
    # Given a small upload whose content is not an image.
    response = client.post(IMAGE, content=_part(2048), headers=HEADERS)
    # Then the route's own validation answers.
    assert response.status_code == 400
    assert "Unsupported image content type" in response.json()["detail"]
    assert sum(spooled) == 2048


def test_an_oversized_json_body_is_refused(client: TestClient) -> None:
    response = client.post("/api/creator/projects", content=b'"' + b"x" * DEFAULT_GENERAL_LIMIT + b'"')
    assert response.status_code == 413


@pytest.mark.parametrize("length", ["abc", "-1", "1e9", ""])
def test_a_malformed_length_does_not_disable_the_count(length: str) -> None:
    # Given a server that passes a malformed Content-Length through.
    received = 0
    application = FastAPI()

    @application.post("/x")
    async def read(request: Request) -> int:
        nonlocal received
        async for chunk in request.stream():
            received += len(chunk)
        return received

    limited = BodyLimitMiddleware(application, general_limit=10)

    async def lying(scope, receive, send):
        scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"content-length"]
        scope["headers"].append((b"content-length", length.encode()))
        await limited(scope, receive, send)

    response = TestClient(lying).post("/x", content=b"x" * 11)
    assert response.status_code == 413
    assert received <= 10


@pytest.mark.parametrize(("path", "limit"), [
    (IMAGE, 26 * MIB), (AUDIO, 101 * MIB), (VIDEO, 501 * MIB),
    ("/api/creator/projects", 7), ("/api/creator/workspaces/1/assets/9", 7),
    ("/api/creator/workspaces/x/assets", 7), ("/x/api/creator/workspaces/1/assets/videos", 7),
    ("/api/creator/workspaces/1/assets/videos/x", 7), ("/api/creator/workspaces/1/assets\n", 7),
])
def test_each_path_gets_its_own_limit(path: str, limit: int) -> None:
    assert body_limit_for(path, general_limit=7) == limit


def test_limits_match_the_shipped_proxy() -> None:
    # Given the nginx template in front of the API.
    template = (ROOT / "apps/studio-web/nginx.conf.template").read_text(encoding="utf-8")
    sizes = dict(re.findall(r"location (?:~ \^)?(/api/\S*) \{\s+client_max_body_size (\d+)m;", template))
    samples = {pattern.replace("[0-9]+", "1").rstrip("$"): int(size) for pattern, size in sizes.items()}
    general = samples.pop("/api/")
    # Then a deployment without it accepts the same uploads, and no smaller JSON body.
    assert len(samples) == 3
    for path, size in samples.items():
        assert body_limit_for(path, general_limit=1) == size * MIB, path
    assert general * MIB <= DEFAULT_GENERAL_LIMIT


def test_the_general_limit_admits_the_largest_script_the_schemas_accept() -> None:
    # Given a maximum-length script of characters that JSON escapes to a surrogate pair.
    largest = max(
        next(rule.max_length for rule in field.metadata if hasattr(rule, "max_length"))
        for model in (ImportMarkdownRequest, ImportJsonRequest)
        for name, field in model.model_fields.items() if name in {"markdown", "json_script"}
    )
    assert largest * len(json.dumps("\U0001f600").strip('"')) + MIB < DEFAULT_GENERAL_LIMIT


def test_every_route_that_takes_a_file_has_an_upload_limit() -> None:
    # A new upload route would otherwise be capped at the general limit without anyone deciding it.
    uploads = []
    for route in create_app().routes:
        body = getattr(getattr(route, "dependant", None), "body_params", [])
        if any(field.field_info.annotation is UploadFile for field in body):
            uploads.append(re.sub(r"\{[^}]+\}", "1", route.path))
    assert len(uploads) == 3
    assert all(body_limit_for(path, general_limit=1) != 1 for path in uploads)


@pytest.mark.parametrize(("raw", "expected"), [
    (None, DEFAULT_GENERAL_LIMIT), ("", DEFAULT_GENERAL_LIMIT), ("2048", 2048), ("0", 0),
])
def test_general_limit_setting(monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: int) -> None:
    monkeypatch.delenv("API_MAX_BODY_BYTES", raising=False)
    if raw is not None:
        monkeypatch.setenv("API_MAX_BODY_BYTES", raw)
    assert general_limit_from_env() == expected


@pytest.mark.parametrize("raw", ["1MiB", "-1", "1e6"])
def test_a_malformed_general_limit_stops_the_api_at_startup(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("API_MAX_BODY_BYTES", raw)
    with pytest.raises(ValueError, match="API_MAX_BODY_BYTES"):
        create_app()


def test_zero_disables_only_the_general_limit() -> None:
    assert body_limit_for("/api/creator/projects", general_limit=0) is None
    assert body_limit_for(IMAGE, general_limit=0) == 26 * MIB
