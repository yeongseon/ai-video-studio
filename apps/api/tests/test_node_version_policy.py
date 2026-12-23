"""Studio's Node.js runtime is one supported LTS line, pinned identically everywhere (#996).

Node 20 reached end of life in April 2026. The version lives in `.node-version`; the Docker build
and dev stages and every CI job must agree with it, so a drifted image or an inline version in
a workflow step fails here instead of silently testing an unsupported runtime.
"""

from copy import deepcopy
from datetime import date
from pathlib import Path
import re
from typing import Final

import pytest
import yaml

ROOT: Final = Path(__file__).resolve().parents[3]
# End of life of each LTS line (https://github.com/nodejs/release#release-schedule). Review the
# table when moving REVIEWED forward; it is a date, not today, so CI never breaks without a change.
REVIEWED: Final = date(2026, 12, 23)
END_OF_LIFE: Final = {
    20: date(2026, 4, 30), 22: date(2027, 4, 30), 24: date(2028, 4, 30), 26: date(2029, 4, 30),
}
SUPPORTED_MAJORS: Final = frozenset(major for major, end in END_OF_LIFE.items() if end > REVIEWED)
EXACT_VERSION: Final = re.compile(r"(?P<major>\d+)\.\d+\.\d+")
NODE_IMAGE: Final = re.compile(r"node:(?P<version>\d+\.\d+\.\d+)-bookworm-slim@sha256:(?P<digest>[0-9a-f]{64})")
# A command position: the start of a line, or after a separator, a shell keyword or a wrapper.
NODE_COMMAND: Final = re.compile(
    r"(?m)(?:^|[;&|(!]|\b(?:sudo|if|then|else|elif|while|until|do|time|env|exec|xargs))\s*"
    r"(?:\w+=\S*\s+)*(?:npm|npx|node|corepack)\s"
)
# `docker exec` and `docker run` use the image's own Node, which the Dockerfile pins.
IN_CONTAINER: Final = re.compile(r"\bdocker\s+(?:exec|run)\b[^\n&|;]*")
RUNTIME_IMAGE: Final = re.compile(r"(?:docker\.io/)?nginxinc/nginx-unprivileged:\S+")


def _pinned_version() -> str:
    version = (ROOT / ".node-version").read_text(encoding="utf-8").strip()
    assert EXACT_VERSION.fullmatch(version), f".node-version must be an exact release, got {version!r}"
    return version


def test_node_version_file_pins_an_exact_supported_lts_release() -> None:
    # Given the single source of truth for the Node version.
    version = _pinned_version()

    # Then it is an exact release of a supported even-numbered LTS line.
    match = EXACT_VERSION.fullmatch(version)
    assert match is not None
    assert int(match["major"]) in SUPPORTED_MAJORS, f"Node {match['major']} is end of life or not an LTS line"


def test_dockerfile_build_and_dev_stages_use_one_pinned_digest_image() -> None:
    # Given the Studio Dockerfile.
    lines = (ROOT / "apps/studio-web/Dockerfile").read_text(encoding="utf-8").splitlines()

    # When reading the single Node image definition and every stage that starts from Node.
    arguments = [line for line in lines if line.startswith("ARG NODE_IMAGE=")]
    first_from = next(index for index, line in enumerate(lines) if line.startswith("FROM "))
    node_stages = [line for line in lines if line.startswith("FROM ${NODE_IMAGE} AS ")]

    # Then both stages share one exact-patch, Debian-variant, digest-pinned reference that
    # agrees with .node-version, and nothing starts from a floating Node tag.
    assert len(arguments) == 1 and lines.index(arguments[0]) < first_from, arguments
    pinned = NODE_IMAGE.fullmatch(arguments[0].removeprefix("ARG NODE_IMAGE="))
    assert pinned, arguments[0]
    assert pinned["version"] == _pinned_version()
    assert node_stages == ["FROM ${NODE_IMAGE} AS build", "FROM ${NODE_IMAGE} AS dev"], node_stages
    assert _foreign_bases(lines) == []


def _foreign_bases(lines: list[str]) -> list[str]:
    """Every FROM whose base is neither the pinned Node argument nor the nginx runtime image."""
    foreign = []
    for line in lines:
        match = re.match(r"\s*from\s+(?:--platform=\S+\s+)?(?P<base>\S+)", line, re.IGNORECASE)
        if match and match["base"] != "${NODE_IMAGE}" and not RUNTIME_IMAGE.fullmatch(match["base"]):
            foreign.append(line)
    return foreign


@pytest.mark.parametrize("line", [
    "FROM node:20", "from node:20 AS dev", "FROM docker.io/library/node:20",
    "FROM --platform=$BUILDPLATFORM node:20 AS build", "FROM node@sha256:0", "FROM alpine",
])
def test_any_other_base_image_is_rejected(line: str) -> None:
    assert _foreign_bases(["FROM ${NODE_IMAGE} AS build", line]) == [line]


def _node_setup_problems(jobs: dict[str, dict]) -> list[str]:
    """Jobs that run Node tooling before a setup that reads the shared version file."""
    problems = []
    for name, job in jobs.items():
        ready = False
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/setup-node@"):
                options = step.get("with") or {}
                if options.get("node-version-file") != ".node-version" or "node-version" in options:
                    problems.append(f"{name}: setup-node does not read .node-version")
                ready = True
            script = IN_CONTAINER.sub("", str(step.get("run", "")))
            if NODE_COMMAND.search(script) and not ready:
                problems.append(f"{name}: Node tooling runs without setup-node")
    return problems


def _jobs(path: Path) -> dict[str, dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]


@pytest.mark.parametrize("path", sorted((ROOT / ".github/workflows").glob("*.y*ml")), ids=lambda path: path.name)
def test_every_job_that_runs_node_tooling_reads_the_version_file(path: Path) -> None:
    assert _node_setup_problems(_jobs(path)) == []


@pytest.mark.parametrize("steps", [
    [{"run": "npm ci"}],
    [{"run": "cd apps/studio-web && npx tsc"}],
    [{"run": "CI=true npm test"}],
    [{"run": "if ! npm ci; then exit 1; fi"}],
    [{"run": "for i in 1 2; do npm test && break; done"}],
    [{"run": "time env CI=1 npm test"}],
    [{"run": "docker build . && npm ci"}],
    [{"run": "docker run image true; node x.js"}],
    [{"run": "node scripts/x.js"}, {"uses": "actions/setup-node@v4", "with": {"node-version-file": ".node-version"}}],
    [{"uses": "actions/setup-node@v4"}],
    [{"uses": "actions/setup-node@v4", "with": {"node-version": "20"}}],
    [{"uses": "actions/setup-node@v4", "with": {"node-version-file": ".node-version", "node-version": "20"}}],
], ids=["npm", "npx", "assignment", "condition", "loop", "wrapper", "after-build", "after-run", "too-late", "no-options", "inline", "both"])
def test_a_job_that_escapes_the_version_file_is_rejected(steps: list[dict]) -> None:
    assert _node_setup_problems({"new-job": {"steps": steps}}) != []


def test_a_package_cache_on_setup_node_is_allowed() -> None:
    # Given the real workflow with the npm cache that #960 and #961 may add.
    jobs = deepcopy(_jobs(ROOT / ".github/workflows/ci.yml"))
    setups = [
        step for job in jobs.values() for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/setup-node@")
    ]
    assert len(setups) >= 3
    for step in setups:
        step["with"]["cache"] = "npm"
    assert _node_setup_problems(jobs) == []
