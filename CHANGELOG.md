# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Security

- Upgrade FastAPI to 0.133.0, Starlette to 1.10.0 and python-multipart to 0.0.33 past published advisories while preserving JSON parsing without Content-Type and rejection of text/plain JSON bodies (#1023 group 1).
- Upgrade the HTTP client stack to aiohttp 3.14.5, anyio 4.16.0, certifi 2026.10.23, idna 3.20 and multidict 6.9.1 past published advisories, with required yarl 1.25.1 and typing-extensions 4.16.0 dependencies (#1023 group 3).
- Upgrade Pillow 11.3.0 to 13.0.0 and CairoSVG 2.9.0 to 2.9.1 past published media-library advisories (#1023 group 2).

### Added

- Celery Beat scheduler service (`beat`) in `docker-compose.yml` (+ dev and scaled-workers overlays) so scheduled tasks actually run (#585).
- `retry_failed_artifact_deletions` and `sweep_expired_artifacts` registered in `celery_app.include` (#585, #587).
- `ARTIFACT_RETENTION_DAYS` env var (default 90) + `sweep_expired_artifacts` beat task that marks expired artifacts for deletion (#587).
- CI smoke: `celery inspect registered` verifies every beat task is registered on the worker (#585).
- CI smoke: POST through nginx (port 5174) with the browser Origin header to catch CSRF regressions (#586).
- Local runtime acceptance now requires one healthy Beat, preserves it across repeated supported startup, verifies reconciliation dispatch logs, and rejects a stopped scheduler (#990).

### Fixed

- CI and CD run on the named `ubuntu-24.04` runner image instead of `ubuntu-latest`, which GitHub moved to 26.04 where the pinned Playwright cannot install Chromium; a workflow test rejects floating runner labels (#1131).
- `StorageReadError` is hashable by identity like the other storage exceptions (`eq=False` on its dataclass), so two read failures with the same `kind` are distinct set members instead of raising `unhashable type` (#1122).
- A delivery that fails or is rejected before it calls the provider ends its quota reservation from the durable attempt history, so a retry no longer cancels the spend an earlier provider attempt still owes (#1026); a failed delivery with a synthetic `run-<id>` task id finalizes its reservation too (#1027), and a redelivery rejected by the stage guard keeps the failure reason already recorded on the task (#1028).
- OpenTelemetry Console and OTLP exports now redact log bodies, derived chained exceptions and string extras before exporting, and redact span exception-event attributes and status descriptions; redaction failures fail closed without changing JSON stream logging or metrics (#1058).
- The API server process under default Uvicorn import-string CLI startup now uses the shared redacting JSON stream formatter, including chained exceptions; `uvicorn.access` omits query strings and respects `--no-access-log` (#1035). This applies in every environment, not to `--reload` / `--workers` supervisor lines, custom `--log-config`, app-object startup after import, or OpenTelemetry exporters (see #1058; trace-context placement is tracked in #1059).
- Shared API, DLQ and JSON-log error redaction now detects sensitive name/value assignments (including Python string prefixes, escaped quotes and authorization schemes) and HuggingFace/Replicate token prefixes; admin audit attribution uses `key_fingerprint` instead of `key`, and unsigned Azure storage warnings use `object_name` instead of `key` so non-secret identifiers stay readable (#1005).
- Disabled the shipped local admin key and reject publicly known admin-key examples at API startup in every environment; both admin gates and `/health` also refuse them if startup validation is bypassed. Studio nginx strips client `X-Admin-Key` on every API proxy location without changing creator-key handling (#1036). **Upgrade:** an install whose `.env` still has `local-admin-key-change-me` (or the old guide's literal `<a-strong-random-string>`) now fails at startup with a clear message; unset it to disable local admin access or generate a unique key with `openssl rand -hex 32` (production still requires at least 16 characters). Admin access must use the loopback API or an SSH tunnel, not Studio.
- Non-ASCII `X-Admin-Key` headers now receive the same response as a wrong key without a 500 or traceback; both admin gates and `/health` share a constant-time byte comparison (#1057).
- PostgreSQL project deletion returned 503 because its CHECK rejected the existing `deleting` barrier. Migration 051 admits it; schema downgrade preserves pending rows as `archived` (quiesce writers first). Real-PostgreSQL deletion/retry/cascade and enum-drift guards run in required CI (#947).
- Render deliveries enforce a configurable polled scratch cap in the shared FFmpeg runner, terminate the process group on excess, clean owned scratch and preserve published outputs with actionable `RENDER_SCRATCH_LIMIT` recovery (#1031).
- Audio generation only falls back to single-pass TTS before the first section provider call; provider failures retain retry mapping and later local errors propagate without another paid call (#1051).
- Hardened the local Studio bind guard: use a version-independent local-address allowlist with exact LAN confirmation and default denial, diagnose legacy `.env` binds and block unconfirmed wildcards; Compose regression checks cover all profiles and host networking (#1037).
- API key revocation silently bypassed — `_AsyncpgSessionAdapter` discarded the `revoked_at IS NULL` filter. Adapter removed; the resolver now runs the asyncpg query directly (#583).
- Cutover acceptance refuses an existing `.env` unless the checkout is explicitly disposable, publishes its own environment atomically, and excludes `.env*` secrets from root Docker build contexts while retaining examples (#1049).
- Route-preserving log redaction now hides opaque segments and their entire tails, rejects private left-boundary suffixes, checks nested mounts and single-segment parameters for route drift, and visibly escapes controls in API access-log paths (#1047).
- Studio's Vite development proxy strips client `X-Admin-Key` on every proxied prefix without changing creator-key handling (#1056).
- Local artifact downloads always returned 404 — the route read `file_path` (absolute) instead of `storage_key` (root-relative). Legacy rows now normalized via `os.path.relpath` (#584).
- Restore drill child processes use an explicit environment allowlist with Docker-only daemon selectors, pin API/reconciler state into the temporary drill root, refuse existing container names, and use per-run labels to recover containers created before a failed start without deleting foreign containers (#1040).
- Declare creator-service's direct Pillow, Celery, Redis, billiard, typing-extensions and OpenTelemetry dependencies, with an AST import contract and optional S3/Azure SDK extras that leave shipped images unchanged (#1042).
- nginx CSRF check rejected default compose port — `$host` doesn't include the port, switched to `$http_host` (#586).
- Where Celery timeouts are enforced, render hard timeouts reclaim attributable scratch and partial MP4s; a shipped Worker-start sweep reclaims recognised dead-owner or over-age scratch in numeric run directories and the configured scratch root with bounded candidate selection and independent root budgets while preserving published outputs and younger live-owner scratch (#1030).
- Inject trace context on root handlers for propagated application and Uvicorn logs, preserving validated filter-provenanced trace/span identifiers in JSON while retaining ordinary secret redaction (#1059).
- Credit materialized Timeline source copies against render scratch growth, bound final child reaping to 10 seconds, avoid signalling reaped children, fail closed on unreadable scratch roots and deduplicate subtree warnings per delivery; document detached-descendant and SIGCHLD limits (#1095).
- A hard-timed-out task's output cleanup now runs even when recording its durable failure raises, and a failure of either step is logged by the timeout handler itself (#1071).
- Storage budget and low-watermark exceptions rebuild from their fields when unpickled, including instances created with keyword arguments and subclasses with extra fields, so a result or worker boundary carries the typed 413/503 error instead of failing to unpickle it (#1087).
- Worker-start scratch reclamation detects reused same-host owner pids by process start time after the grace, conservatively retaining unknown identities and preserving legacy age-only rules (#1070).
- The shared FFmpeg runner decodes the child's output with replacement characters, so a render no longer fails with a `UnicodeDecodeError` when FFmpeg echoes input metadata that is not valid UTF-8, and a failing final drain no longer replaces the exception that is already propagating (#1103).
- Legacy Timeline scratch names now carry the delivery pid so enforced Celery hard timeouts reclaim only that delivery's directory; older ownerless names remain age-only (#1060).
- A failure of the local FFmpeg render in the legacy render path is classified by its type, not by searching its message text, so an unrelated local error whose text contains `429` or "rate limit" (for example a permission error on a scratch path of run 1429) is no longer retried as a provider rate limit (#1099).
- Upgrade `mako` (used only by `alembic` to render migration templates) from 1.3.10 to 1.4.3 past three published `TemplateLookup` path traversal advisories, with a regression floor in `test_python_advisory_floors.py` (#1023 group 4).
- Upgrade the OpenTelemetry packages together (API, SDK, OTLP exporter, protocol and semantic conventions: 1.40.0 to 1.45.2, 0.61b0 to 0.66b2) past two published trace-context parsing advisories, with a regression floor in `test_python_advisory_floors.py` (#1023 group 5).
- Upgrade the CI and developer tool packages `cryptography` (46.0.5 to 50.0.2), `urllib3` (2.6.3 to 2.8.0), `requests` (2.32.5 to 2.34.2) and `pygments` (2.19.2 to 2.21.0) past 13 published advisories, with regression floors in `test_python_advisory_floors.py`; `pytest` stays on 8.4.2 until `pytest-asyncio` can move (#1115) (#1023 group 6).
- Upgrade `pytest` (8.4.2 to 9.0.3) past the published `/tmp/pytest-of-{user}` temporary directory advisory (CVE-2025-71176, development and CI only) together with `pytest-asyncio` (0.26.0 to 1.3.0), whose cap held `pytest` back, with a regression floor in `test_python_advisory_floors.py`, so no published advisory remains for the pinned install closure (#1115).
- The three ffprobe probes (media upload metadata, segment source duration and audio duration) decode their output with replacement characters, so a file that cannot be probed ends as its intended error (`MediaUploadRejected`, `SegmentSourceError` or the duration `RuntimeError`) instead of an unclassified `UnicodeDecodeError` when ffprobe echoes a file name that is not valid UTF-8 on stderr (#1106).
- The remaining dataclass exceptions of the service package (`StorageDeletionError`, `SceneAssetAcceptanceRejected` and `StorageReadError`) rebuild from their fields when unpickled, so an instance created with keyword arguments survives a process boundary instead of being replaced by a bare `RuntimeError` or losing its `kind`; the helper now lives in `creator_service/exception_pickling.py`, and a scan test requires a rebuild and a round-trip case for every dataclass exception added to the package (#1100).
- `creator-provider` declares the sibling workspace package `creator-domain` that its modules import (and its workspace source for the lock), and the import-declaration contract now exempts only a package's own modules, so an undeclared sibling import fails the test instead of hiding behind the first-party allowance (#1092).

## [0.4.0] - 2026-07-23

### Added

- Mermaid architecture diagrams in README (system topology, pipeline flow, package dependencies)
- CI pipeline with lint, test (coverage), Docker build, and smoke test
- Community files: CONTRIBUTING.md, CODE_OF_CONDUCT.md, SECURITY.md
- GitHub issue templates (bug report, feature request) and PR template
- Documentation: Usage Guide (`docs/USAGE.md`), Deployment Guide (`docs/CUTOVER.md`)
- API contract tests for response shapes and CORS policy
- Python constraints file (`constraints.txt`) for reproducible installs
- Provider abstraction layer with pluggable LLM, Image, TTS, and STT adapters
- Support for remote providers: OpenAI, Anthropic, Google Gemini, Stability AI, ElevenLabs
- Support for local GPU providers: Ollama, Stable Diffusion, Qwen TTS, Whisper STT
- Redis-based GPU lock for local model execution
- Docker Compose profiles: `gpu` for AI services, `monitoring` for Flower
- Authenticated artifact route replacing static file mounts
- Paragraph-level generation with per-section skip/retry logic
- Human-in-the-loop review gates at every pipeline stage
- ADR-006 (API key auth) and ADR-007 (OAuth2/OIDC roadmap, Supabase primary)
- `api_keys.name` and `api_keys.revoked_at` columns (migration 029)
- Server-side `expires_at` default on `creator_artifacts` (migration 030)
- Deletion retry metadata on `creator_artifacts` (`delete_requested_at`, `delete_failed_at`, `delete_retry_count`)

### Changed

- Raised basedpyright type checking to `standard` mode (0 errors)
- Bound all Docker services to `127.0.0.1` for security
- Switched Gemini API key transport from URL query string to `x-goog-api-key` header
- Split Docker Compose into base (`docker-compose.yml`) and dev (`docker-compose.dev.yml`)
- Consolidated stage policy into central location (`types/api.ts`)
- Extended Vite dev proxy for same-origin API workflows

### Fixed

- Paragraph-level generation status detection and completed section skipping
- Worker `active_task_id` cleanup on paragraph task completion
- Paragraph-level artifact filtering from run-level audio/subtitle queries
- Duplicate task dispatch blocked when generation already in progress
- Late-finishing worker prevented from advancing cancelled runs
- Hard-coded Alembic password fallback removed
- Run stage conflict returns 409 instead of silent failure
- Model-default validation before task dispatch (audio, subtitle, render profiles)
- Stage guard enforcement on script and visual-plan mutation endpoints
- Optimistic UI state rollback on model-default update failure
- Subtitle format restricted to `srt|vtt` enum
- Nginx proxy health/docs routing for same-origin OpsPage
