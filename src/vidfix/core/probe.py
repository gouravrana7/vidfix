"""Media metadata probing.

Prefers system ``ffprobe -print_format json`` when available; falls back to
parsing the banner ``ffmpeg -i`` prints on stderr (imageio-ffmpeg ships no
ffprobe). Parsers are pure functions over captured text.
"""

from __future__ import annotations

import json
import re
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from vidfix.core.duration import FPS_LABELS, parse_fps
from vidfix.core.ffmpeg import FFmpegRunner
from vidfix.exceptions import ProbeError

MAJOR_BRANDS: dict[str, str] = {
    "isom": "mp4",
    "mp41": "mp4",
    "mp42": "mp4",
    "avc1": "mp4",
    "qt": "mov",
    "M4A": "m4a",
}


def friendly_container(demuxer: str, major_brand: str | None, path: str) -> str:
    """Human-friendly container name from the raw demuxer string.

    ffprobe's format_name is the demuxer alias list (e.g.
    "mov,mp4,m4a,3gp,3g2,mj2"); the format tag major_brand pins the real
    container (other demuxers can carry a stale brand tag copied from an mp4
    source, so it only counts for that family). When the brand is missing
    (mkv/webm), the file extension is the sanity fallback for multi-name demuxers.
    """
    names = demuxer.split(",")
    brand = (major_brand or "").strip() if "mov" in names else ""
    if brand in MAJOR_BRANDS:
        return MAJOR_BRANDS[brand]
    if brand.startswith("3g"):
        return "3gp"
    extension = Path(path).suffix.lstrip(".").lower()
    if extension and (extension in names or len(names) > 1):
        return extension
    return demuxer


class AudioInfo(BaseModel):
    """Audio stream summary."""

    codec: str
    sample_rate: int | None = None
    channels: int | None = None


class MediaInfo(BaseModel):
    """Normalized metadata for one media file."""

    path: str
    container: str
    demuxer: str | None = None
    major_brand: str | None = None
    duration: float
    video_duration: float | None = None
    width: int = 0
    height: int = 0
    fps: str = "0"
    video_codec: str = "none"
    pix_fmt: str | None = None
    bitrate: int | None = None
    audio: AudioInfo | None = None
    audio_track_count: int = 0
    subtitle_codecs: list[str] = []
    timecode: str | None = None
    field_order: str | None = None
    color_range: str | None = None
    color_space: str | None = None
    color_primaries: str | None = None
    color_transfer: str | None = None

    @property
    def color(self) -> str:
        """Matrix/primaries/transfer, e.g. ``bt709/bt709/bt709``."""
        parts = (self.color_space, self.color_primaries, self.color_transfer)
        return "/".join(part or "unknown" for part in parts)

    @property
    def fps_fraction(self) -> Fraction:
        return Fraction(self.fps)

    @property
    def fps_float(self) -> float:
        return float(self.fps_fraction)

    @property
    def resolution(self) -> str:
        return f"{self.width}x{self.height}"

    @property
    def fps_display(self) -> str:
        """QA-friendly fps text, e.g. ``59.940 (df60, 60000/1001)``."""
        label = FPS_LABELS.get(self.fps_fraction)
        exact = f"{label}, {self.fps}" if label else self.fps
        return f"{self.fps_float:.3f} ({exact})"


FIELD_ORDERS: dict[str, str] = {
    "progressive": "progressive",
    "tt": "tff",
    "tb": "tff",
    "bb": "bff",
    "bt": "bff",
}

PROGRESSIVE_ONLY_CODECS = frozenset({"theora", "vp8", "vp9", "av1"})


def _field_order(found: str | None, codec: str) -> str | None:
    """The probed field order; codecs that can't hold interlaced video are progressive."""
    return found or ("progressive" if codec in PROGRESSIVE_ONLY_CODECS else None)


def _banner_field_order(qualifier: str) -> str | None:
    """Field order from the pix_fmt qualifier, e.g. ``tv, bt709, top first``.

    FFmpeg itself writes top-field-first video with interleaved fields as
    "top coded first (swapped)" (``tb``), so that reads as top field first.
    """
    if "progressive" in qualifier:
        return "progressive"
    if "top coded first" in qualifier or "top first" in qualifier:
        return "tff"
    if "bottom coded first" in qualifier or "bottom first" in qualifier:
        return "bff"
    return None


