"""The terminal, owned: capabilities, keys, the alternate screen, and the emitter.

This is the layer that talks to a real terminal, and the only one allowed to. Nothing above it
emits an escape sequence and nothing in it knows what a card is.
"""

from __future__ import annotations
