"""vidfix command-line interface."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from vidfix.core import attach as attach_mod
from vidfix.core import caption as caption_mod
from vidfix.core import convert as convert_mod
from vidfix.core import formats as formats_mod
from vidfix.core import generate as generate_mod
from vidfix.core import matrix as matrix_mod
from vidfix.core import presets as presets_mod
from vidfix.core import probe as probe_mod
from vidfix.core import verify as verify_mod
from vidfix.core.countdown import COUNTDOWN_RANGE
from vidfix.core.duration import NAMED_RESOLUTIONS, parse_duration, parse_fps, parse_resolution
from vidfix.core.ffmpeg import ProgressCallback, ProgressEvent
from vidfix.core.tracks import MOST_TRACKS
from vidfix.exceptions import VidfixError

app = typer.Typer(
    name="vidfix",
    help=(
        "Media toolkit: convert, generate, and verify videos and images to exact specs. "
        "Run with no arguments for an interactive wizard."
    ),
    rich_markup_mode="rich",
)
# A Windows console still defaults to a legacy code page, where printing
# "✓" raises UnicodeEncodeError and takes the whole command down with it.
# This module is the CLI entry point, so it owns its own streams.
for _stream in (sys.stdout, sys.stderr):
    with contextlib.suppress(AttributeError, ValueError, OSError):
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

console = Console()
err_console = Console(stderr=True)


def _show_version(value: bool) -> None:
    if value:
        from vidfix import __version__

        console.print(f"vidfix {__version__}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: bool = typer.Option(
        False, "--version", callback=_show_version, is_eager=True, help="Show the version and exit."
    ),
) -> None:
    """vidfix — exact-spec media, no syntax required (just run `vidfix`)."""
    if ctx.invoked_subcommand is None:
        from vidfix.interactive import wizard

        app(wizard())


def _fail(error: Exception, code: int = 1) -> NoReturn:
    err_console.print(f"[red]error:[/red] {escape(str(error))}")
    raise typer.Exit(code=code)


OpenFlag = Annotated[bool, typer.Option("--open", help="Open the result when done.")]
OverwriteFlag = Annotated[
    bool, typer.Option("--overwrite", "-y", help="Replace the output file if it already exists.")
]
InterlacedFlag = Annotated[
    bool | None,
    typer.Option(
        "--interlaced/--progressive",
        help="Interlaced video, top field first (e.g. 1080i: --res 1080p --fps 25 --interlaced); "
        "--progressive keeps whole frames even when the preset is interlaced.",
    ),
]
StartTcOpt = Annotated[
    str | None,
    typer.Option(
        "--start-tc",
        help="Start timecode stored in the file, e.g. 01:00:00:00 (';00' = drop-frame). "
        "--timecode burn-in starts from it too.",
    ),
]


ToneLevelOpt = Annotated[
    float | None,
    typer.Option(
        "--tone-level",
        help="Line-up tone level in dBFS on every channel, -60 to 0 (default -18; SMPTE: -20).",
    ),
]


def _interlaced(flag: bool | None, merged: dict[str, Any]) -> bool:
    """An explicit --interlaced/--progressive wins over the preset."""
    return flag if flag is not None else merged.get("interlaced") == "true"


def _scan(flag: bool | None, merged: dict[str, Any]) -> bool | None:
    """Like ``_interlaced``, but None (follow the source) when neither flag nor preset sets it."""
    if flag is None and "interlaced" not in merged:
        return None
    return _interlaced(flag, merged)


def _warn(warning: str) -> None:
    err_console.print(f"[yellow]warning:[/yellow] {escape(warning)}")


def _wrote(path: Path, note: str = "", open_file: bool = False) -> None:
    console.print(f"[green]✓[/green] wrote {escape(str(path))}{note}")
    console.print(f"  [dim]location:[/dim] {escape(str(path.resolve()))}")
    if open_file:
        typer.launch(str(path.resolve()))


_PIX_FMT_NAMES = {
    "yuv420p": "standard",
    "yuv420p10le": "10-bit",
    "yuv422p": "high color",
    "yuv444p": "full color",
}

_SCAN_NAMES = {
    "progressive": "progressive (whole frames)",
    "tff": "interlaced (top field first)",
    "bff": "interlaced (bottom field first)",
}

_SAMPLE_RATE_NAMES = {
    8000: "low quality",
    22050: "low quality",
    44100: "normal quality",
    48000: "normal quality",
    96000: "high quality",
    192000: "high quality",
}

_CHANNEL_NAMES = {
    1: "mono",
    2: "stereo (left+right)",
    6: "5.1 surround",
    8: "7.1 surround",
}


_COLOR_NAMES = {
    "bt709": "HD standard",
    "smpte170m": "SD standard",
    "bt470bg": "SD standard (PAL)",
    "bt2020nc": "UHD wide color",
}
_RANGE_NAMES = {"tv": "broadcast range", "pc": "full range"}


def _color_words(info: probe_mod.MediaInfo) -> str:
    """Plain words first: 'HD standard (bt709/bt709/bt709), broadcast range (tv)'."""
    name = _COLOR_NAMES.get(info.color_space or "")
    untagged = info.color == "unknown/unknown/unknown"
    standard = "not tagged" if untagged else f"{name} ({info.color})" if name else info.color
    if not info.color_range:
        return standard
    return (
        f"{standard}, {_RANGE_NAMES.get(info.color_range, info.color_range)} ({info.color_range})"
    )


def _verify_table(title: str, result: verify_mod.VerifyResult) -> Table:
    table = Table(title=escape(title))
    table.add_column("property", style="bold cyan")
    table.add_column("expected")
    table.add_column("actual")
    table.add_column("result")
    for check in result.checks:
        mark = "[green]PASS[/green]" if check.passed else "[red]FAIL[/red]"
        table.add_row(check.name, escape(check.expected), escape(check.actual), mark)
    return table


def _friendly_duration(seconds: float) -> str:
    """Plain-language duration: '5.01 seconds', '1m 30s (90.00 seconds)'."""
    if seconds < 60:
        return f"{seconds:.2f} seconds"
    minutes, secs = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    clock = f"{hours}h {minutes}m {secs}s" if hours else f"{minutes}m {secs}s"
    return f"{clock} ({seconds:.2f} seconds)"


class _ProgressBar:
    """Rich progress bar driven by FFmpeg ``-progress`` events."""

    def __init__(self, label: str, total_seconds: float) -> None:
        from rich.progress import BarColumn, Progress, TextColumn, TimeRemainingColumn

        self._progress = Progress(
            TextColumn("[bold blue]{task.description}"),
            BarColumn(),
            TextColumn("{task.percentage:>3.0f}%"),
            TimeRemainingColumn(),
            console=console,
        )
        self._task = self._progress.add_task(escape(label), total=total_seconds)

    def __enter__(self) -> ProgressCallback:
        self._progress.start()

        def on_progress(event: ProgressEvent) -> None:
            self._progress.update(self._task, completed=event.seconds)
            if event.done:
                self._progress.update(self._task, completed=self._progress.tasks[0].total or 0)

        return on_progress

    def __exit__(self, *exc: object) -> None:
        self._progress.stop()


@app.command(
    epilog=(
        "Examples:\n\n"
        "  vidfix generate -o bars.mp4 --fps 60 --duration 30s --res 720p\n\n"
        "  vidfix generate -o df.mp4 --fps 29.97 --pattern testsrc --timecode\n\n"
        "  vidfix generate -o tc.mov --fps 29.97 --start-tc 01:00:00;00 --timecode\n\n"
        "  vidfix generate -o xdcam.mxf --preset xdcam-1080i50 --start-tc 10:00:00:00\n\n"
        "  vidfix generate -o red.mp4 --pattern solid:red --audio none\n\n"
        "  vidfix generate -o leader.mxf --duration 30s --countdown 10 --mono-tracks 8\n\n"
        "  vidfix generate -o tone.wav --duration 3s --audio-layout left\n\n"
        "  vidfix generate -o card.png --res 1080p --text 'SCENE 1'"
    )
)
def generate(
    output: Annotated[
        Path,
        typer.Option(
            "-o",
            "--output",
            help="Output file path (.wav/.mp3/… → audio-only; .png/.jpg/… → picture).",
        ),
    ],
    fps: Annotated[
        str | None, typer.Option(help="Frame rate: 30, 59.94, or 30000/1001. Default 30.")
    ] = None,
    duration: Annotated[
        str | None, typer.Option(help="Duration: '30s', '1:30', or '90'. Default 5s.")
    ] = None,
    res: Annotated[
        str | None, typer.Option(help="Resolution: '1280x720', '720p', '4k'. Default 1280x720.")
    ] = None,
    pattern: Annotated[
        str,
        typer.Option(help="Test pattern: smpte, color-bars, testsrc, gradient, or solid:COLOR."),
    ] = "smpte",
    codec: Annotated[
        str | None,
        typer.Option(
            help="Video codec: h264, h265, prores, vp9, mpeg2, theora, xdcam (HD422, .mxf). "
            "Default fits the container."
        ),
    ] = None,
    audio: Annotated[
        str, typer.Option(help="Audio track: tone (1 kHz line-up tone), silence, none.")
    ] = "tone",
    audio_layout: Annotated[
        str | None,
        typer.Option(
            "--audio-layout",
            help=(
                "Audio channels: mono, stereo, 5.1, 7.1, "
                "left or right (2 channels, sound on one side)."
            ),
        ),
    ] = None,
    timecode: Annotated[
        bool,
        typer.Option(
            "--timecode",
            help="Burn in running timecode (HH:MM:SS:FF; drop-frame ';FF' for NTSC 29.97/59.94).",
        ),
    ] = False,
    text: Annotated[
        str | None, typer.Option("--text", help="Burn a caption into the video.")
    ] = None,
    position: Annotated[
        str,
        typer.Option(help="Caption placement: top/center/bottom, optionally -left/-right."),
    ] = "bottom",
    size: Annotated[
        str, typer.Option(help="Caption font size (pixels or expression like 'h/12').")
    ] = "h/12",
    color: Annotated[
        str, typer.Option(help="Caption font color, e.g. white, yellow, #ff0000.")
    ] = "white",
    start: Annotated[
        float | None, typer.Option(help="Show caption from this second onward.")
    ] = None,
    end: Annotated[float | None, typer.Option(help="Hide caption after this second.")] = None,
    preset: Annotated[
        str | None, typer.Option(help="Preset name for defaults ('vidfix preset list').")
    ] = None,
    start_tc: StartTcOpt = None,
    interlaced: InterlacedFlag = None,
    tone_level: ToneLevelOpt = None,
    slate: Annotated[
        bool,
        typer.Option(
            "--slate",
            help="Start with a 2-second card: name, date, start timecode, size, rate, scan.",
        ),
    ] = False,
    countdown: Annotated[
        int | None,
        typer.Option(
            min=COUNTDOWN_RANGE[0],
            max=COUNTDOWN_RANGE[1],
            help="Start with a countdown leader this many seconds long, with a pip each second "
            f"({COUNTDOWN_RANGE[0]}-{COUNTDOWN_RANGE[1]}, e.g. 10).",
        ),
    ] = None,
    mono_tracks: Annotated[
        int | None,
        typer.Option(
            "--mono-tracks",
            min=1,
            max=MOST_TRACKS,
            help="Sound as this many separate mono tracks (broadcast MXF usually has 8).",
        ),
    ] = None,
    overwrite: OverwriteFlag = False,
    open_: OpenFlag = False,
) -> None:
    """Create a synthetic test video with exact specs — no source file needed."""
    try:
        formats_mod.check_overwrite(overwrite, output, inputs=())
        merged = presets_mod.apply_preset(preset, fps=fps, duration=duration, res=res, codec=codec)
        total = parse_duration(merged.get("duration") or "5s")
        drop_frame = {"df": True, "ndf": False}.get(merged.get("timecode") or "")
        if fps is not None or start_tc is not None:
            drop_frame = None
        with _ProgressBar(f"generate {output.name}", total) as on_progress:
            generate_mod.generate(
                output,
                fps=merged.get("fps") or "30",
                duration=merged.get("duration") or "5s",
                res=merged.get("res") or "1280x720",
                pattern=pattern,
                codec=merged.get("codec"),
                audio=audio,
                layout=audio_layout,
                timecode=timecode,
                drop_frame=drop_frame,
                text=text,
                position=position,
                size=size,
                color=color,
                start=start,
                end=end,
                start_tc=start_tc,
                interlaced=_interlaced(interlaced, merged),
                tone_level=tone_level,
                slate=slate,
                countdown=countdown,
                mono_tracks=mono_tracks,
                on_progress=on_progress,
            )
    except VidfixError as exc:
        _fail(exc)
    _wrote(output, open_file=open_)


@app.command(
    epilog=(
        "Examples:\n\n"
        '  vidfix caption in.mp4 --text "Take 42" -o out.mp4\n\n'
        '  vidfix caption in.mp4 --text "INTRO" --position top --color yellow -o out.mp4\n\n'
        '  vidfix caption in.mp4 --text "3..2..1" --start 0 --end 3 -o out.mp4'
    )
)
def caption(
    input: Annotated[Path, typer.Argument(help="Source video file.")],
    output: Annotated[Path, typer.Option("-o", "--output", help="Output file path.")],
    text: Annotated[str, typer.Option("--text", help="Caption text to burn in.")],
    position: Annotated[
        str,
        typer.Option(help="Caption placement: top/center/bottom, optionally -left/-right."),
    ] = "bottom",
    size: Annotated[
        str, typer.Option(help="Font size (pixels or expression like 'h/12').")
    ] = "h/12",
    color: Annotated[str, typer.Option(help="Font color, e.g. white, yellow, #ff0000.")] = "white",
    start: Annotated[
        float | None, typer.Option(help="Show caption from this second onward.")
    ] = None,
    end: Annotated[float | None, typer.Option(help="Hide caption after this second.")] = None,
    overwrite: OverwriteFlag = False,
    open_: OpenFlag = False,
) -> None:
    """Burn a text caption into a video."""
    warnings: list[str] = []
    try:
        formats_mod.check_overwrite(overwrite, output, inputs=(input,))
        total = probe_mod.probe(input).duration
        with _ProgressBar(f"caption {output.name}", total) as on_progress:
            caption_mod.caption(
                input,
                output,
                text,
                position=position,
                size=size,
                color=color,
                start=start,
                end=end,
                on_progress=on_progress,
                on_warning=warnings.append,
            )
    except VidfixError as exc:
        _fail(exc)
    for warning in warnings:
        _warn(warning)
    _wrote(output, open_file=open_)


@app.command(
    epilog=(
        "Examples:\n\n"
        "  vidfix attach clip.mp4 --audio track.m4a -o out.mp4        (mux in an audio track)\n\n"
        "  vidfix attach clip.mp4 --audio en.wav --audio hi.mp3 -o out.mkv  (two audio tracks)\n\n"
        "  vidfix attach clip.mp4 --subs subs.srt -o out.mkv          (soft subtitle track)\n\n"
        "  vidfix attach clip.mp4 --subs subs.srt --burn -o out.mp4   (burn subs in)\n\n"
        "  vidfix attach clip.mp4 --audio track.m4a --subs subs.srt -o out.mkv"
    )
)
def attach(
    input: Annotated[Path, typer.Argument(help="Base video file.")],
    output: Annotated[Path, typer.Option("-o", "--output", help="Output file path.")],
    audio: Annotated[
        list[Path] | None,
        typer.Option(
            "--audio",
            help="Audio file for its own track (repeat for more); replaces the source audio.",
        ),
    ] = None,
    subs: Annotated[
        Path | None, typer.Option("--subs", help="Subtitle file (.srt/.vtt) to add.")
    ] = None,
    burn: Annotated[
        bool, typer.Option("--burn", help="Burn subtitles into the picture (else a soft track).")
    ] = False,
    overwrite: OverwriteFlag = False,
    open_: OpenFlag = False,
) -> None:
    """Attach an existing audio track and/or subtitle onto a video."""
    warnings: list[str] = []
    inputs = (input, *(audio or []), *([subs] if subs is not None else []))
    try:
        formats_mod.check_overwrite(overwrite, output, inputs=inputs)
        total = probe_mod.probe(input).duration
        with _ProgressBar(f"attach {output.name}", total) as on_progress:
            attach_mod.attach(
                input,
                output,
                audio=audio,
                subs=subs,
                burn=burn,
                on_progress=on_progress,
                on_warning=warnings.append,
            )
    except VidfixError as exc:
        _fail(exc)
    for warning in warnings:
        _warn(warning)
    _wrote(output, open_file=open_)


@app.command(
    epilog=(
        "Examples:\n\n"
        "  vidfix convert in.mp4 --fps 60 --duration 30s --res 1280x720 -o out.mp4\n\n"
        "  vidfix convert in.mp4 --preset df60 -o out.mp4    (preset defaults)\n\n"
        "  vidfix convert in.mp4 --fps 60 --smooth -o out.mp4   (motion-interpolated 30→60)\n\n"
        "  vidfix convert in.mp4 --duration 10s -o out.mp4      (stream-copy trim, instant)\n\n"
        "  vidfix convert in.mp4 --duration 60s --extend-mode loop -o out.mp4"
    )
)
def convert(
    input: Annotated[Path, typer.Argument(help="Source video file.")],
    output: Annotated[Path, typer.Option("-o", "--output", help="Output file path.")],
    fps: Annotated[
        str | None, typer.Option(help="Target frame rate: 30, 59.94, or 30000/1001.")
    ] = None,
    duration: Annotated[
        str | None,
        typer.Option(help="Target duration: '30s', '1:30', or '90'. Trims or extends."),
    ] = None,
    res: Annotated[
        str | None, typer.Option(help="Target resolution: '1280x720', '720p', '4k'.")
    ] = None,
    codec: Annotated[
        str | None,
        typer.Option(
            help="Video codec: h264, h265, prores, vp9, mpeg2, theora, xdcam (HD422, .mxf). "
            "Default fits the container."
        ),
    ] = None,
    preset: Annotated[
        str | None, typer.Option(help="Preset name for defaults ('vidfix preset list').")
    ] = None,
    smooth: Annotated[
        bool, typer.Option("--smooth", help="Motion-interpolate fps changes (minterpolate).")
    ] = False,
    extend_mode: Annotated[
        str,
        typer.Option(help="When target duration > source: 'freeze' last frame or 'loop'."),
    ] = "freeze",
    stretch: Annotated[
        bool, typer.Option("--stretch", help="Stretch to target resolution (no pad bars).")
    ] = False,
    audio: Annotated[
        str,
        typer.Option(
            help="Audio track: keep (source), tone (1 kHz line-up tone), silence, none.",
        ),
    ] = "keep",
    no_audio: Annotated[
        bool, typer.Option("--no-audio", hidden=True, help="Alias for --audio none.")
    ] = False,
    audio_tone: Annotated[
        bool, typer.Option("--audio-tone", hidden=True, help="Alias for --audio tone.")
    ] = False,
    audio_layout: Annotated[
        str | None,
        typer.Option(
            "--audio-layout",
            help=(
                "Reshape audio channels: mono, stereo, 5.1, 7.1, "
                "left or right (2 channels, sound on one side)."
            ),
        ),
    ] = None,
    precise: Annotated[
        bool, typer.Option("--precise", help="Force re-encode for frame-accurate trims.")
    ] = False,
    text: Annotated[
        str | None, typer.Option("--text", help="Burn a caption into the video.")
    ] = None,
    position: Annotated[
        str,
        typer.Option(help="Caption placement: top/center/bottom, optionally -left/-right."),
    ] = "bottom",
    size: Annotated[
        str, typer.Option(help="Caption font size (pixels or expression like 'h/12').")
    ] = "h/12",
    color: Annotated[
        str, typer.Option(help="Caption font color, e.g. white, yellow, #ff0000.")
    ] = "white",
    start: Annotated[
        float | None, typer.Option(help="Show caption from this second onward.")
    ] = None,
    end: Annotated[float | None, typer.Option(help="Hide caption after this second.")] = None,
    timecode: Annotated[
        bool, typer.Option("--timecode", help="Burn in a running timecode.")
    ] = False,
    start_tc: StartTcOpt = None,
    interlaced: InterlacedFlag = None,
    tone_level: ToneLevelOpt = None,
    overwrite: OverwriteFlag = False,
    open_: OpenFlag = False,
) -> None:
    """Transform an existing video to exact specs (stream-copies when possible)."""
    try:
        formats_mod.check_overwrite(overwrite, output, inputs=(input,))
        if audio == "keep":
            audio = "tone" if audio_tone else "none" if no_audio else "keep"
        merged = presets_mod.apply_preset(preset, fps=fps, duration=duration, res=res, codec=codec)
        target_duration = merged.get("duration")
        label = f"convert {output.name}"
        total = (
            parse_duration(target_duration) if target_duration else probe_mod.probe(input).duration
        )
        with _ProgressBar(label, total) as on_progress:
            plan = convert_mod.convert(
                input,
                output,
                fps=merged.get("fps"),
                duration=target_duration,
                res=merged.get("res"),
                codec=merged.get("codec"),
                smooth=smooth,
                extend_mode=extend_mode,
                stretch=stretch,
                audio=audio,
                layout=audio_layout,
                precise=precise,
                text=text,
                position=position,
                size=size,
                color=color,
                start=start,
                end=end,
                timecode=timecode,
                start_tc=start_tc,
                interlaced=_scan(interlaced, merged),
                tone_level=tone_level,
                on_progress=on_progress,
            )
    except VidfixError as exc:
        _fail(exc)
    for warning in plan.warnings:
        _warn(warning)
    mode = "stream copy" if plan.stream_copy else "re-encode"
    _wrote(output, f" ({mode})", open_file=open_)


@app.command(
    name="format",
    epilog=(
        "Examples:\n\n"
        "  vidfix format clip.mov -o clip.mp4      (any container → any container)\n\n"
        "  vidfix format clip.mp4 -o clip.gif      (palette-optimized gif)\n\n"
        "  vidfix format photo.png -o photo.webp   (image → image)\n\n"
        "  vidfix format clip.mp4 -o thumb.jpg     (first-frame grab)"
    ),
)
def format_cmd(
    input: Annotated[Path, typer.Argument(help="Source picture or video.")],
    output: Annotated[
        Path, typer.Option("-o", "--output", help="Output path; extension picks the format.")
    ],
    overwrite: OverwriteFlag = False,
    open_: OpenFlag = False,
) -> None:
    """Convert any picture or video to any other format (by output extension)."""
    warnings: list[str] = []
    try:
        formats_mod.check_overwrite(overwrite, output, inputs=(input,))
        if (
            formats_mod.media_kind(str(input)) == "video"
            and formats_mod.media_kind(str(output)) == "video"
        ):
            total = probe_mod.probe(input).duration
            with _ProgressBar(f"format {output.name}", total) as on_progress:
                formats_mod.to_format(
                    input, output, on_progress=on_progress, on_warning=warnings.append
                )
        else:
            formats_mod.to_format(input, output, on_warning=warnings.append)
    except VidfixError as exc:
        _fail(exc)
    for warning in warnings:
        _warn(warning)
    _wrote(output, open_file=open_)


@app.command(
    epilog=(
        "Exit code 0 when all checks pass, 1 otherwise — wire it straight into CI.\n\n"
        "Examples:\n\n"
        "  vidfix verify out.mp4 --fps 60 --duration 30s --res 1280x720\n\n"
        "  vidfix verify out.mp4 --fps 29.97 --codec h264 --json\n\n"
        "  vidfix verify out.mxf --sample-rate 48000 --channels 2 --start-tc 01:00:00:00\n\n"
        "  vidfix verify out.mxf --codec xdcam --pix-fmt yuv422p --field-order tff\n\n"
        "  vidfix verify out.mxf --loudness -23 --color bt709 --range tv\n\n"
        "  vidfix verify out.mxf --true-peak -1 --no-black --no-freeze --no-silence --legal"
    )
)
def verify(
    input: Annotated[Path, typer.Argument(help="Media file to verify.")],
    fps: Annotated[
        str | None, typer.Option(help="Expected frame rate: 30, 59.94, or 30000/1001.")
    ] = None,
    duration: Annotated[
        str | None, typer.Option(help="Expected duration: '30s', '1:30', or '90'.")
    ] = None,
    res: Annotated[
        str | None, typer.Option(help="Expected resolution: '1280x720', '720p', '4k'.")
    ] = None,
    codec: Annotated[
        str | None,
        typer.Option(help="Expected video codec: h264, h265, prores, vp9, mpeg2, xdcam."),
    ] = None,
    fps_tolerance: Annotated[
        float, typer.Option(help="Allowed fps deviation.")
    ] = verify_mod.DEFAULT_FPS_TOLERANCE,
    duration_tolerance: Annotated[
        float, typer.Option(help="Allowed duration deviation in seconds.")
    ] = verify_mod.DEFAULT_DURATION_TOLERANCE,
    channels: Annotated[
        int | None,
        typer.Option(
            min=1, help="Expected channels of the first audio track, e.g. 2 (stereo), 6 (5.1)."
        ),
    ] = None,
    sample_rate: Annotated[
        int | None, typer.Option(min=1, help="Expected audio sample rate in Hz, e.g. 48000.")
    ] = None,
    audio_tracks: Annotated[
        int | None, typer.Option(min=0, help="Expected number of audio tracks.")
    ] = None,
    pix_fmt: Annotated[
        str | None, typer.Option(help="Expected color format, e.g. yuv420p, yuv422p.")
    ] = None,
    start_tc: Annotated[
        str | None, typer.Option(help="Expected start timecode, e.g. 01:00:00;00.")
    ] = None,
    field_order: Annotated[
        str | None,
        typer.Option(help="Expected scan: progressive, tff (top field first), bff."),
    ] = None,
    loudness: Annotated[
        float | None,
        typer.Option(
            help="Expected loudness of the first audio track in LUFS "
            "(EBU R128: -23; ATSC A/85: -24)."
        ),
    ] = None,
    loudness_tolerance: Annotated[
        float, typer.Option(help="Allowed loudness deviation in LU.")
    ] = verify_mod.DEFAULT_LOUDNESS_TOLERANCE,
    color: Annotated[
        str | None,
        typer.Option(help="Expected color standard: bt709 (HD) or smpte170m (SD)."),
    ] = None,
    color_range: Annotated[
        str | None,
        typer.Option("--range", help="Expected range: tv (broadcast, 16-235) or pc (full)."),
    ] = None,
    true_peak: Annotated[
        float | None,
        typer.Option(
            "--true-peak",
            help="Highest allowed sound peak on any track in dBTP (EBU R128: -1; ATSC A/85: -2).",
        ),
    ] = None,
    no_black: Annotated[
        bool, typer.Option("--no-black", help="Fail on a black picture lasting 0.5 s or more.")
    ] = False,
    no_freeze: Annotated[
        bool, typer.Option("--no-freeze", help="Fail on a frozen picture lasting 2 s or more.")
    ] = False,
    no_silence: Annotated[
        bool, typer.Option("--no-silence", help="Fail on silence lasting 1 s or more.")
    ] = False,
    legal: Annotated[
        bool,
        typer.Option(
            "--legal",
            help="Fail unless picture levels stay in broadcast range "
            "(16-235; up to 1% of pixels per frame may stray).",
        ),
    ] = False,
    json_out: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON instead of a table.")
    ] = False,
) -> None:
    """Assert a file matches specs; exit 0 on pass, 1 on a failed check, 2 on bad usage."""
    specs = (
        *(fps, duration, res, codec, channels, sample_rate),
        *(audio_tracks, pix_fmt, start_tc, field_order, loudness, color, color_range),
        *(true_peak, no_black or None, no_freeze or None, no_silence or None, legal or None),
    )
    if all(spec is None for spec in specs):
        _fail(
            ValueError(
                "Nothing to verify: pass at least one of --fps/--duration/--res/--codec/"
                "--channels/--sample-rate/--audio-tracks/--pix-fmt/--start-tc/--field-order/"
                "--loudness/--color/--range/--true-peak/--no-black/--no-freeze/--no-silence/"
                "--legal."
            ),
            code=2,
        )
    try:
        result = verify_mod.verify(
            input,
            fps=parse_fps(fps) if fps else None,
            duration=parse_duration(duration) if duration else None,
            res=parse_resolution(res) if res else None,
            codec=codec,
            fps_tolerance=fps_tolerance,
            duration_tolerance=duration_tolerance,
            channels=channels,
            sample_rate=sample_rate,
            audio_tracks=audio_tracks,
            pix_fmt=pix_fmt,
            start_tc=start_tc,
            field_order=field_order,
            loudness=loudness,
            loudness_tolerance=loudness_tolerance,
            color=color,
            color_range=color_range,
            true_peak=true_peak,
            no_black=no_black,
            no_freeze=no_freeze,
            no_silence=no_silence,
            legal=legal,
        )
    except VidfixError as exc:
        _fail(exc, code=2)

    if json_out:
        console.print_json(result.model_dump_json())
    else:
        console.print(_verify_table(str(input), result))
    raise typer.Exit(code=0 if result.passed else 1)


@app.command(
    name="info",
    epilog="Examples:\n\n  vidfix info clip.mp4\n\n  vidfix info clip.mp4 --json | jq .fps",
)
def probe(
    input: Annotated[Path, typer.Argument(help="Media file to inspect.")],
    json_out: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON (jq-friendly).")
    ] = False,
) -> None:
    """Pretty-print media details in plain words: type, duration, fps, resolution, codecs."""
    try:
        info = probe_mod.probe(input)
    except VidfixError as exc:
        _fail(exc)

    if json_out:
        console.print_json(info.model_dump_json())
        return

    console.print(str(input), soft_wrap=True, markup=False, highlight=False, style="italic")
    table = Table(show_header=False)
    table.add_column(style="bold cyan")
    table.add_column()
    kind = "audio" if info.video_codec == "none" else "video"
    table.add_row("type", f"{info.container} {kind}")
    table.add_row("duration", _friendly_duration(info.duration))
    if info.video_codec == "none":
        table.add_row("video", "none")
    else:
        res_names = {str(v): k for k, v in NAMED_RESOLUTIONS.items()}
        res_name = res_names.get(info.resolution)
        table.add_row(
            "resolution", f"{res_name} ({info.resolution})" if res_name else info.resolution
        )
        table.add_row("fps", info.fps_display)
        table.add_row("video codec", info.video_codec)
        pix_name = _PIX_FMT_NAMES.get(info.pix_fmt or "")
        table.add_row(
            "color format", f"{pix_name} ({info.pix_fmt})" if pix_name else info.pix_fmt or "-"
        )
        if info.field_order:
            table.add_row("scan", _SCAN_NAMES.get(info.field_order, info.field_order))
        if info.color_space or info.color_range:
            table.add_row("color standard", _color_words(info))
    table.add_row("bitrate", f"{info.bitrate // 1000} kb/s" if info.bitrate else "-")
    if info.timecode:
        table.add_row("start timecode", info.timecode)
    if info.audio:
        if info.audio.sample_rate:
            rate_name = _SAMPLE_RATE_NAMES.get(info.audio.sample_rate)
            rate = (
                f"{rate_name} ({info.audio.sample_rate} Hz)"
                if rate_name
                else f"{info.audio.sample_rate} Hz"
            )
        else:
            rate = "?"
        channels = (
            _CHANNEL_NAMES.get(info.audio.channels, f"{info.audio.channels} channels")
            if info.audio.channels
            else "?"
        )
        row = f"{info.audio.codec} · {channels} · {rate}"
        if info.audio_track_count > 1:
            row += f" · {info.audio_track_count} tracks"
        table.add_row("audio", row)
    else:
        table.add_row("audio", "none")
    console.print(table)


app.command(name="probe", hidden=True)(probe)


@app.command(
    name="variants",
    epilog=(
        "Examples:\n\n"
        "  vidfix variants in.mp4 --fps 30,60 --res 720p,1080p -o variants/\n\n"
        "  vidfix variants in.mp4 --fps 29.97,59.94 --res 480p -o out/ --jobs 8"
    ),
)
def matrix(
    input: Annotated[Path, typer.Argument(help="Source video file.")],
    outdir: Annotated[Path, typer.Option("-o", "--output", help="Output directory.")],
    fps: Annotated[str, typer.Option(help="Comma-separated frame rates, e.g. '30,60'.")],
    res: Annotated[str, typer.Option(help="Comma-separated resolutions, e.g. '720p,1080p'.")],
    codec: Annotated[str, typer.Option(help="Video codec for all variants.")] = "h264",
    jobs: Annotated[
        int | None, typer.Option(help="Parallel FFmpeg processes (default: min(4, cpus)).")
    ] = None,
    overwrite: OverwriteFlag = False,
    open_: OpenFlag = False,
) -> None:
    """Generate the cartesian product of fps x resolution variants."""
    from rich.progress import BarColumn, Progress, TextColumn

    try:
        fps_list = matrix_mod.parse_list(fps, "fps")
        res_list = matrix_mod.parse_list(res, "resolution")
        planned = matrix_mod.plan_matrix(str(input), str(outdir), fps_list, res_list)
        formats_mod.check_overwrite(overwrite, *(job.output for job in planned), inputs=(input,))
        total = len(planned)
        progress = Progress(
            TextColumn("[bold blue]matrix"),
            BarColumn(),
            TextColumn("{task.completed}/{task.total}"),
            console=console,
        )
        with progress:
            task = progress.add_task("matrix", total=total)
            results = matrix_mod.run_matrix(
                input,
                outdir,
                fps_list,
                res_list,
                codec=codec,
                jobs=jobs,
                on_result=lambda _: progress.advance(task),
            )
    except VidfixError as exc:
        _fail(exc)

    table = Table(title=escape(f"{input} → {outdir}"))
    table.add_column("fps", style="bold cyan")
    table.add_column("res")
    table.add_column("output")
    table.add_column("result")
    for r in results:
        mark = "[green]OK[/green]" if r.ok else f"[red]FAIL[/red] {escape(str(r.error))}"
        table.add_row(r.job.fps, r.job.res, escape(r.job.output.name), mark)
    console.print(table)
    for warning in dict.fromkeys(w for r in results for w in r.warnings):
        _warn(warning)
    console.print(f"  [dim]location:[/dim] {escape(str(outdir.resolve()))}")
    if open_:
        typer.launch(str(outdir.resolve()))
    if not all(r.ok for r in results):
        raise typer.Exit(code=1)


app.command(name="matrix", hidden=True)(matrix)


preset_app = typer.Typer(help="Inspect built-in and user presets.", no_args_is_help=True)
app.add_typer(preset_app, name="preset")


@preset_app.command("list")
def preset_list() -> None:
    """List all presets (built-in + ~/.config/vidfix/presets.yaml)."""
    try:
        presets = presets_mod.load_presets()
    except VidfixError as exc:
        _fail(exc)
    table = Table()
    table.add_column("name", style="bold cyan")
    table.add_column("description")
    table.add_column("settings")
    for name, settings in sorted(presets.items()):
        description = settings.get("description") or (
            f"same as {settings['alias']}" if "alias" in settings else ""
        )
        rest = ", ".join(f"{k}={v}" for k, v in settings.items() if k != "description")
        table.add_row(name, escape(description), escape(rest))
    console.print(table)


@preset_app.command("show")
def preset_show(name: Annotated[str, typer.Argument(help="Preset name.")]) -> None:
    """Show one preset's settings."""
    try:
        settings = presets_mod.get_preset(name)
    except VidfixError as exc:
        _fail(exc)
    table = Table(title=escape(name), show_header=False)
    table.add_column(style="bold cyan")
    table.add_column()
    for key, value in settings.items():
        table.add_row(key, escape(str(value)))
    console.print(table)
