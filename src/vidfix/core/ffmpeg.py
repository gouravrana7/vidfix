"""FFmpeg binary discovery and subprocess execution.

Command *construction* lives in the feature modules as pure functions returning
``list[str]``; this module only discovers binaries and runs commands, streaming
``-progress`` output to an optional callback.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from vidfix.exceptions import ConversionError, FFmpegNotFoundError, InvalidSpecError

BASE_FLAGS: tuple[str, ...] = ("-hide_banner", "-nostdin", "-y")

VIDEO_CODECS: dict[str, tuple[str, ...]] = {
    "h264": ("-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast", "-crf", "23"),
    "h265": (
        "-c:v", "libx265", "-pix_fmt", "yuv420p", "-preset", "fast", "-crf", "28",
        "-tag:v", "hvc1",
    ),
    "prores": ("-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le"),
    "vp9": ("-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "32", "-pix_fmt", "yuv420p"),
    "mpeg2": ("-c:v", "mpeg2video", "-pix_fmt", "yuv420p", "-qscale:v", "4"),
    "theora": ("-c:v", "libtheora", "-q:v", "7"),
    "xdcam": (
        "-c:v", "mpeg2video", "-pix_fmt", "yuv422p", "-profile:v", "0", "-level:v", "2",
        "-b:v", "50M", "-minrate", "50M", "-maxrate", "50M",
        "-bufsize", "17825792", "-rc_init_occupancy", "17825792",
        "-g", "12", "-bf", "2", "-flags", "+cgop", "-sc_threshold", "1000000000",
        "-intra_vlc", "1", "-non_linear_quant", "1", "-dc", "10", "-qmin", "1", "-qmax", "12",
    ),
}  # fmt: skip

FAST_OVERRIDES: dict[str, tuple[str, ...]] = {
    "h264": ("-preset", "veryfast"),
    "h265": ("-preset", "ultrafast"),
    "vp9": ("-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1"),
}

CODEC_PROBE_NAMES: dict[str, str] = {
    "h264": "h264",
    "h265": "hevc",
    "prores": "prores",
    "vp9": "vp9",
    "mpeg2": "mpeg2video",
    "theora": "theora",
    "xdcam": "mpeg2video",
}

CONTAINER_CODECS: dict[str, str] = {
    ".webm": "vp9",
    ".ogv": "theora",
    ".mpg": "mpeg2",
    ".mpeg": "mpeg2",
    ".mxf": "mpeg2",
}


def default_codec_for(output: str) -> str:
    """The video codec that plays in ``output``'s container (h264 for most)."""
    return CONTAINER_CODECS.get(Path(output).suffix.lower(), "h264")


def video_codec_args(codec: str, output: str | None = None, fast: bool = False) -> list[str]:
    """Encoder arguments for a supported codec name.

    When ``output`` is given, codecs the target container can't hold fail early
    with a friendly message instead of a cryptic (or silently broken) FFmpeg run.
    AVI stores no frame timestamps, so H.264/H.265 there go without B-frames: with them
    the picture runs late against the sound.
    ``fast`` swaps in quicker encoder settings (FAST_OVERRIDES) — right for
    synthetic test patterns, where compression efficiency doesn't matter.
    """
    if codec not in VIDEO_CODECS:
        supported = ", ".join(sorted(VIDEO_CODECS))
        raise InvalidSpecError(f"Unsupported codec {codec!r}; expected one of: {supported}.")
    if output is not None:
        if output.lower().endswith(".gif"):
            raise InvalidSpecError(
                "GIF output needs palette conversion; use 'vidfix format <video> -o out.gif'."
            )
        from vidfix.core.capabilities import validate_codec

        validate_codec(codec, output)
    args = list(VIDEO_CODECS[codec])
    if output is not None and output.lower().endswith(".avi") and codec in ("h264", "h265"):
        args += ["-bf", "0"]
    extra = FAST_OVERRIDES.get(codec, ()) if fast else ()
    for flag, value in zip(extra[::2], extra[1::2], strict=True):
        if flag in args:
            args[args.index(flag) + 1] = value
        else:
            args += [flag, value]
    return args


