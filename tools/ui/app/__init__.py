"""The application layer: the loop, focus, overlays, and the registry a module adds surface to.

Nothing in here knows what a lane, a token count or a container is. It knows that something can be
asked to paint into a rectangle, that a key means something, and that a card has an identity --
which
is the separation that lets the launch flow and the running dashboard share one engine rather than
each re-implementing the other (M2).
"""

from __future__ import annotations

__all__: list[str] = []