def parse_ffprobe_json(payload: str, path: str) -> MediaInfo:
    """Build a :class:`MediaInfo` from ``ffprobe -print_format json`` output."""
    try:
        data: dict[str, Any] = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ProbeError(f"ffprobe returned invalid JSON for {path}") from exc

    fmt = data.get("format", {})
    streams = data.get("streams", [])
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    audio = audio_streams[0] if audio_streams else None
    if video is None and audio is None:
        raise ProbeError(f"No media streams found in {path}")

    video_fields: dict[str, Any] = {}
    if video is not None:
        rate = video.get("avg_frame_rate") or "0/0"
        if rate in ("0/0", "0"):
            rate = video.get("r_frame_rate") or "0/0"
        try:
            fps = parse_fps(rate)
        except Exception as exc:
            raise ProbeError(f"Cannot determine frame rate of {path} (got {rate!r})") from exc
        video_fields = {
            "width": int(video["width"]),
            "height": int(video["height"]),
            "fps": str(fps),
            "video_codec": video.get("codec_name", "unknown"),
            "pix_fmt": video.get("pix_fmt"),
            "field_order": _field_order(
                FIELD_ORDERS.get(str(video.get("field_order"))), video.get("codec_name", "unknown")
            ),
            "color_range": video.get("color_range"),
            "color_space": video.get("color_space"),
            "color_primaries": video.get("color_primaries"),
            "color_transfer": video.get("color_transfer"),
            "video_duration": _stream_duration(video),
        }

    duration = _first_float(fmt.get("duration"), (video or {}).get("duration")) or 0.0

    audio_info = None
    if audio is not None:
        audio_info = AudioInfo(
            codec=audio.get("codec_name", "unknown"),
            sample_rate=_first_int(audio.get("sample_rate")),
            channels=audio.get("channels"),
        )

    tagged = [fmt, *streams]
    timecode = next(
        (
            str(value)
            for item in tagged
            for key, value in item.get("tags", {}).items()
            if key.lower() == "timecode"
        ),
        None,
    )
    demuxer = fmt.get("format_name", "unknown")
    brand = str(fmt.get("tags", {}).get("major_brand", "")).strip() or None

    return MediaInfo(
        path=path,
        container=friendly_container(demuxer, brand, path),
        demuxer=demuxer,
        major_brand=brand,
        duration=duration,
        bitrate=_first_int(fmt.get("bit_rate")),
        audio=audio_info,
        audio_track_count=len(audio_streams),
        subtitle_codecs=[
            str(s.get("codec_name", "unknown"))
            for s in streams
            if s.get("codec_type") == "subtitle"
        ],
        timecode=timecode,
        **video_fields,
    )


_BANNER_INPUT_RE = re.compile(r"Input #0, ([^,]+(?:,[^,]+)*?), from ")
_BANNER_BRAND_RE = re.compile(r"major_brand\s*:\s*(\S+)")
_BANNER_TIMECODE_RE = re.compile(r"^\s+timecode\s*:\s*(\S+)", re.MULTILINE | re.IGNORECASE)
_BANNER_DURATION_RE = re.compile(
    r"Duration: (\d+):(\d{2}):(\d{2}(?:\.\d+)?)(?:, start: [\d.-]+)?, bitrate: (\d+|N/A)"
)
_BANNER_VIDEO_RE = re.compile(
    r"Stream #\d+:\d+.*?: Video: (?P<codec>\w+)[^,]*, (?P<pix_fmt>\w+)"
    r"(?:\((?P<qualifier>(?:[^()]|\([^)]*\))*)\))?, "
    r"(?P<width>\d+)x(?P<height>\d+)(?P<rest>.*)"
)
_BANNER_FPS_RE = re.compile(r"(\d+(?:\.\d+)?) fps")
_BANNER_TBR_RE = re.compile(r"(\d+(?:\.\d+)?) tbr")
_BANNER_AUDIO_RE = re.compile(
    r"Stream #\d+:\d+.*?: Audio: (?P<codec>\w+).*?, (?P<rate>\d+) Hz, "
    r"(?P<layout>\d+ channels|[\w.]+)"
)
_CHANNEL_LAYOUTS = {"mono": 1, "stereo": 2, "2.1": 3, "5.1": 6, "7.1": 8}