_CONTAINER_AUDIO: dict[str, list[str]] = {
    ".webm": ["-c:a", "libopus"],
    ".ogv": ["-c:a", "libvorbis"],
    ".mpg": ["-c:a", "mp2"],
    ".mpeg": ["-c:a", "mp2"],
    ".mxf": ["-c:a", "pcm_s24le", "-ar", "48000"],
    ".wav": ["-c:a", "pcm_s24le"],
    ".avi": ["-c:a", "pcm_s16le"],
}


def xdcam_gop(codec_args: list[str], fps: Fraction) -> list[str]:
    """XDCAM HD422 GOP length: 12 frames for 25/50 Hz rates, 15 for 29.97/59.94/23.976."""
    gop = "12" if round(fps) % 25 == 0 else "15"
    at = codec_args.index("-g") + 1
    return [*codec_args[:at], gop, *codec_args[at + 1 :]]


def interlaced_args(codec_args: list[str]) -> list[str]:
    """Codec arguments that encode interlaced fields (joined to any existing ``-flags``)."""
    if "-flags" not in codec_args:
        return [*codec_args, "-flags", "+ildct+ilme"]
    at = codec_args.index("-flags") + 1
    return [*codec_args[:at], codec_args[at] + "+ildct+ilme", *codec_args[at + 1 :]]


AAC_KBPS_PER_CHANNEL = 128


def audio_codec_args(output: str, channels: int | None = None) -> list[str]:
    """Audio encoder arguments picked by output container extension.

    AAC gets 128 kb/s for mono/stereo and 128k a channel above that: at 64k a
    channel a 5.1 line-up tone came out up to 3.7 dB hot on the center channel.
    """
    count = channels or 2
    kbps = AAC_KBPS_PER_CHANNEL * (count if count > 2 else 1)
    return list(
        _CONTAINER_AUDIO.get(Path(output).suffix.lower(), ["-c:a", "aac", "-b:a", f"{kbps}k"])
    )


_STDERR_LIMIT = 64_000


@dataclass(frozen=True)
class ProgressEvent:
    """A snapshot of FFmpeg's ``-progress`` output."""

    seconds: float
    frame: int | None = None
    speed: float | None = None
    done: bool = False


@dataclass(frozen=True)
class FFmpegResult:
    """Outcome of a completed FFmpeg run."""

    args: tuple[str, ...]
    returncode: int
    stderr: str


ProgressCallback = Callable[[ProgressEvent], None]


def find_ffmpeg() -> str:
    """Locate an FFmpeg binary: bundled imageio-ffmpeg first, then system PATH."""
    try:
        import imageio_ffmpeg

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        system = shutil.which("ffmpeg")
        if system:
            return system
    raise FFmpegNotFoundError(
        "No FFmpeg binary found. Install vidfix with its dependencies "
        "(imageio-ffmpeg bundles FFmpeg) or install ffmpeg on your PATH."
    )


def find_ffprobe(ffmpeg_path: str | None = None) -> str | None:
    """Locate ffprobe: next to the FFmpeg in use first, then on PATH, else None.

    imageio-ffmpeg bundles no ffprobe; probing then reads FFmpeg's own output.
    """
    if ffmpeg_path is not None:
        ffmpeg = Path(ffmpeg_path)
        sibling = ffmpeg.with_name("ffprobe.exe" if ffmpeg.suffix.lower() == ".exe" else "ffprobe")
        if sibling.is_file():
            return str(sibling)
    return shutil.which("ffprobe")


def parse_progress_line(line: str) -> tuple[str, str] | None:
    """Parse one ``key=value`` line from FFmpeg ``-progress`` output."""
    line = line.strip()
    if not line or "=" not in line:
        return None
    key, _, value = line.partition("=")
    return key.strip(), value.strip()


