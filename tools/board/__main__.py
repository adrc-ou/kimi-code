"""``python3 -m board`` -- the board's only supported entry point.

A two-line module on purpose. The launcher runs exactly this, so the thing the operator experiences
is a package name rather than a script path, and the argument handling that development needs stays
where the rest of the loop lives.
"""

from __future__ import annotations

import sys

from .runtime import main

if __name__ == "__main__":
    sys.exit(main())
