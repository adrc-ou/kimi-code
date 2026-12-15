#!/usr/bin/env python3
"""Rebuild the agent's config.toml from the launcher baseline plus user-owned settings.

Kimi stores every setting in one file and saves it by renaming a temporary copy over
``$KIMI_CODE_HOME/config.toml``. That file therefore has to be writable by the agent, which
would also let the agent rewrite harness policy. The merge below keeps the file writable while
holding the line the other way round: the freshly rendered baseline wins everywhere except at
the top-level keys that ``runtime/config-policy.json`` names as user-owned, and each of those
is taken whole from the stored file. A policy edit the agent made by hand, and any table it
injected outside those keys, therefore disappear at the next launch.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import re
import secrets
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
BARE_KEY = re.compile(r"[A-Za-z0-9_-]+\Z")


class ConfigPolicyError(ValueError):
    """The pinned/user-owned policy document is missing or malformed."""


class ConfigMergeError(ValueError):
    """A config document cannot be represented faithfully; the caller must fall back."""


def load_policy(path: Path) -> frozenset[str]:
    """Return the top-level config keys the agent is allowed to own."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigPolicyError(f"unreadable config policy {path}: {exc}") from exc
    if not isinstance(document, dict):
        raise ConfigPolicyError("config policy must be a JSON object")
    if document.get("schema_version") != SCHEMA_VERSION:
        raise ConfigPolicyError(f"config policy schema_version must be {SCHEMA_VERSION}")
    user_owned = document.get("user_owned")
    if not isinstance(user_owned, list) or not all(
        isinstance(key, str) and BARE_KEY.match(key) for key in user_owned
    ):
        raise ConfigPolicyError("config policy user_owned must list bare TOML keys")
    return frozenset(user_owned)


def parse_config(text: str) -> dict[str, Any]:
    """Parse a config document, reporting TOML errors as ConfigMergeError."""
    try:
        return tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError) as exc:
        raise ConfigMergeError(f"invalid TOML: {exc}") from exc


