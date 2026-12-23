"""Round-trip edits of mqtt_batch_export.yaml (keeps comments, `!secret`, key order).

File layout: top-level keys describe the main source (as always); an optional
`sources:` list holds additional brokers. A source is found by its alias."""
from __future__ import annotations

import copy
import os
import re
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq, TaggedScalar
from ruamel.yaml.error import YAMLError

from . import load_file


def _detect_indent(text: str) -> tuple[int, int, int]:
    """(mapping, sequence, offset) used in the file, so a save does not reindent untouched parts."""
    lines = text.splitlines()
    mapping = 2
    for i, ln in enumerate(lines):
        if re.match(r"^[^\s#-][^#]*:\s*(#.*)?$", ln):  # top-level key with nested content
            nxt = next((x for x in lines[i + 1 :] if x.strip() and not x.lstrip().startswith("#")), "")
            m = re.match(r"^( +)[^\s#-]", nxt)
            if m:
                mapping = len(m.group(1))
                break
    for i, ln in enumerate(lines):
        m = re.match(r"^( *)- ", ln)
        if not m:
            continue
        dash = len(m.group(1))
        for prev in reversed(lines[:i]):
            k = re.match(r"^( *)[^\s#-][^#]*:\s*(#.*)?$", prev)
            if k:
                offset = max(dash - len(k.group(1)), 0)
                return max(mapping, 2), offset + 2, offset
        break
    return max(mapping, 2), 2, 0


def _yaml(text: str = "") -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    mapping, sequence, offset = _detect_indent(text)
    y.indent(mapping=mapping, sequence=sequence, offset=offset)
    return y


def _load(path: str):
    text = Path(path).read_text(encoding="utf-8")
    y = _yaml(text)
    return y, (y.load(text) or CommentedMap())


FLOW_MAX = 80  # longer entity lists are written one per line


def flow_list(items: list[str]) -> CommentedSeq:
    """Short lists stay on one line (`[a, b]`), long ones become a readable block list."""
    seq = CommentedSeq(items)
    if len(", ".join(items)) <= FLOW_MAX:
        seq.fa.set_flow_style()
    return seq


def set_entities(group: CommentedMap, items: list[str]) -> None:
    """Change the entity list in place, so only added/removed lines differ and comments stay."""
    seq = group.get("entities")
    if not isinstance(seq, CommentedSeq) or seq.fa.flow_style():
        # an overlong one-line list is expanded on any save, even if nothing was changed
        if list(seq or []) != items or len(", ".join(items)) > FLOW_MAX:
            group["entities"] = flow_list(items)
        return
    if list(seq) == items:
        return
    kept = [e for e in seq if e in items]
    # Blank lines/comments after the list hang on its last item: keep them after the new last one.
    tail = None
    token = (seq.ca.items.get(len(seq) - 1) or [None])[0]
    if token is not None:
        head, _, rest = token.value.partition("\n")
        if rest:
            tail = copy.copy(token)
            tail.value = "\n" + rest
            if head.strip():
                token.value = head + "\n"
            else:
                del seq.ca.items[len(seq) - 1]
    if not kept or items[: len(kept)] != kept:  # reordered: rewrite, still one per line
        group["entities"] = seq = CommentedSeq(items)
    else:
        for i in reversed(range(len(seq))):
            if seq[i] not in items:
                seq.ca.items.pop(i, None)
                del seq[i]
        seq.extend(items[len(kept) :])
    if tail is not None:
        last = seq.ca.items.get(len(seq) - 1)
        if last and last[0] is not None:
            last[0].value = last[0].value.rstrip("\n") + tail.value
        else:
            seq.ca.items[len(seq) - 1] = [tail, None]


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
        str(name): {"interval": int(g["interval"]), "entities": _entities(g)}
        for name, g in (node.get("groups") or {}).items()
    }


def _entities(group) -> list[str]:
    value = group.get("entities") or []
    return [str(e) for e in (value if isinstance(value, list) else [value])]


