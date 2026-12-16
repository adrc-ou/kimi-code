#!/usr/bin/env python3
"""Locally absorbed MCP interface drift: this host's basis, kept apart from the reviewed one.

The reviewed manifest in ``runtime/mcp-contracts.json`` says what a human looked at and when.
Servers move underneath it anyway -- a parameter added, a description reworded, a tool renamed --
and until now the check's verdict was the only place that fact surfaced, which meant a person had to
re-baseline by hand for something that cannot alter what this stack permits.

It cannot, because the manifest grants nothing. :func:`mcp_compatibility.selected_names` derives the
mounted tool set from the *server configuration*'s ``enabledTools``, and
:func:`mcp_compatibility.compare` states in its own docstring that a catalog never grants or
updates permissions. So absorbing an observation is bookkeeping, not authorisation -- provided the
allowlist is actually stated, which is why every hosted server in ``runtime/mcp.json`` names the
tools it mounts rather than inheriting whatever the server happens to publish that day.

Three things therefore stay out of reach of this file. An authentication profile that no longer
matches the configuration is this repository's own inconsistency. A tool the allowlist names and the
server no longer publishes is an unmet dependency, and no baseline edit fixes it. And a reviewed
entry can never be absorbed *downwards*: an absorption may record names that appeared, never make a
reviewed dependency disappear from view.

Each entry is anchored to the reviewed entry it was absorbed against, so re-baselining the manifest
retires the local basis at once -- a human review wins again rather than being silently outvoted by
an observation made weeks earlier.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from . import mcp_compatibility as compatibility
else:
    import mcp_compatibility as compatibility

SCHEMA_VERSION = 1
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
MAX_DRIFT_BYTES = 256 * 1024
FINGERPRINT_KEYS = ("input_schema_sha256", "output_schema_sha256", "metadata_sha256")
#: Verdicts this host may settle on its own. ``review`` is a server that answered correctly and has
#: since moved; ``unbaselined`` is a hosted server with no reviewed entry yet, for which the first
#: observation becomes this host's basis rather than a standing SETUP.
ABSORBABLE_VERDICTS = frozenset({"review", "unbaselined"})
#: Anchor prefix for a basis with no reviewed entry behind it. It carries the identity the
#: configuration declares, so editing that in ``mcp.json`` retires the enrollment.
NO_BASELINE = "unbaselined:"


def empty():
    return {"schema_version": SCHEMA_VERSION, "servers": {}}


def anchor(contract, declared=None):
    """The digest of what an absorption was made against.

    For a reviewed entry this is the same expression :func:`mcp_compatibility.compare` reports as
    ``contract_sha256``, so a record names the baseline it disagreed with in terms a reader can
    match against a report.
    """
    if contract is None:
        return NO_BASELINE + str(declared or "")
    return hashlib.sha256(compatibility.canonical(contract)).hexdigest()


def absorbable(detail, contract=None):
    """Whether a comparison result is something this host may settle for itself.

    Beyond the verdict, a record has to be one the loader would accept: where a reviewed entry
    exists, every tool it carries must still be published. An interface that *lost* a reviewed
    dependency is an unmet promise rather than staleness, and absorbing it would pass this launch on
    a record that :func:`valid` refuses to apply to the next one -- a failure that hides itself for
    exactly one launch at a time is the worst shape this can take.

    Which verdicts qualify is the constant's business: a profile mismatch and an unmet allowlist
    entry never arrive as ``review`` in the first place, so neither can be absorbed by accident.
    """
    observed = detail.get("observed")
    if not (detail.get("verdict") in ABSORBABLE_VERDICTS
            and isinstance(observed, dict)
            and isinstance(observed.get("tools"), dict)
            and isinstance(observed.get("catalog_names"), list)
            and isinstance(observed.get("auth_profile"), str)):
        return False
    return contract is None or set(contract.get("tools", ())) <= set(observed["tools"])


def moved(detail):
    """What changed, in the words a launch line and a drift record both use."""
    parts = []
    if detail.get("verdict") == "unbaselined":
        parts.append("first observation, no reviewed entry")
    for key, sign in (("added", "+"), ("removed", "-")):
        count = len(detail.get(key) or [])
        if count:
            parts.append(f"{sign}{count} catalog name" + ("s" if count != 1 else ""))
    schemas, metadata = detail.get("schema_changed") or [], detail.get("metadata_changed") or []
    if schemas:
        plural = " input schema" if len(schemas) == 1 else " input schemas"
        parts.append(" ".join(schemas) + plural)
    other = [name for name in metadata if name not in schemas]
    if other:
        parts.append(f"{len(other)} tool description" + ("s" if len(other) != 1 else ""))
    return ", ".join(parts) or "interface fingerprints"


def entry(contract, detail, declared, when):
    """The absorption record for one server: what is published, anchored to what was reviewed."""
    observed = detail["observed"]
    return {
        "absorbed_at": when,
        "anchor": anchor(contract, declared),
        "reviewed_at": (contract or {}).get("reviewed_at"),
        "changed": moved(detail),
        "auth_profile": observed["auth_profile"],
        "catalog_names": sorted(str(name) for name in observed["catalog_names"]),
        "tools": {
            name: {key: fingerprints.get(key) for key in FINGERPRINT_KEYS}
            for name, fingerprints in observed["tools"].items()
        },
    }


def valid(candidate, contract, config):
    """Whether a stored entry may serve as this host's basis for one server.

    Three refusals carry the design. The anchor has to match the entry in the manifest *now*, so a
    human re-review is never outvoted by an older observation. The authentication profile has to be
    the one the configuration declares, so identity stays a human statement. And where a reviewed
    entry exists, every tool it carries must still be in the basis: an absorption can add names but
    cannot make a reviewed dependency vanish.

    Anything doubtful is dropped rather than honoured. Dropping costs one repeat notice about a
    drift; honouring a wrong entry could cost the only notice about a real change.
    """
    if not isinstance(candidate, dict) or not isinstance(config, dict):
        return False
    declared = compatibility.auth_profile(config)
    if candidate.get("auth_profile") != declared:
        return False
    if candidate.get("anchor") != anchor(contract, declared):
        return False
    tools, names = candidate.get("tools"), candidate.get("catalog_names")
    if not isinstance(tools, dict) or not isinstance(names, list):
        return False
    if not set(tools) <= set(names):
        return False
    if contract is not None and not set(contract["tools"]) <= set(tools):
        return False
    for fingerprints in tools.values():
        if not isinstance(fingerprints, dict) or set(fingerprints) != set(FINGERPRINT_KEYS):
            return False
        for key in FINGERPRINT_KEYS:
            value = fingerprints[key]
            if key == "output_schema_sha256" and value is None:
                continue
            if not isinstance(value, str) or not DIGEST.fullmatch(value):
                return False
    return True


def load(path, contracts, servers):
    """The usable part of a drift file, keyed by server. An unreadable file means no absorption.

    Failing this way is the conservative direction: with no basis the comparison runs against the
    reviewed manifest alone, and drift that was already absorbed is noticed once more rather than
    quietly kept.
    """
    try:
        if Path(path).is_symlink():
            # The same refusal the reviewed manifest applies. This file is written from inside the
            # agent's own container, so it has to stay where the volume put it.
            return {}
        with open(path, "rb") as source:
            raw = source.read(MAX_DRIFT_BYTES + 1)
        if len(raw) > MAX_DRIFT_BYTES:
            return {}
        document = json.loads(raw)
        if (not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION
                or not isinstance(document.get("servers"), dict)):
            return {}
    except (OSError, ValueError, TypeError, RecursionError):
        return {}
    return {name: candidate for name, candidate in document["servers"].items()
            if valid(candidate, contracts.get(name), servers.get(name))}


def applied(contract, absorbed):
    """What to compare against for one server: this host's basis, once it has one.

    A first absorption makes the observed snapshot that basis, so later launches read ``matched``
    until upstream moves again. The reviewed entry itself is never mutated, and stays the thing a
    re-anchor returns to.
    """
    if absorbed is None:
        return contract
    return {
        "reviewed_at": (contract or {}).get("reviewed_at"),
        "auth_profile": absorbed["auth_profile"],
        "catalog_names": absorbed["catalog_names"],
        "tools": absorbed["tools"],
    }


def record(document, name, contract, detail, servers, when=None):
    """Add one absorption to ``document`` and return the sentence describing it."""
    config = servers.get(name)
    declared = compatibility.auth_profile(config) if isinstance(config, dict) else None
    document.setdefault("servers", {})[name] = entry(
        contract, detail, declared, when or datetime.now(UTC).isoformat(timespec="seconds"))
    return moved(detail)


def save(path, document):
    """Write atomically at 0600. This is local state on a shared volume, not configuration."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".mcp-drift.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as sink:
            json.dump(document, sink, indent=2, sort_keys=True)
            sink.write("\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
