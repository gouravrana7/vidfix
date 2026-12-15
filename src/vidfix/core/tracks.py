"""Separate mono audio tracks, the way broadcast MXF files carry sound (often 8 of them).

Each track is its own lavfi input, mapped in order; the video's ``-vf`` stays untouched.
"""

from __future__ import annotations

from pathlib import Path

from vidfix.core.capabilities import CONTAINER_MAX_AUDIO_STREAMS
from vidfix.core.generate import SAMPLE_RATE, tone_source
from vidfix.exceptions import InvalidSpecError

MOST_TRACKS = 16

MAX_TRACKS: dict[str, int] = {
    **CONTAINER_MAX_AUDIO_STREAMS,
    ".mpg": 8,
    ".mpeg": 8,
    ".wav": 1,
    ".mp3": 1,
    ".flac": 1,
    ".aac": 1,
}


def check_mono_tracks(count: int, output: str) -> None:
    """Reject a track count below 1, above 16, or above what ``output`` can hold."""
    suffix = Path(output).suffix.lower()
    limit = min(MOST_TRACKS, MAX_TRACKS.get(suffix, MOST_TRACKS))
    if 1 <= count <= limit:
        return
    if count < 1 or limit == MOST_TRACKS:
        raise InvalidSpecError(
            f"Separate mono tracks: use 1 to {MOST_TRACKS} (8 is the broadcast norm); "
            f"you asked for {count}."
        )
    raise InvalidSpecError(
        f"{suffix} files hold at most {limit} audio track(s); you asked for {count}. "
        "Use .mxf, .mov or .mkv for more."
    )


def mono_track_args(
    count: int, input_index: int, tone: bool, tone_level: float | None, duration: float
) -> tuple[list[str], list[str]]:
    """Inputs and maps for ``count`` mono tracks at 48 kHz, each a 1 kHz tone or silence.

    ``input_index`` is the FFmpeg input number of the first track (1 after a video input).
    """
    source = (
        tone_source(duration, tone_level, "mono") if tone else f"anullsrc=r={SAMPLE_RATE}:cl=mono"
    )
    inputs = ["-f", "lavfi", "-i", source] * count
    maps = [arg for k in range(count) for arg in ("-map", f"{input_index + k}:a")]
    return inputs, maps
