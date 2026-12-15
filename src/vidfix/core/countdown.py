"""Broadcast-style countdown leader: black card, one number per second, a pip on each.

The last two seconds follow the "2-pop" convention: the 2 shows only for the
pip, then black and silence until the program starts at ``seconds``.
"""

from __future__ import annotations

from vidfix.core.caption import POSITIONS
from vidfix.core.generate import DEFAULT_TONE_LEVEL, TONE_HZ, escape_filter_path
from vidfix.exceptions import InvalidSpecError

COUNTDOWN_RANGE = (3, 30)
DEFAULT_COUNTDOWN = 10
PIP_MS = 40


def _check_seconds(seconds: int) -> int:
    low, high = COUNTDOWN_RANGE
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not low <= seconds <= high:
        raise InvalidSpecError(
            f"Countdown must be a whole number of seconds from {low} to {high}, not {seconds!r}."
        )
    return seconds


def check_countdown(seconds: int, duration: float) -> None:
    """Reject a countdown out of range, or one that leaves no program after it."""
    _check_seconds(seconds)
    if duration <= seconds:
        raise InvalidSpecError(
            f"A {seconds} s countdown needs a longer clip than {duration:g} s "
            "(the program starts after it)."
        )


def _number(value: int, start: float, end: float, fontfile: str) -> str:
    return (
        f"drawtext={fontfile}text='{value}':expansion=none:fontsize=h/2:fontcolor=white:"
        f"{POSITIONS['center']}:enable='gte(t,{start:g})*lt(t,{end:g})'"
    )


def countdown_video_filter(seconds: int, font: str | None) -> str:
    """-vf chain: black for t < seconds, number ``seconds - k`` from k to k+1 s.

    Numbers run down to 3; the 2 flashes only for the pop, then black.
    """
    _check_seconds(seconds)
    fontfile = f"fontfile='{escape_filter_path(font)}':" if font else ""
    card = f"drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='lt(t,{seconds})'"
    numbers = [_number(seconds - k, k, k + 1, fontfile) for k in range(seconds - 2)]
    pop = seconds - 2
    numbers.append(_number(2, pop, pop + PIP_MS / 1000, fontfile))
    return ",".join([card, *numbers])


def countdown_audio_filter(
    seconds: int, sample_rate: int = 48000, level: float | None = None
) -> str:
    """-af filter: a 1 kHz pip at whole seconds 0..seconds-2, silence until ``seconds``.

    Works on any channel layout; the program audio passes through after the countdown.
    Gating counts samples (``n``), so each pip starts exactly on its second. ``level`` is
    the pip level in dBFS (default -18, the line-up tone level).
    """
    _check_seconds(seconds)
    amplitude = 10 ** ((DEFAULT_TONE_LEVEL if level is None else level) / 20)
    pip = sample_rate * PIP_MS // 1000
    gate = f"lt(mod(n,{sample_rate}),{pip})*lt(n,{(seconds - 1) * sample_rate})"
    tone = f"{amplitude:.6f}*sin(2*PI*{TONE_HZ}*t)*{gate}"
    return f"aeval=exprs='if(lt(n,{seconds * sample_rate}),{tone},val(ch))':c=same"
