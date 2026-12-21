"""Turning a fact into the string a cell shows.

Kept out of the painters because the same figure appears in a table, a footer, and a drill-down, and
a board whose IN FLIGHT row says `41.0s` while its event line says `41s` is a board that looks
unreliable even when every number in it is correct. It is also the only place the width budget is
decided: a column that must survive a 3-cell shrink needs its formatting chosen with that in mind,
not discovered during one.

Nothing here rounds a missing value into a zero. `None` returns the em dash, because an absent
measurement and a measurement of nothing are different statements and the board shows both.
"""

from __future__ import annotations

#: What a cell shows for a figure the stack never reported. One character wide, so a column's
#: layout does not shift depending on whether the answer arrived.
BLANK = "—"

#: Lanes are named by their policy, but the lane column is three cells wide at its narrowest and
#: `subagent` is eight characters. These are the words that fit, not abbreviations invented for
#: the table alone -- they are the same short names the harness uses when it speaks of a lane.
LANE_TAGS = {"subagent": "sub", "primary": "pri", "long": "long"}


def lane_tag(name: str) -> str:
    """The lane column's text for a lane name."""
    return LANE_TAGS.get(name, name)


def compact(value: int | None, *, places: int = 1) -> str:
    """A token count shortened for a column, keeping the thousands separator out.

    Thresholds are decimal rather than binary on purpose: every budget the board shows is a
    provider's published token count, and a provider's 350,000 becoming `341.8Ki` would make the
    dashboard disagree with the document the operator is holding.
    """
    if value is None:
        return BLANK
    number = float(value)
    for scale, suffix in ((1_000_000_000, "G"), (1_000_000, "M"), (1_000, "k")):
        if abs(number) >= scale:
            return f"{_trim(number / scale, places)}{suffix}"
    return str(int(number))


def _trim(number: float, places: int) -> str:
    text = f"{number:.{places}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def duration(seconds: float | None) -> str:
    """Elapsed time, at the one resolution ladder this TUI uses for it.

    `<1s` → `5s` → `47s` → `59s` → `1m0s` → `59m59s` → `1h0m` → `23h59m` → `1d4h`. A unit is
    always present, so nothing on screen is a bare number, and precision is dropped as the span
    grows:
    seconds within a minute, minutes within a day, nothing beyond. This is the only place that
    ladder is written down. There were three formatters here when this was fixed -- `duration`, an
    `age` that differed only by suppressing the tenth, and the header's `format_uptime`, which
    dropped seconds altogether -- so the same interval could read `2h 14m`, `2h14m` and `8040s` in
    three places on one screen, and a raw `time.monotonic()` difference reached the terminal as
    `270.2703822040057` twice over.

    **For elapsed time only.** A sub-second *measurement* -- time to first token, queue admission
    latency -- is a different kind of quantity, and under this ladder 0.4 seconds reads `0s`, which
    destroys the point of showing it. Those figures need their own formatter; do not route them
    here.

    **No figure on this ladder is ever a bare number, and no elapsed row ever reads `0s`.** Both
    were defects: the first printed `270.2703822040057`, the second makes a request younger than a
    second look stalled.
    """
    if seconds is None:
        return BLANK
    whole = max(0.0, float(seconds))
    if whole < 1.0:
        # Not `0s`. A request in its own first second is the commonest row on a busy board, and `0s`
        # reads as a stall -- the one false signal worth spending three characters to avoid. `<1s`
        # is the same resolution as every other rung on this ladder and states the truth it knows.
        return "<1s"
    if whole < 60.0:
        return f"{int(whole)}s"
    if whole < 3600.0:
        return f"{int(whole // 60)}m{int(whole % 60)}s"
    if whole < 86400.0:
        return f"{int(whole // 3600)}h{int(whole % 3600 // 60)}m"
    return f"{int(whole // 86400)}d{int(whole % 86400 // 3600)}h"


def per_second(tokens: int | None, seconds: float | None) -> str:
    """Generated tokens per second, or the dash when there is no window to divide by.

    A rate needs its denominator to mean anything: tokens without elapsed time is a count, and
    time without tokens is not a speed either. Both answers are the dash rather than a plausible
    zero, because `0.0/s` on a streaming row reads as a stalled engine and that is a claim about
    hardware.
    """
    if tokens is None or seconds is None or seconds <= 0.0 or tokens <= 0:
        return BLANK
    return f"{tokens / seconds:.1f}/s"


def percent(fraction: float | None, *, places: int = 1) -> str:
    if fraction is None:
        return BLANK
    return f"{fraction * 100.0:.{places}f}%"
