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
    """Elapsed time, in the resolution a reader needs at that magnitude.

    Sub-minute figures keep a tenth because the board's own poll is one second and a table of
    `0s` rows would say nothing about which request is old. Past a minute the tenth is noise, and
    past an hour the minutes are.
    """
    if seconds is None:
        return BLANK
    whole = max(0.0, float(seconds))
    if whole < 60.0:
        return f"{whole:.1f}s"
    if whole < 3600.0:
        return f"{int(whole // 60)}m{int(whole % 60):02d}s"
    return f"{int(whole // 3600)}h{int(whole % 3600 // 60):02d}m"


def age(seconds: float | None) -> str:
    """How long a condition has been true, at the resolution an alarm row can spend.

    `duration` keeps a tenth below a minute because a request table has to tell 0.4s from 3.9s; an
    alarm that has held for fourteen seconds gains nothing from the tenth, and the row has about
    five columns for the whole figure. Past a minute the two agree, so this hands over. Formatting
    the figure here rather than at the call site is the point: `f"{seconds}s"` on a live board
    printed `4.839706295999349s`, because a real elapsed time is a float and the mock picture's were
    integers.
    """
    if seconds is None:
        return BLANK
    whole = max(0.0, float(seconds))
    if whole < 60.0:
        return f"{int(whole)}s"
    return duration(whole)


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
