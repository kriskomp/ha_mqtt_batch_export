"""Round-trip edits of mqtt_batch_export.yaml (keeps comments, `!secret`, key order)."""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq, TaggedScalar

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
    _atomic_dump(y, data, path)


def _atomic_dump(y: YAML, data, path: str) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        y.dump(data, fh)
        fh.flush()
        os.fsync(fh.fileno())
    if os.path.exists(path):
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)


def set_secret(secrets_path: str, key: str, value: str) -> None:
    y = _yaml()
    p = Path(secrets_path)
    data = (y.load(p.read_text(encoding="utf-8")) if p.exists() else None) or CommentedMap()
    data[key] = value
    _atomic_dump(y, data, secrets_path)


def set_password(config_dir: str, file: str, password: str) -> str | None:
    """Store the broker password in secrets.yaml and make the YAML point at it with `!secret`.
    Reuses the key the file already references. Returns an error code or None."""
    path = str(Path(config_dir) / file)
    y = _yaml()
    data = y.load(Path(path).read_text(encoding="utf-8"))
    broker = data.get("broker")
    if broker is None or not broker.get("username"):
        return "no_username"
    cur = broker.get("password")
    tag = getattr(getattr(cur, "tag", None), "value", getattr(cur, "tag", None))
    if isinstance(cur, TaggedScalar) and tag == "!secret":
        key = str(cur.value)
    else:
        key = f"mqtt_batch_export_{str(data.get('alias', 'source'))}_password"
        broker["password"] = TaggedScalar(value=key, style=None, tag="!secret")
    set_secret(str(Path(config_dir) / "secrets.yaml"), key, password)
    _atomic_dump(y, data, path)
    return None


def read_meta(path: str) -> tuple[str, str]:
    """(alias, entry title): device model if set, else `HA <alias>`."""
    data = _yaml().load(Path(path).read_text(encoding="utf-8")) or {}
    alias = str(data.get("alias", ""))
    model = str((data.get("device") or {}).get("model") or "") or f"HA {alias}"
    return alias, model
