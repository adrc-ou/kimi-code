"""The harness board: what the operator sees while the stack is running.

This is the *application*, and :mod:`ui` is the engine under it. The split is the one
``docs/dashboard-architecture.md`` has been driving at since step 0: ``ui`` knows cells, colour
tiers, constraint solving and how to hand a terminal to a child process, and nothing about tokens,
lanes, or ComfyUI; this package knows every one of those and paints them with that engine.

Three modules, named for what they own rather than for their position in a rename:

``cards``     the approved picture -- seven card painters, the band plan, and the props every
painter
              is handed by value
``spec``      the conformance checks that judge that picture, both glyph registers, both alarm
states
``runtime``   the loop: the terminal, the sources, the key dispatch, and the command-line surface

Import the module you want -- ``from board import cards as board`` -- and not this package for its
contents. There is deliberately no re-export here, and the reason is a defect this repository
already documented (§3.5: *import freezes a name, so the declaration stops being the source*). A
previous revision of this package re-exported ``draw_board`` and the fixture tables, and every test
that sabotages a fixture global by patching ``board.CAP_FRAC`` then silently patched an attribute
nothing read: the falsifiability check stopped being falsifiable and reported success. A name copied
into a second namespace cannot be the source of truth, so the package owns no names.

``python3 -m board`` is the only entry point the launcher uses. The flags on ``runtime`` --
``--snapshot``, ``--check``, ``--replay`` -- are CI's interface and a developer's, not the
operator's: they exist because a picture that can only be inspected by running a live stack cannot
be tested, and a golden store that cannot be re-captured by hand cannot be reviewed.
"""
