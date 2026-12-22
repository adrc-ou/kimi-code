"""What the board can still see, and where that gets said.

The board has two kinds of bad news and they used to share one list. "The in-flight allowance is 91%
reserved" is a condition of the operator's workload. "The proxy is not answering" is a reason to
distrust the number in the first sentence. Rendering them alike -- both as alarms, both in the red
tier, both counted in the ALARMS title -- meant a missing input competed for attention with trouble,
and a board that could see nothing at all could still report `ALARMS none`, which is the same page
with the meanings reversed.

So sight is a separate fact, and it is stated in three places at once, because each answers a
different question:

* **the card it affects** marks its own title strip -- `CAPACITY  ·  no data` -- because that is the
  place the operator is already looking at the number that has no input;
* **the ALARMS card** states the worst loss under a heading that does not read as an alarm, and its
  title count stays a count of workload conditions: a dead proxy leaves that title with no numeral
  in it, which is exactly what makes a numeral there worth believing;
* **the alarms modal** lists every degraded input with its sentence and its internal reason, for the
  one person who has to debug the launch rather than act on the workload.

`CARD_SOURCES` is a declaration and not a derivation, because no general rule can know that LANES
reads the pool while STACK reads the collector. A card that is not listed gets no marker, which is
the safe direction: a widget stays silent about an input rather than accusing the wrong one.
"""

from __future__ import annotations

from typing import Any

from ui import units
from ui.flow.columns import longest

#: card id -> the sources its figures come from. See the module docstring for why this is a table.
CARD_SOURCES: dict[str, tuple[str, ...]] = {
    "capacity": ("proxy",),
    "throughput": ("proxy",),
    "requests": ("proxy",),
    "lanes": ("proxy",),
    # Two sources, because the container list arrives from the host while the policy and any local
    # engine arrive from the proxy. A card with two inputs can be half-informed, which is why
    # `card_marker` reports the worst state rather than the first one it finds.
    "stack": ("host", "proxy"),
}

#: The heading the aggregate list sits under. Deliberately not "alarms", and not "warnings": these
#: are statements about this interface, and the word that fits is the plain one.
HEADING = "data sources"


def records(p: Any) -> tuple:
    """The sight records on a props value, tolerant of a caller that has none.

    The mock frames and every painter test build props from fixtures, and the golden store is only
    trustworthy if an un-sighted props value renders exactly as it did before sight existed. Reading
    through `getattr` is what makes that true without every test having to learn the field.
    """
    return tuple(getattr(p, "sight", ()) or ())


def degraded(p: Any) -> tuple:
    return tuple(r for r in records(p) if getattr(r, "degraded", False))


#: Which loss an operator hears about first when there is room to name one. A source that is not
#: answering outranks one that has gone quiet, because an old figure still says something and a
#: figure with no input says nothing; among sources that did answer, the one missing more fields and
#: the one that went quiet longer are each worse than their counterpart.
STATE_RANK = {"silent": 0, "stale": 1, "ok": 2}


def _rank(record: Any) -> tuple:
    return (STATE_RANK.get(record.state, 1), -len(record.missing), -record.age_seconds)


def pick(records_wanted: tuple):
    """The worst of a set of sight records, or None when the set is empty.

    One ranking for every place the board has to choose -- a card's mark, the ALARMS row, the order
    of the modal's list -- because three hand-written orderings would be three that could disagree
    about which gap matters, and the operator reads them side by side.
    """
    return min(records_wanted, key=_rank) if records_wanted else None


def degraded_of(p: Any, sources: tuple[str, ...]) -> tuple:
    """The degraded records among the named sources, which is what a single card must weigh."""
    return tuple(r for r in records(p)
                 if r.source in sources and getattr(r, "degraded", False))


def worst(p: Any):
    """The degraded record worth naming on its own, or None when the board sees everything."""
    return pick(degraded(p))


#: The inputs an empty alarm list actually depends on, which is a different question from the ones
#: `CARD_SOURCES` answers and so needs its own line. The ALARMS card carries no title mark -- its
#: count is the operator's workload and nothing else -- so the table that decides marks cannot say
#: what *this* card's claim rests on. What the rules read is the pool and the policy (proxy), the
#: containers (compose), the host's snapshot and its answers (host); `session` is absent because no
#: rule reads a URL or an uptime.
ALARM_SOURCES: tuple[str, ...] = ("proxy", "host", "compose")


def _silent(p: Any, sources: tuple[str, ...]) -> bool:
    """Whether any of the named sources is not replying at all, as opposed to answering late.

    Three states reach a card and only one of them voids its evidence. `silent` is nobody's answer;
    `stale` is an answer with an age on it, and `partial` is an answer that left a field out -- both
    still say what they saw, and both are already caveated wherever they are shown. Conflating the
    three is what makes a card go quiet through a slow poll it survived, which is how an interface
    teaches its operator that an empty widget means nothing.
    """
    return any(r.state == "silent" for r in records(p) if r.source in sources)


