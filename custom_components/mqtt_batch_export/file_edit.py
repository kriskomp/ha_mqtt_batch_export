"""Round-trip edits of mqtt_batch_export.yaml (keeps comments, `!secret`, key order)."""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from . import GROUP_SCHEMA


def _yaml() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    return y


def flow_list(items: list[str]) -> CommentedSeq:
    seq = CommentedSeq(items)
    seq.fa.set_flow_style()
    return seq


def read_groups(path: str) -> dict[str, dict]:
    data = _yaml().load(Path(path).read_text(encoding="utf-8")) or {}
    return {
        str(name): {"interval": int(g["interval"]), "entities": [str(e) for e in g["entities"]]}
        for name, g in (data.get("groups") or {}).items()
    }


def read_device(path: str) -> dict:
    data = _yaml().load(Path(path).read_text(encoding="utf-8")) or {}
    return {k: str(v) for k, v in (data.get("device") or {}).items()}


def edit(path: str, change: Callable[[CommentedMap], None]) -> None:
    """Load, apply `change`, validate groups, write atomically (temp file in the same dir)."""
    y = _yaml()
    data = y.load(Path(path).read_text(encoding="utf-8"))
    if data.get("groups") is None:
        data["groups"] = CommentedMap()
    change(data)
    for g in data["groups"].values():
        GROUP_SCHEMA(g)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        y.dump(data, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_meta(path: str) -> tuple[str, str]:
    """(alias, entry title): device model if set, else `HA <alias>`."""
    data = _yaml().load(Path(path).read_text(encoding="utf-8")) or {}
    alias = str(data.get("alias", ""))
    model = str((data.get("device") or {}).get("model") or "") or f"HA {alias}"
    return alias, model