def merge(
    baseline: Mapping[str, Any],
    user_owned: frozenset[str],
    current: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Overlay the user-owned keys found in ``current`` on a copy of ``baseline``.

    Only keys present in ``current`` are honoured. Removing a section from the stored file does
    not delete it from the baseline, because a Kimi rewrite that drops a key it does not model
    must never cost the deployment its configured value.

    Each honoured key is taken whole: the subtree under it comes from ``current`` in full, and is
    not reconciled with the baseline's version key by key. Inside a user-owned table the stored
    document is therefore the entire truth, so a key the baseline has started to ship under one is
    absent until the operator's config carries it. Per-key reconciliation would put a baseline
    value back into a table this deployment declared not its own.
    """
    merged = copy.deepcopy(dict(baseline))
    if current is None:
        return merged
    for key in user_owned:
        if key in current:
            merged[key] = copy.deepcopy(current[key])
    return merged


def _format_key(key: str) -> str:
    if not key:
        raise ConfigMergeError("empty TOML key")
    return key if BARE_KEY.match(key) else json.dumps(key, ensure_ascii=False)


def _format_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ConfigMergeError("TOML cannot represent NaN or infinity here")
        return repr(value)
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, list):
        if any(isinstance(item, Mapping) for item in value):
            # Reached only by a list that mixes tables with anything else: a pure one is written as
            # repeated [[name]] headers by _emit_array_of_tables, and no TOML spelling exists for
            # the mixed case, so refusing beats inventing one.
            raise ConfigMergeError("an array cannot mix tables with other values")
        return "[" + ", ".join(_format_value(item) for item in value) + "]"
    raise ConfigMergeError(f"unsupported TOML value type: {type(value).__name__}")


def _split(table: Mapping[str, Any]) -> tuple[list[str], list[str], list[str]]:
    scalars: list[str] = []
    children: list[str] = []
    arrays: list[str] = []
    for key, value in table.items():
        if isinstance(value, Mapping):
            children.append(key)
        elif _is_array_of_tables(value):
            arrays.append(key)
        else:
            scalars.append(key)
    return scalars, children, arrays


def _is_array_of_tables(value: object) -> bool:
    """Whether a value is TOML's array-of-tables form rather than an array of scalars.

    A non-empty list of only tables is the one shape that has to be written as repeated ``[[name]]``
    headers: TOML has no inline equivalent, and a mixed list stays with the scalar writer, which
    refuses it instead of flattening something the reader would not get back.
    """
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(item, Mapping) for item in value)
    )


def _emit_array_of_tables(path: tuple[str, ...], items: list[Any], out: list[str]) -> None:
    header = "[[" + ".".join(_format_key(part) for part in path) + "]]"
    for item in items:
        if not isinstance(item, Mapping):
            raise ConfigMergeError("an array of tables cannot mix a table with another value")
        out.append(header)
        # Keys of the element itself first: TOML attaches a later ``[hooks.env]`` to the element
        # currently open, so an element's own scalars have to precede any sub-table of it.
        scalars, children, arrays = _split(item)
        for key in scalars:
            out.append(f"{_format_key(key)} = {_format_value(item[key])}")
        for key in children:
            _emit_table((*path, key), item[key], out)
        for key in arrays:
            _emit_array_of_tables((*path, key), item[key], out)
        out.append("")


def _emit_table(path: tuple[str, ...], table: Mapping[str, Any], out: list[str]) -> None:
    scalars, children, arrays = _split(table)
    # A table that only groups children needs no header of its own.
    if path and (scalars or not (children or arrays)):
        out.append(f"[{'.'.join(_format_key(part) for part in path)}]")
    for key in scalars:
        out.append(f"{_format_key(key)} = {_format_value(table[key])}")
    if scalars or not (children or arrays):
        out.append("")
    for key in children:
        _emit_table((*path, key), table[key], out)
    for key in arrays:
        _emit_array_of_tables((*path, key), table[key], out)


def emit(document: Mapping[str, Any]) -> str:
    """Render a parsed config back to TOML that ``tomllib`` re-reads identically."""
    lines: list[str] = []
    _emit_table((), document, lines)
    return "\n".join(lines).rstrip("\n") + "\n"


def render_merged(
    baseline: Mapping[str, Any],
    user_owned: frozenset[str],
    current: Mapping[str, Any] | None,
) -> str:
    """Merge parsed documents and emit TOML, verifying the result round-trips."""
    merged = merge(baseline, user_owned, current)
    text = emit(merged)
    if parse_config(text) != merged:
        raise ConfigMergeError("emitted config does not round-trip")
    return text


def merge_text(baseline_text: str, user_owned: frozenset[str], current_text: str | None) -> str:
    """Merge two config documents supplied as text."""
    current = parse_config(current_text) if current_text is not None else None
    return render_merged(parse_config(baseline_text), user_owned, current)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--current", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    current_text = (
        args.current.read_text(encoding="utf-8")
        if args.current and args.current.is_file()
        else None
    )
    text = merge_text(
        args.baseline.read_text(encoding="utf-8"),
        load_policy(args.policy),
        current_text,
    )
    # Same discipline as ``private_file.write_private``, restated because this module is mounted
    # into the initializer's container on its own (compose.yaml maps only
    # tools/kimi_config_merge.py to /stage/) and so must keep importing nothing from tools/.
    # A unique name, 0600 at create time, and a rename as the publish: the merged document sits on
    # top of a rendered baseline that carries the model-proxy bearer token, and the container path
    # that writes this same file already uses mode 0600.
    args.output.parent.mkdir(parents=True, exist_ok=True)
    name = f".{args.output.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    temporary = args.output.parent / name
    descriptor = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as sink:
        sink.write(text)
    temporary.replace(args.output)
    print(f"merged_config_bytes={len(text.encode())}")


if __name__ == "__main__":
    main()