def unseen(p: Any, card_id: str) -> bool:
    """Whether a card has lost an input outright -- the only gap that voids its empty list.

    `card_marker` is the right question for a title strip, where a caveat is always owed,
    and the wrong one for deciding whether emptiness may be *presented* as emptiness. A proxy that
    answered forty seconds ago, or answered with one figure left out, still reported its request
    table, and the mark belongs on the card that read it.
    """
    return _silent(p, CARD_SOURCES.get(card_id, ()))


def quiet_is_evidence(p: Any) -> bool:
    """Whether "nothing is wrong" is a finding on this board or an absence of facts.

    True while no input the rules read has gone silent. A board blind to the proxy has an empty
    alarm list for the same reason a board with a healthy stack does, and aging that emptiness --
    "quiet for 12m" -- is the one place where the two would look identical on screen. The gap is
    still stated, in this card's `data sources` row and in its modal; only not as a duration.
    """
    return not _silent(p, ALARM_SOURCES)


def card_line(p: Any, width: int) -> str:
    """One row on the ALARMS card naming what the board cannot see, "" when it can see everything.

    One row, with the heading always on it, rather than a heading above a list. This card's first
    customer is the operator's own workload, and a section that costs two rows is a section that
    gets dropped from a short card -- leaving the markers on the other cards with nothing anywhere
    to explain them. The heading is the explanation of *kind* ("this is the board talking about
    itself, not your traffic"), so it never falls away; the narrowest rung names only how many
    inputs are degraded, which is still a true sentence beside cards that each name their own.

    The full list, each with its internal reason, is in the modal that `[a]` opens.
    """
    bad = degraded(p)
    top = worst(p)
    if top is None:
        return ""
    head = HEADING if len(bad) == 1 else f"{HEADING} ({len(bad)})"
    # Both rungs fall back rather than printing a bare heading plus a colon: a record can reach here
    # with only `missing` filled in, and `data sources: ` is a row that says nothing.
    lost = top.lost or top.marker or "an input is incomplete"
    mark = top.marker or "no data"
    return longest(width, f"{head}: {lost}", f"{head}: {mark}", head)


def card_marker(p: Any, card_id: str) -> str:
    """The few words this card's title carries about a lost input, or "" when it has lost none.

    Two or three characters of vocabulary -- `no data`, `45s old` -- chosen from the affected card's
    own inputs rather than from the board as a whole, because a mark that names the wrong source is
    worse than no mark. The wording comes from the source table in `ui.app.live`, so a card never
    invents vocabulary of its own and the ALARMS card and the modal say the same thing in the same
    words.

    Kept faint by its callers and never amber: a coloured mark inside a widget is read as that
    widget's condition, and this is not a condition, it is a caveat on the figures above it.

    A card fed by two inputs -- STACK reads the host's containers and the proxy's policy -- shows
    one mark, and it shows the worse input's. A host that stopped arriving and a proxy that answered
    forty-five seconds ago are two different gaps, and marking the card `45s old` would describe the
    one the operator can least work around as though it were the harmless one.
    """
    top = pick(degraded_of(p, CARD_SOURCES.get(card_id, ())))
    return (top.marker or "no data") if top is not None else ""


def sight_lines(p: Any) -> list[tuple[str, str]]:
    """The modal's full account: one line per degraded input, plus the internal reason.

    Worst first, on the same ranking the card uses, because a person who opened this panel is
    reading it in order and the first line should be the one they cannot work around.

    Built here rather than in the view so the card and the modal cannot drift into describing the
    same loss in two different ways -- they share `card_line`'s wording and `HEADING` for the same
    reason.
    """
    bad = degraded(p)
    if not bad:
        return []
    bad = sorted(bad, key=_rank)
    out: list[tuple[str, str]] = [(f" {HEADING}", "")]
    for record in bad:
        out.append((f"   {record.noun}: {record.lost_long}", ""))
        if record.age_seconds and record.state == "stale":
            # The card's mark carries the age in two words (`45s old`) and its sentence does not, so
            # the modal is the only place the figure itself can appear -- and "gone quiet" without a
            # number is the difference between a slow cycle and a source that stopped being
            # observed.
            out.append((f"   {'':<{len(record.noun)}} {record.aged} "
                        f"{units.duration(record.age_seconds)} ago", ""))
        if record.detail:
            out.append((f"   {'':<{len(record.noun)}} technical: {record.detail}", ""))
        if record.missing:
            # A source that answered without a named field is a different gap from one that did not
            # answer, and the widgets already print `2/3` for it -- the modal spells out which.
            out.append((f"   {'':<{len(record.noun)}} not reported: {', '.join(record.missing)}",
                        ""))
    return out