def group_key(node, name: str):
    """Key of a group as it is in the file (a name like `1` is a number there). KeyError if gone."""
    for key in node["groups"]:
        if str(key) == name:
            return key
    raise KeyError(name)


def read_broker(path: str, alias: str) -> dict:
    """Broker settings without the password; `password` tells whether one is set."""
    _, data = _load(path)
    b = _node(data, alias).get("broker") or {}
    return {
        "host": str(b.get("host") or ""),
        "port": int(b.get("port", 1883)),
        "username": str(b.get("username") or ""),
        "tls": bool(b.get("tls", False)),
        "password": b.get("password") is not None,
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


def _atomic_dump(y: YAML, data, path: str, check: Callable[[str], object] | None = None) -> None:
    """Write to a temp file, run `check` on it, then replace the original."""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        y.dump(data, fh)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        if check:
            check(tmp)
        if os.path.exists(path):
            os.chmod(tmp, os.stat(path).st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _save(y: YAML, data, path: str) -> None:
    """Write the configuration only if the exporter would accept it."""
    config_dir = str(Path(path).parent)
    _atomic_dump(y, data, path, lambda tmp: load_file(config_dir, tmp))


def edit(path: str, alias: str, change: Callable[[CommentedMap], None]) -> None:
    """Load, apply `change` to the source node, validate the whole file, write atomically."""
    y, data = _load(path)
    node = _node(data, alias)
    if node.get("groups") is None:
        node["groups"] = CommentedMap()
    change(node)
    _save(y, data, path)


def secret_key(alias: str) -> str:
    return f"mqtt_batch_export_{alias}_password"


def set_secret(secrets_path: str, key: str, value: str) -> None:
    p = Path(secrets_path)
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    y = _yaml(text)
    data = (y.load(text) if text else None) or CommentedMap()
    data[key] = value
    _atomic_dump(y, data, secrets_path)


@contextmanager
def _secret(config_dir: str, key: str, value: str | None):
    """Store a secret for the time of the block; put secrets.yaml back if the block fails."""
    if value is None:
        yield
        return
    path = Path(config_dir) / "secrets.yaml"
    before = path.read_bytes() if path.exists() else None
    try:
        set_secret(str(path), key, value)
    except YAMLError as err:
        raise SecretsError(err) from err
    try:
        yield
    except BaseException:
        if before is None:
            path.unlink()
        else:
            path.write_bytes(before)
        raise


class SecretsError(Exception):
    """secrets.yaml cannot be edited safely (syntax error, duplicate key)."""


def set_broker(
    path: str,
    alias: str,
    host: str,
    port: int,
    username: str | None,
    tls: bool,
    password: str | None,
) -> None:
    """Change broker settings; password None = keep. An existing `!secret` keeps its key."""
    y, data = _load(path)
    node = _node(data, alias)
    broker = node.get("broker")
    if broker is None:
        broker = node["broker"] = CommentedMap()
    for name, value, default in (("host", host, None), ("port", int(port), 1883), ("tls", tls, False)):
        if broker.get(name, default) != value:
            broker[name] = value
    key = None
    if not username:
        broker.pop("username", None)
        broker.pop("password", None)
        password = None
    else:
        if broker.get("username") != username:
            broker["username"] = username
        if password is not None:
            cur = broker.get("password")
            tag = getattr(getattr(cur, "tag", None), "value", getattr(cur, "tag", None))
            if isinstance(cur, TaggedScalar) and tag == "!secret":
                key = str(cur.value)
            else:
                key = secret_key(alias)
                broker["password"] = TaggedScalar(value=key, style=None, tag="!secret")
    with _secret(str(Path(path).parent), key, password):
        _save(y, data, path)


def add_source(
    path: str,
    alias: str,
    host: str,
    port: int,
    username: str | None,
    tls: bool,
    password: str | None,
) -> None:
    """Create the file with the new source as main source, or append it to `sources:`.
    The password goes to secrets.yaml."""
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
    with _secret(
        str(Path(path).parent), secret_key(alias), password if username else None
    ):
        _save(y, data, path)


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