def progress_events(lines: Iterable[str]) -> Iterable[ProgressEvent]:
    """Convert a stream of ``-progress`` lines into :class:`ProgressEvent`s.

    FFmpeg emits blocks of key=value pairs terminated by a ``progress=`` line.
    """
    seconds = 0.0
    frame: int | None = None
    speed: float | None = None
    for raw in lines:
        parsed = parse_progress_line(raw)
        if parsed is None:
            continue
        key, value = parsed
        if key == "out_time_us" and value.lstrip("-").isdigit():
            seconds = max(0.0, int(value) / 1_000_000)
        elif key == "frame" and value.isdigit():
            frame = int(value)
        elif key == "speed" and value.endswith("x"):
            try:
                speed = float(value[:-1])
            except ValueError:
                speed = None
        elif key == "progress":
            yield ProgressEvent(seconds=seconds, frame=frame, speed=speed, done=value == "end")


class FFmpegRunner:
    """Runs FFmpeg commands with captured stderr and optional progress reporting."""

    def __init__(self, ffmpeg_path: str | None = None, ffprobe_path: str | None = None) -> None:
        self._ffmpeg_path = ffmpeg_path
        self._ffprobe_path = ffprobe_path
        self._ffprobe_resolved = ffprobe_path is not None

    @property
    def ffmpeg_path(self) -> str:
        if self._ffmpeg_path is None:
            self._ffmpeg_path = find_ffmpeg()
        return self._ffmpeg_path

    @property
    def ffprobe_path(self) -> str | None:
        if not self._ffprobe_resolved:
            self._ffprobe_path = find_ffprobe(self.ffmpeg_path)
            self._ffprobe_resolved = True
        return self._ffprobe_path

    def build_command(self, args: list[str], with_progress: bool = False) -> list[str]:
        """Prepend the binary path and base flags to feature-built arguments."""
        command = [self.ffmpeg_path, *BASE_FLAGS]
        if with_progress:
            command += ["-progress", "pipe:1", "-nostats"]
        return command + args

    def run(
        self,
        args: list[str],
        on_progress: ProgressCallback | None = None,
        check: bool = True,
    ) -> FFmpegResult:
        """Execute FFmpeg with ``args`` (everything after the base flags).

        Raises :class:`ConversionError` (with the stderr tail) on a non-zero
        exit when ``check`` is true.
        """
        command = self.build_command(args, with_progress=on_progress is not None)
        try:
            if on_progress is None:
                completed = subprocess.run(command, capture_output=True, text=True, check=False)
                result = FFmpegResult(
                    args=tuple(command),
                    returncode=completed.returncode,
                    stderr=completed.stderr[-_STDERR_LIMIT:],
                )
            else:
                result = self._run_with_progress(command, on_progress)
        except FileNotFoundError as exc:
            raise FFmpegNotFoundError(f"FFmpeg binary vanished: {command[0]}") from exc

        if check and result.returncode != 0:
            raise ConversionError(
                f"FFmpeg exited with code {result.returncode}",
                stderr=result.stderr,
                returncode=result.returncode,
            )
        return result

    def _run_with_progress(self, command: list[str], on_progress: ProgressCallback) -> FFmpegResult:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        stderr_chunks: list[str] = []

        def drain_stderr() -> None:
            if process.stderr is not None:
                for chunk in process.stderr:
                    stderr_chunks.append(chunk)

        drain = threading.Thread(target=drain_stderr, daemon=True)
        drain.start()

        if process.stdout is not None:
            for event in progress_events(iter(process.stdout.readline, "")):
                on_progress(event)

        returncode = process.wait()
        drain.join(timeout=5)
        stderr = "".join(stderr_chunks)
        return FFmpegResult(
            args=tuple(command), returncode=returncode, stderr=stderr[-_STDERR_LIMIT:]
        )

    def version(self) -> str:
        """Return the first line of ``ffmpeg -version`` output."""
        completed = subprocess.run(
            [self.ffmpeg_path, "-version"], capture_output=True, text=True, check=False
        )
        first_line = completed.stdout.splitlines()[0] if completed.stdout else ""
        return first_line or "unknown"
