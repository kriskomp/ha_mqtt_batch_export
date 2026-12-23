"""Round-trip edits of mqtt_batch_export.yaml (keeps comments, `!secret`, key order).

File layout: top-level keys describe the main source (as always); an optional
`sources:` list holds additional brokers. A source is found by its alias."""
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


def _load(path: str):
    y = _yaml()
    return y, (y.load(Path(path).read_text(encoding="utf-8")) or CommentedMap())


def flow_list(items: list[str]) -> CommentedSeq:
    seq = CommentedSeq(items)
    seq.fa.set_flow_style()
    return seq


def _nodes(data) -> list:
    out = [data] if data.get("alias") is not None else []
    return out + [s for s in (data.get("sources") or []) if isinstance(s, dict)]


def _node(data, alias: str | None):
    for n in _nodes(data):
        if alias is None or str(n.get("alias")) == alias:
            return n
    raise KeyError(alias)


def list_aliases(path: str) -> list[str]:
    _, data = _load(path)
    return [str(n["alias"]) for n in _nodes(data) if n.get("alias") is not None]


def read_groups(path: str, alias: str) -> dict[str, dict]:
    _, data = _load(path)
    node = _node(data, alias)
    return {
        str(name): {"interval": int(g["interval"]), "entities": [str(e) for e in g["entities"]]}
        for name, g in (node.get("groups") or {}).items()
    }


def read_device(path: str, alias: str) -> dict:
    _, data = _load(path)
    return {k: str(v) for k, v in (_node(data, alias).get("device") or {}).items()}


def read_meta(path: str, alias: str | None = None) -> tuple[str, str]:
    """(alias, entry title): device model if set, else `HA <alias>`. alias None = main source."""
    _, data = _load(path)
    node = _node(data, alias)
    a = str(node.get("alias", ""))
    return a, str((node.get("device") or {}).get("model") or "") or f"HA {a}"


def _atomic_dump(y: YAML, data, path: str) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        y.dump(data, fh)
        fh.flush()
        os.fsync(fh.fileno())
    if os.path.exists(path):
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)


def edit(path: str, alias: str, change: Callable[[CommentedMap], None]) -> None:
    """Load, apply `change` to the source node, validate groups, write atomically."""
    y, data = _load(path)
    node = _node(data, alias)
    if node.get("groups") is None:
        node["groups"] = CommentedMap()
    change(node)
    for g in node["groups"].values():
        GROUP_SCHEMA(g)
    _atomic_dump(y, data, path)


def secret_key(alias: str) -> str:
    return f"mqtt_batch_export_{alias}_password"


def set_secret(secrets_path: str, key: str, value: str) -> None:
    y = _yaml()
    p = Path(secrets_path)
    data = (y.load(p.read_text(encoding="utf-8")) if p.exists() else None) or CommentedMap()
    data[key] = value
    _atomic_dump(y, data, secrets_path)


def set_password(config_dir: str, file: str, alias: str, password: str) -> str | None:
    """Store the broker password in secrets.yaml and make the YAML point at it with `!secret`.
    An existing `!secret` reference keeps its key. Returns an error code or None."""
    path = str(Path(config_dir) / file)
    y, data = _load(path)
    broker = _node(data, alias).get("broker")
    if broker is None or not broker.get("username"):
        return "no_username"
    cur = broker.get("password")
    tag = getattr(getattr(cur, "tag", None), "value", getattr(cur, "tag", None))
    if isinstance(cur, TaggedScalar) and tag == "!secret":
        key = str(cur.value)
    else:
        key = secret_key(alias)
        broker["password"] = TaggedScalar(value=key, style=None, tag="!secret")
    set_secret(str(Path(config_dir) / "secrets.yaml"), key, password)
    _atomic_dump(y, data, path)
    return None


def add_source(
    path: str, alias: str, host: str, port: int, username: str | None, tls: bool
) -> None:
    """Create the file with the new source as main source, or append it to `sources:`."""
    broker = CommentedMap(host=host, port=int(port))
    if username:
        broker["username"] = username
        broker["password"] = TaggedScalar(value=secret_key(alias), style=None, tag="!secret")
    broker["tls"] = bool(tls)
    node = CommentedMap(alias=alias, broker=broker, groups=CommentedMap())
    if not Path(path).exists():
        y, data = _yaml(), node
    else:
        y, data = _load(path)
        if not _nodes(data):  # empty/unused file: new source becomes the main one
            data.update(node)
        else:
            if data.get("sources") is None:
                data["sources"] = CommentedSeq()
            data["sources"].append(node)
    _atomic_dump(y, data, path)


def remove_source(path: str, alias: str) -> bool:
    """Drop an additional source; the main (top-level) source is never removed. True if removed."""
    y, data = _load(path)
    seq = data.get("sources")
    if not seq:
        return False
    for i, s in enumerate(seq):
        if isinstance(s, dict) and str(s.get("alias")) == alias:
            del seq[i]
            if not seq:
                del data["sources"]
            _atomic_dump(y, data, path)
            return True
    return False