_FRAME_COUNT_RE = re.compile(r"frame=\s*(\d+)")
_DURATION_TAG_RE = re.compile(r"^(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


COLOR_RANGES = frozenset({"tv", "pc"})
_SHARED_COLOR_NAMES = frozenset({"bt709", "smpte170m", "smpte240m"})
_COLOR_TRIPLE_RE = re.compile(r"^[\w-]+/[\w-]+/[\w-]+$")


def _banner_color(qualifier: str) -> dict[str, str]:
    """Range and matrix/primaries/transfer from a banner qualifier such as
    ``tv, bt709, progressive`` (one name when all three match) or ``tv, a/b/c, top first``."""
    found: dict[str, str] = {}
    for part in (piece.strip() for piece in qualifier.split(",")):
        if part in COLOR_RANGES:
            found["color_range"] = part
        elif _COLOR_TRIPLE_RE.match(part) or part in _SHARED_COLOR_NAMES:
            space, primaries, transfer = part.split("/") if "/" in part else [part] * 3
            found |= {
                "color_space": space,
                "color_primaries": primaries,
                "color_transfer": transfer,
            }
    return found


def parse_ffmpeg_banner(stderr: str, path: str) -> MediaInfo:
    """Build a :class:`MediaInfo` from the ``ffmpeg -i`` stderr banner (fallback path)."""
    video = next(
        (
            found
            for found in _BANNER_VIDEO_RE.finditer(stderr)
            if "(attached pic)" not in found["rest"]
        ),
        None,
    )
    audio_m = _BANNER_AUDIO_RE.search(stderr)
    duration_m = _BANNER_DURATION_RE.search(stderr)
    if video is None and audio_m is None:
        raise ProbeError(f"Cannot probe {path}: not a recognizable media file.")

    duration = 0.0
    bitrate_text = "N/A"
    if duration_m:
        hours, minutes, seconds = (
            int(duration_m.group(1)),
            int(duration_m.group(2)),
            float(duration_m.group(3)),
        )
        duration = hours * 3600 + minutes * 60 + seconds
        bitrate_text = duration_m.group(4)

    video_fields: dict[str, Any] = {}
    if video is not None:
        fps_m = _BANNER_FPS_RE.search(video.group("rest")) or _BANNER_TBR_RE.search(
            video.group("rest")
        )
        if fps_m is None:
            raise ProbeError(f"Cannot determine frame rate of {path} from ffmpeg output.")
        video_fields = {
            "width": int(video.group("width")),
            "height": int(video.group("height")),
            "fps": str(parse_fps(fps_m.group(1))),
            "video_codec": video.group("codec"),
            "pix_fmt": video.group("pix_fmt"),
            "field_order": _field_order(
                _banner_field_order(video.group("qualifier") or ""), video.group("codec")
            ),
            **_banner_color(video.group("qualifier") or ""),
        }

    container_m = _BANNER_INPUT_RE.search(stderr)
    demuxer = container_m.group(1) if container_m else "unknown"
    brand_m = _BANNER_BRAND_RE.search(stderr)
    brand = brand_m.group(1) if brand_m else None
    timecode_m = _BANNER_TIMECODE_RE.search(stderr)

    audio_info = None
    if audio_m:
        audio_info = AudioInfo(
            codec=audio_m.group("codec"),
            sample_rate=int(audio_m.group("rate")),
            channels=_banner_channels(audio_m.group("layout")),
        )

    return MediaInfo(
        path=path,
        container=friendly_container(demuxer, brand, path),
        demuxer=demuxer,
        major_brand=brand,
        duration=duration,
        bitrate=int(bitrate_text) * 1000 if bitrate_text.isdigit() else None,
        audio=audio_info,
        audio_track_count=len(re.findall(r"Stream #\d+:\d+.*?: Audio:", stderr)),
        subtitle_codecs=re.findall(r"Stream #\d+:\d+.*?: Subtitle: (\w+)", stderr),
        timecode=timecode_m.group(1) if timecode_m else None,
        **video_fields,
    )


def probe(input_path: str | Path, runner: FFmpegRunner | None = None) -> MediaInfo:
    """Probe a media file, preferring system ffprobe over the ffmpeg-banner fallback."""
    path = Path(input_path)
    if not path.is_file():
        raise ProbeError(f"File not found: {path}")
    runner = runner or FFmpegRunner()

    ffprobe = runner.ffprobe_path
    if ffprobe:
        completed = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode == 0:
            return parse_ffprobe_json(completed.stdout, str(path))

    result = runner.run(["-i", str(path)], check=False)
    if result.returncode < 0:
        raise ProbeError(
            f"Cannot read {path}: the FFmpeg in use crashed while opening it. "
            "The file itself may be fine — installing FFmpeg system-wide usually "
            "fixes this, and vidfix will pick it up automatically."
        )
    return parse_ffmpeg_banner(result.stderr, str(path))


def with_video_duration(info: MediaInfo, runner: FFmpegRunner) -> MediaInfo:
    """``info`` with the picture's own length filled in.

    A file's length is its longest track, so with sound it can hide a shorter picture.
    When the file doesn't state it, the frames are counted (read, not decoded).
    """
    if info.video_duration is not None or info.video_codec == "none" or info.audio is None:
        return info
    result = runner.run(
        ["-i", info.path, "-map", "0:V:0", "-c", "copy", "-f", "null", "-"], check=False
    )
    counts = _FRAME_COUNT_RE.findall(result.stderr)
    if result.returncode != 0 or not counts or int(counts[-1]) == 0:
        return info
    return info.model_copy(update={"video_duration": float(int(counts[-1]) / info.fps_fraction)})


def _stream_duration(stream: dict[str, Any]) -> float | None:
    """A stream's own length: its duration field, or the DURATION tag mkv/webm use."""
    stated = _first_float(stream.get("duration"))
    if stated is not None:
        return stated
    tag = str(stream.get("tags", {}).get("DURATION", ""))
    match = _DURATION_TAG_RE.match(tag)
    if match is None:
        return None
    return int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])


def _banner_channels(layout: str) -> int | None:
    """Channel count from a banner layout: 'stereo', '5.1', or a bare '2 channels'."""
    if layout.endswith(" channels"):
        return int(layout.split()[0])
    return _CHANNEL_LAYOUTS.get(layout)


def _first_float(*values: Any) -> float | None:
    for value in values:
        try:
            if value is not None:
                return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _first_int(*values: Any) -> int | None:
    for value in values:
        try:
            if value is not None:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None
