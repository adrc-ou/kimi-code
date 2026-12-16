#!/usr/bin/env python3
"""Tier 2 and tier 3 of the colour system, resolved once, with legibility as a computed guarantee.

Material 3's answer to "when may a colour be named" is a strict ladder: reference values,
system roles, then component roles -- and its colour system is organised into *pairs*: a container
and the ink legible on it. Textual solves the same problem mechanically, generating the muted and
lightened variants from eleven declared base colours and shipping a `$text-*` series guaranteed
readable on the `$*-muted` background it sits on. This module is that idea, over this project's
already-written arithmetic (M11).

The alternative was what the code did before step 3: the same promises expressed as bare
expressions at the point of need -- `alpha(DANGER, S1, .62)` inside a card, `mix(S1, PAPER, .10)`
inside a chart, one fixed ink quietly carrying seven different accent backgrounds. Each of those
*is* a legibility guarantee; none was stated as one. A guarantee that is not stated cannot be
tested, and it stops holding the first time someone adjusts a palette value whose consequences
they cannot see.

Two properties therefore hold here that held nowhere before.

**Derived values are computed at import and frozen.** The blends the frame used to perform while
painting now happen once per process. That is a testability change as much as a speed one: after
step 1 it was measured that patching `ui.chroma.tokens.ACC` changes *zero* pixels, because every
consumer had already copied the string into its own namespace at import time. One object looked up
per frame is a seam a test can move (section 3.5, M9).

**Guarantees come in classes, and a text floor is not a graphic floor.** `ink.primary` at 11.58:1 on
the card surface is a readability claim. `surface.plot` at 1.31:1 on the card is not -- it is a
separation claim, and demanding 4.5:1 of it would demand a plot ground that is no longer subtle.
Collapsing the two into one number is how a design system acquires a rule nobody obeys, so every
guarantee declares which class it belongs to and is judged on that basis.

`resolve()` raises rather than returning a theme that fails, and takes its palette as
data so that
a test can hand it one that *must* fail (M1, M24).
"""

from __future__ import annotations

import dataclasses

from ui.chroma import tokens as _tokens
from ui.chroma.math import alpha, contrast, mix

#: The three kinds of claim a colour pair can make, each judged on its own terms.
TEXT = "text"              #: readable ink: body text, labels, numbers
GRAPHIC = "graphic"        #: an mark, bar or rule that must be seen, not read
SEPARATION = "separation"  #: two adjacent surfaces that must not merge at a glance

#: Tier 1 as a table rather than as scattered module attributes, so `resolve` can be handed a
#: palette that is not this one. Every value a role is *derived from* belongs here; a constant a
#: widget reads unchanged -- `SURFACES`, and `STALE_MAX`, which is an age limit and not a colour --
#: stays out of the table because resolving it would invent a role nobody asked for.
REFERENCE = {name: getattr(_tokens, name) for name in (
    "ACC", "AMB", "AXIS", "CYA", "DANGER", "DIM", "FAINT", "GRID", "GRID_SOFT", "GRN", "MAG",
    "METER_BODY", "ORG", "PAPER", "RED", "ROOMY", "S1", "S2", "S3", "TAB_INK", "TXT",
    "VIO", "VOID", "WHITE",
)}


class ThemeError(RuntimeError):
    """A legibility guarantee could not be met. The theme must not be painted with."""


@dataclasses.dataclass(frozen=True)
class Guarantee:
    """One stated promise: this ink, on that ground, by at least this much, of this kind."""

    label: str
    ink: str
    ground: str
    floor: float
    kind: str = TEXT

    def measure(self) -> float:
        return contrast(self.ink, self.ground)

    def violation(self) -> str | None:
        ratio = self.measure()
        if ratio < self.floor:
            return (f"{self.label} measures {ratio:.2f}:1 against a promised "
                    f"{self.floor:.2f}:1 ({self.kind})")
        return None


@dataclasses.dataclass(frozen=True)
class Theme:
    """Everything a painter may ask for, already resolved and already proven."""

    surface: dict[str, str]
    ink: dict[str, str]
    state: dict[str, str]
    identity: dict[str, str]
    component: dict[str, str]
    strength: dict[str, float]
    guarantees: tuple[Guarantee, ...]

    def accent_of(self, card: str) -> str:
        """A card's address, never its mood (M12)."""
        if card not in self.identity:
            raise KeyError(f"{card!r} has no dealt identity. The registry deals one per card; a "
                           f"widget that quietly fell back to a default accent would be exactly as "
                           f"lost as one painted in its neighbour's colour.")
        return self.identity[card]


