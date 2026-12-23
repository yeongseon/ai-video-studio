"""A killed or failing audio step never leaves a truncated intermediate in the run's output directory (#1094)."""

from __future__ import annotations

import stat
from collections.abc import Callable
from pathlib import Path

import pytest
from creator_service.bgm_service import bgm_service
from creator_service.ffmpeg_service import FFmpegService
from creator_service.render_scratch_monitor import RenderScratchLimitExceeded, render_budget
from tasks.legacy_render_audio import AudioInputs
from tasks.legacy_render_contract import LegacyRequest
from tasks.legacy_render_effects import mix_effects

# Writes a partial file to its last argument, then ends as told.
WRITER = """#!/bin/sh
for last; do :; done
printf partial > "$last"
{ending}
"""


@pytest.fixture
def request_(tmp_path: Path) -> LegacyRequest:
    return LegacyRequest(1, "shorts_default", str(tmp_path / "artifacts"))


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    def install(ending: str) -> None:
        directory = tmp_path / "bin"
        directory.mkdir(exist_ok=True)
        program = directory / "ffmpeg"
        program.write_text(WRITER.format(ending=ending), encoding="utf-8")
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("PATH", str(directory), prepend=":")

    return install


def _concatenate(request: LegacyRequest) -> Path:
    return request.intermediate(
        "audio_concat.wav", lambda staged: FFmpegService().concatenate_audio(["a.wav"], staged),
    )


def _left(request: LegacyRequest) -> list[str]:
    return sorted(path.name for path in request.output("x").parent.iterdir())


@pytest.mark.parametrize("ending", ["kill -9 $$", "exit 1"], ids=["killed", "failed"])
def test_an_interrupted_concatenation_leaves_nothing_behind(
    request_: LegacyRequest, stand_in: Callable[[str], None], ending: str,
) -> None:
    # Given an FFmpeg that writes part of its output and dies.
    stand_in(ending)
    # When the narration sections are concatenated.
    with pytest.raises(RuntimeError, match="concat failed"):
        _concatenate(request_)
    # Then neither the final name nor a temporary one exists.
    assert _left(request_) == []


def test_the_scratch_cap_covers_an_intermediate_while_it_is_written(
    request_: LegacyRequest, stand_in: Callable[[str], None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a delivery whose scratch allowance is smaller than the partial file.
    monkeypatch.setenv("RENDER_SCRATCH_MAX_BYTES", "3")
    stand_in("exec sleep 30")
    # When the writer outgrows it.
    with render_budget("intermediate"), pytest.raises(RenderScratchLimitExceeded):
        _concatenate(request_)
    # Then the writer is stopped and nothing is left behind.
    assert _left(request_) == []


@pytest.mark.parametrize("ending", ["kill -9 $$", "exit 1"], ids=["killed", "failed"])
def test_optional_mixing_falls_back_without_leaving_partial_files(
    request_: LegacyRequest, stand_in: Callable[[str], None], tmp_path: Path, ending: str,
) -> None:
    # Given narration and an FFmpeg that never completes a mix.
    stand_in(ending)
    narration = tmp_path / "narration.wav"
    narration.write_bytes(b"narration")
    # When the optional effects run.
    audio = mix_effects(request_, AudioInputs(narration, None, [2.0, 2.0]), None)
    # Then the original narration is used and no partial intermediate remains.
    assert audio == narration
    assert _left(request_) == []


def test_a_normalization_that_reports_the_original_does_not_publish_its_partial_output(
    request_: LegacyRequest, stand_in: Callable[[str], None], tmp_path: Path,
) -> None:
    # Given a loudness pass that fails and answers with its input path instead of raising.
    stand_in("exit 1")
    source = tmp_path / "mixed.mp3"
    source.write_bytes(b"mixed")
    # When it is written through the staging boundary.
    audio = request_.intermediate(
        "audio_normalized.mp3", lambda staged: bgm_service.normalize_loudness(str(source), staged),
    )
    # Then the caller keeps the original and nothing was published.
    assert audio == source
    assert _left(request_) == []


def test_a_completed_intermediate_is_published_under_its_final_name(
    request_: LegacyRequest, stand_in: Callable[[str], None],
) -> None:
    # Given an FFmpeg that completes, and a stale intermediate of an earlier attempt.
    stand_in("exit 0")
    final = request_.output("audio_concat.wav")
    final.write_bytes(b"an earlier attempt")
    # When the concatenation succeeds.
    assert _concatenate(request_) == final
    # Then the complete file replaced it and only the final name exists.
    assert final.read_bytes() == b"partial"
    assert _left(request_) == ["audio_concat.wav"]