def resolve(**palette: str) -> Theme:
    """Build the whole system from tier-1 values, then prove it satisfies what it claims.

    Every expression below is the expression that used to sit at the point of use, unchanged, so the
    golden grids come back identical -- the test that this is a refactor and not a redesign.

    Any tier-1 name may be overridden by keyword precisely so that a caller can construct a palette
    that violates a guarantee. Reading module globals instead would make the central safety claim of
    this module untestable, which is the defect M1 exists to prevent.
    """
    ref = {**REFERENCE, **palette}

    surface = {
        "page": ref["VOID"],
        "card": ref["S1"],
        "raised": ref["S2"],
        "sunken": ref["S3"],
        # Raised rather than inset: dark-on-dark cannot show a well, so the plot ground lifts
        # off the card and the meter groove is the one place that still reads as carved in.
        "plot": mix(ref["S1"], ref["PAPER"], .10),
        "ticker": mix(ref["S2"], ref["VOID"], .45),
        "drain": ref["DANGER"],
    }
    ink = {
        "primary": ref["TXT"],
        "secondary": ref["DIM"],
        "tertiary": ref["FAINT"],
        "axis": ref["AXIS"],
        "on_tab": ref["TAB_INK"],
        "on_drain": ref["WHITE"],
        # Chrome that must recede without vanishing, in measured steps.
        "brand": mix(ref["VIO"], ref["TXT"], .2),
        "meta": mix(ref["TXT"], ref["S1"], .28),
        "log_line": mix(ref["TXT"], ref["S1"], .30),
        "token": mix(ref["TXT"], ref["S1"], .05),
        "fold_note": mix(ref["AMB"], ref["TXT"], .3),
        "quiet": mix(ref["TXT"], ref["S1"], .22),
    }
    state = {
        "alarm": ref["RED"],
        "danger": ref["DANGER"],
        "calm": ref["GRN"],
        "warn": ref["AMB"],
        "hot": ref["ORG"],
        "roomy": ref["ROOMY"],
    }
    # Identity is dealt and stable, which is what lets the operator keep finding a card by
    # peripheral vision while it reports something wrong (M12).
    #
    # `module` holds MAG rather than sharing throughput's CYA. The duplicate was inherited from the
    # first mockup, when only six cards existed, and the palette has now grown by the one hue the
    # six did not already cover: two cards wearing one identity is exactly the failure M12 exists
    # to prevent, and an operator who finds a card by colour should not have to know which band it
    # was in.
    identity = {
        "capacity": ref["ACC"],
        "throughput": ref["CYA"],
        "requests": ref["AMB"],
        "lanes": ref["VIO"],
        "alarms": ref["RED"],
        "stack": ref["GRN"],
        "module": ref["MAG"],
    }
    component = {
        "rail_alarm": alpha(ref["DANGER"], ref["S1"], .62),
        "gridline": ref["GRID_SOFT"],
        "gridline_bright": mix(ref["GRID"], ref["TXT"], .70),
        "baseline": ref["GRID"],
        "ring": ref["S2"],
        "meter_reading": mix(ref["ACC"], ref["TXT"], .3),
    }
    # One strength today. It was two -- a fill and a bloom, "one ink at two alphas, tuned
    # together" -- until the bloom was rejected on both grounds and its constant became `None`,
    # which is a value a palette should not be carrying. Kept as a map because the next alpha a
    # meter needs belongs here rather than back inside the widget that draws it.
    strength = {"meter_body": ref["METER_BODY"]}

    guarantees = [
        Guarantee("ink.primary on surface.card", ink["primary"], surface["card"], 7.0, TEXT),
        Guarantee("ink.secondary on surface.card", ink["secondary"], surface["card"], 4.5, TEXT),
        Guarantee("ink.tertiary on surface.card", ink["tertiary"], surface["card"], 3.0, TEXT),
        Guarantee("ink.axis on surface.card", ink["axis"], surface["card"], 3.0, TEXT),
        Guarantee("ink.quiet on surface.card", ink["quiet"], surface["card"], 3.0, TEXT),
        Guarantee("ink.on_drain on surface.drain", ink["on_drain"], surface["drain"], 4.5, TEXT),
        Guarantee("state.alarm on surface.card", state["alarm"], surface["card"], 4.5, GRAPHIC),
        Guarantee("state.calm on surface.card", state["calm"], surface["card"], 3.0, GRAPHIC),
        Guarantee("state.warn on surface.card", state["warn"], surface["card"], 3.0, GRAPHIC),
        Guarantee("surface.card against surface.page", surface["card"], surface["page"],
                  1.22, SEPARATION),
        Guarantee("surface.plot against surface.card", surface["plot"], surface["card"],
                  1.25, SEPARATION),
        Guarantee("surface.sunken against surface.card", surface["sunken"], surface["card"],
                  1.10, SEPARATION),
        Guarantee("surface.raised against surface.card", surface["raised"], surface["card"],
                  1.10, SEPARATION),
        Guarantee("component.rail_alarm against surface.card", component["rail_alarm"],
                  surface["card"], 1.40, GRAPHIC),
    ]
    # The promise TAB_INK exists to keep, stated once instead of hoped for: one ink, every accent it
    # will ever sit on, and the tightest of them still clearing large-text contrast.
    guarantees += [Guarantee(f"ink.on_tab on identity.{name}", ink["on_tab"], colour, 7.0, TEXT)
                   for name, colour in identity.items()]

    theme = Theme(surface=surface, ink=ink, state=state, identity=identity, component=component,
                  strength=strength, guarantees=tuple(guarantees))
    violations = [msg for msg in (g.violation() for g in guarantees) if msg]
    if violations:
        raise ThemeError("theme does not satisfy its own guarantees:\n  " + "\n  ".join(violations))
    return theme


#: The one resolved theme. Painters read roles off it instead of blending at the point of use, so a
#: guarantee is checked once at import rather than assumed on every frame.
THEME = resolve()
