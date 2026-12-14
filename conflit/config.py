# ---
# jupyter:
#   jupytext:
#     formats: ipynb,py:percent
#     text_representation:
#       extension: .py
#       format_name: percent
#       format_version: '1.3'
#       jupytext_version: 1.19.2
#   kernelspec:
#     display_name: Python 3
#     language: python
#     name: python3
# ---

# %% [markdown]
# # Unified YAML pipeline
#
# Single-file implementation for:
# - YAML constructors (`!merge` / `!append`)
# - compose expansion into `(namespace, yaml_obj)` records
# - recursive merge semantics
# - optional Pydantic validation
# - top-level `load(...)`, of one file or of a list of sources composed in order
# - `MemoryFile`: a YAML file held in memory, with a name its errors use

# %%
from __future__ import annotations

import copy
import glob
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar

import structlog
import yaml
from juplit import test
from pydantic import BaseModel, ValidationError
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, SequenceNode

T = TypeVar("T", bound=BaseModel)
log = structlog.stdlib.get_logger(__name__)
# stdlib logger used only to guard structlog calls; avoids structlog overhead
# when DEBUG is off, since structlog does not short-circuit before formatting.
stdlib_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TaggedOverride:
    """YAML `!override` marker — explicitly replace a value instead of merging."""

    value: Any


@dataclass(frozen=True, slots=True)
class TaggedAppend:
    """YAML `!append` marker."""

    sequence: list[Any]


TAG_OVERRIDE = "!override"
TAG_APPEND = "!append"


class ConflitLoader(yaml.SafeLoader):
    """SafeLoader with conflict-resolution tags."""


def _construct_override(loader: ConflitLoader, node: yaml.Node) -> TaggedOverride:
    if isinstance(node, MappingNode):
        return TaggedOverride(value=dict(loader.construct_mapping(node, deep=True)))
    if isinstance(node, SequenceNode):
        return TaggedOverride(value=list(loader.construct_sequence(node, deep=True)))
    return TaggedOverride(value=loader.construct_scalar(node))


def _construct_append(loader: ConflitLoader, node: SequenceNode) -> TaggedAppend:
    if not isinstance(node, SequenceNode):
        raise ConstructorError(None, None, "!append expects a sequence", node.start_mark)
    return TaggedAppend(sequence=list(loader.construct_sequence(node, deep=True)))


yaml.add_constructor(TAG_OVERRIDE, _construct_override, Loader=ConflitLoader)
yaml.add_constructor(TAG_APPEND, _construct_append, Loader=ConflitLoader)


def load_yaml_text(text: str) -> Any:
    """Load YAML text with conflit tags enabled."""
    return yaml.load(text, Loader=ConflitLoader)


def load_yaml_path(path: Path) -> Any:
    """Load YAML file with conflit tags enabled."""
    with open(path, encoding="utf-8") as fh:
        return yaml.load(fh, Loader=ConflitLoader)


class YamlRootError(ValueError):
    """YAML root must be a mapping."""


def _require_mapping(raw: Any, name: str | Path) -> dict[str, Any]:
    if raw is None:
        raise YamlRootError(f"{name}: YAML root is empty (expected mapping)")
    if not isinstance(raw, dict):
        raise YamlRootError(f"{name}: YAML root must be a mapping, got {type(raw).__name__}")
    return raw


def read_yaml_strict(path: Path) -> dict[str, Any]:
    """Load YAML and require a mapping at the document root."""
    return _require_mapping(load_yaml_path(path), path)


@dataclass(frozen=True, slots=True)
class MemoryFile:
    """A YAML file held in memory: `MemoryFile("task_override.yaml", "namespaces: ...")`.

    It loads as a file on disk would. `name` is what an error names it by. Its `_compose` entries and any relative
    path in them resolve against `base_dir` (default: the working directory when it is loaded), as a file's resolve
    against the directory it sits in.
    """

    name: str
    text: str
    base_dir: str | os.PathLike | None = None

    @property
    def directory(self) -> Path:
        """The directory its relative `_compose` entries resolve against."""
        return Path(self.base_dir if self.base_dir is not None else Path.cwd()).resolve()

    def read(self) -> dict[str, Any]:
        """Its YAML, with conflit tags, as a mapping; a syntax error or a root that is not a mapping names it."""
        loader = ConflitLoader(self.text)
        loader.name = self.name                # a syntax error's mark names the memory file, not "<unicode string>"
        try:
            raw = loader.get_single_data()
        finally:
            loader.dispose()
        return _require_mapping(raw, self.name)


if test():
    tagged = load_yaml_text(
        """
replaced: !override
  x: 1
items: !append
  - a
replaced_list: !override
  - x
  - y
"""
    )
    assert isinstance(tagged["replaced"], TaggedOverride)
    assert isinstance(tagged["items"], TaggedAppend)
    assert isinstance(tagged["replaced_list"], TaggedOverride)
    assert tagged["replaced_list"].value == ["x", "y"]


if test():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_s:
        path = Path(tmp_s) / "simple.yaml"
        path.write_text("value: 1\n", encoding="utf-8")
        assert read_yaml_strict(path) == {"value": 1}

if test():
    assert MemoryFile("m.yaml", "items: !append [a]\n").read() == {"items": TaggedAppend(["a"])}
    for text, message in [("a: [1\n", 'in "m.yaml", line 2'), ("- a\n", "m.yaml: YAML root must be a mapping"),
                          ("", "m.yaml: YAML root is empty")]:
        try:
            MemoryFile("m.yaml", text).read()
            raise AssertionError(text)
        except yaml.YAMLError as e:
            assert message in str(e), str(e)
        except YamlRootError as e:
            assert message in str(e), str(e)


NamespaceDoc = tuple[str, dict[str, Any]]


def _parse_compose_entry(entry: Any, compose_key: str) -> tuple[str, str]:
    """Return ``(file_path_str, namespace)`` from a ``_compose`` list entry.

    Accepts either a plain path string (namespace ``"."``) or a single-key
    mapping whose key is the target namespace and whose value is the file path::

        _compose:
          - base.yaml                 # merged at root
          - hardware: hardware.yaml   # merged under "hardware"
          - infra.storage: db.yaml    # merged under "infra.storage"
          - parts/**                  # every YAML file under parts/, in sorted order
    """
    if isinstance(entry, str):
        return entry, "."
    if isinstance(entry, dict):
        if len(entry) != 1:
            raise TypeError(
                f"{compose_key} dict entry must have exactly one key (the namespace), "
                f"got {list(entry)!r}"
            )
        (namespace, path), = entry.items()
        if not isinstance(path, str):
            raise TypeError(
                f"{compose_key} dict entry value must be a file path string, "
                f"got {type(path).__name__!r}"
            )
        return path, str(namespace)
    raise TypeError(
        f"{compose_key} entries must be a file path string or a {{namespace: path}} mapping, "
        f"got {type(entry).__name__!r}"
    )


Source = str | os.PathLike | MemoryFile
"""A YAML file on disk, by its path, or a `MemoryFile`."""

SourcedDoc = tuple[str, dict[str, Any], str]
"""`(namespace, yaml_obj, origin)`: origin names the file that wrote the payload (a path, or a memory file's name)."""


GLOB_CHARS = frozenset("*?[")
YAML_SUFFIXES = (".yaml", ".yml")


def _compose_targets(include: str, directory: Path, *, name: str, compose_key: str,
                     skip: Path | str) -> list[Path]:
    """The files one `_compose` entry names: its one file, or, for a glob (`parts/*.yaml`, `parts/**`), every YAML
    file it matches, in sorted order. `**` matches any depth of directories. A glob skips the composing file itself.
    A path that is not a file, or a glob that matches no YAML file, is a FileNotFoundError naming the entry."""
    if not GLOB_CHARS & set(include):
        target = Path(include)
        target = target.resolve() if target.is_absolute() else (directory / include).resolve()
        if not target.is_file():
            raise FileNotFoundError(f"{name}: {compose_key} names {include}, which is not a file ({target})")
        return [target]
    pattern = include if Path(include).is_absolute() else str(directory / include)
    found = sorted({Path(p).resolve() for p in glob.glob(pattern, recursive=True)
                    if Path(p).is_file() and Path(p).suffix in YAML_SUFFIXES} - {skip})
    if not found:
        raise FileNotFoundError(f"{name}: {compose_key} names {include}, which matches no YAML file ({pattern})")
    return found


def _expand(source: Path | MemoryFile, *, compose_key: str, stack: tuple[Path | str, ...]) -> list[SourcedDoc]:
    """`load_namespaces`, with each record's origin."""
    if isinstance(source, MemoryFile):
        key: Path | str = f"<memory {source.name}>"
        directory, name = source.directory, source.name
    else:
        key = source.resolve()
        directory, name = key.parent, str(key)
    if key in stack:
        cycle = [*(str(p) for p in stack), str(key)]
        raise ValueError(f"YAML compose cycle detected involving {cycle!r}")

    raw = source.read() if isinstance(source, MemoryFile) else read_yaml_strict(key)
    docs: list[SourcedDoc] = []
    raw_compose = raw.get(compose_key)
    if raw_compose is not None:
        if not isinstance(raw_compose, list):
            raise TypeError(f"{name}: {compose_key} must be a list")
        for entry in raw_compose:
            try:
                include_str, namespace = _parse_compose_entry(entry, compose_key)
            except TypeError as exc:
                raise TypeError(f"{name}: {exc}") from None
            for include_abs in _compose_targets(include_str, directory, name=name, compose_key=compose_key,
                                                skip=key):
                child_docs = _expand(include_abs, compose_key=compose_key, stack=(*stack, key))
                if namespace == ".":
                    docs.extend(child_docs)
                else:
                    # Wrap every child namespace under the declared namespace prefix.
                    for child_ns, payload, origin in child_docs:
                        combined = namespace if child_ns == "." else f"{namespace}.{child_ns}"
                        docs.append((combined, payload, origin))

    docs.append((".", {k: v for k, v in raw.items() if k != compose_key}, name))
    return docs


def load_namespaces(
    path: Path | MemoryFile,
    *,
    compose_key: str = "_compose",
    stack: tuple[Path | str, ...] = (),
) -> list[NamespaceDoc]:
    """
    Load one YAML and expand `_compose` into ordered `(namespace, yaml_obj)` records.

    Each entry in `_compose` is either a plain path string (merged at root) or a
    single-key mapping whose key is the target namespace and value is the path::

        _compose:
          - base.yaml                   # merged at root
          - hardware: hardware.yaml     # merged under "hardware"
          - infra.storage: db.yaml      # merged under "infra.storage"
          - parts/**                    # every YAML file under parts/, in sorted order

    Resolution is depth-first and cycle-checked. Namespace `"."` means root merge.

    Args:
        path: YAML file to load, or a `MemoryFile` (its `_compose` entries resolve against its `base_dir`).
        compose_key: Key containing compose entries (defaults to `_compose`).
        stack: Internal recursion chain used for cycle detection.

    Returns:
        Ordered list of namespace/object pairs to merge.
    """
    source = path if isinstance(path, MemoryFile) else Path(path)
    return [(ns, payload) for ns, payload, _ in _expand(source, compose_key=compose_key, stack=stack)]


def expand_sources(sources: Source | Sequence[Source], *, compose_key: str = "_compose") -> list[SourcedDoc]:
    """The `(namespace, yaml_obj, origin)` records of `sources` in order: one source, or a list composed as if a
    file listed them in its `_compose`, the later over the earlier."""
    if isinstance(sources, (str, os.PathLike, MemoryFile)):
        sources = [sources]
    if not sources:
        raise ValueError("no config sources: give a path, a MemoryFile, or a list of them")
    docs: list[SourcedDoc] = []
    for source in sources:
        if not isinstance(source, (str, os.PathLike, MemoryFile)):
            raise TypeError(f"a config source is a path or a MemoryFile, got {type(source).__name__}")
        docs.extend(_expand(source if isinstance(source, MemoryFile) else Path(source),
                            compose_key=compose_key, stack=()))
    return docs


if test():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_s:
        t = Path(tmp_s)
        (t / "base.yaml").write_text("a: 1\n", encoding="utf-8")
        (t / "main.yaml").write_text("_compose:\n  - base.yaml\nb: 2\n", encoding="utf-8")
        assert load_namespaces(t / "main.yaml") == [(".", {"a": 1}), (".", {"b": 2})]


if test():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_s:
        t = Path(tmp_s)
        (t / "hw.yaml").write_text("gpu: a100\ncount: 8\n", encoding="utf-8")
        (t / "main.yaml").write_text(
            "_compose:\n  - hardware: hw.yaml\na: 1\n",
            encoding="utf-8",
        )
        result = load_namespaces(t / "main.yaml")
        assert result == [("hardware", {"gpu": "a100", "count": 8}), (".", {"a": 1})]


# %% [markdown]
# A `_compose` entry may be a glob. `parts/**` composes every YAML file under `parts/`, at any depth, and
# `parts/*.yaml` the YAML files directly in it. The files compose in sorted order, so a later file lays over an
# earlier one. A glob that matches no YAML file is refused, as a missing file is.

# %%
if test():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_s:
        t = Path(tmp_s)
        (t / "parts" / "deep").mkdir(parents=True)
        (t / "parts" / "b.yaml").write_text("b: 2\n", encoding="utf-8")
        (t / "parts" / "a.yaml").write_text("a: 1\nb: 1\n", encoding="utf-8")
        (t / "parts" / "deep" / "c.yml").write_text("c: 3\n", encoding="utf-8")
        (t / "parts" / "notes.txt").write_text("not YAML\n", encoding="utf-8")
        (t / "main.yaml").write_text("_compose: [parts/**, {flat: parts/*.yaml}]\nd: 4\n", encoding="utf-8")
        result = load_namespaces(t / "main.yaml")
        assert result == [(".", {"a": 1, "b": 1}), (".", {"b": 2}), (".", {"c": 3}),
                          ("flat", {"a": 1, "b": 1}), ("flat", {"b": 2}), (".", {"d": 4})], result
        (t / "empty.yaml").write_text("_compose: [nothing/**]\n", encoding="utf-8")
        try:
            load_namespaces(t / "empty.yaml")
            raise AssertionError("a glob that matches no YAML file is refused")
        except FileNotFoundError as e:
            assert str(e).startswith(f"{(t / 'empty.yaml').resolve()}: _compose names nothing/**, which matches no "
                                     "YAML file"), str(e)
        (t / "parts" / "all.yaml").write_text("_compose: ['*.yaml']\nz: 0\n", encoding="utf-8")
        assert load_namespaces(t / "parts" / "all.yaml") == [(".", {"a": 1, "b": 1}), (".", {"b": 2}),
                                                             (".", {"z": 0})]          # a glob skips its own file


class MergeStrategy(StrEnum):
    OVERRIDE = "override"
    MERGE = "merge"
    APPEND = "append"


def peel_merge_strategy(value: Any) -> tuple[MergeStrategy, Any]:
    if isinstance(value, TaggedOverride):
        return MergeStrategy.OVERRIDE, value.value
    if isinstance(value, TaggedAppend):
        return MergeStrategy.APPEND, value.sequence
    if isinstance(value, dict) and "_conflit" in value:
        raw = value["_conflit"]
        if not isinstance(raw, str):
            raise TypeError(f"_conflit must be a string strategy, got {type(raw).__name__}")
        try:
            strategy = MergeStrategy(raw.strip().lower())
        except ValueError as exc:
            raise ValueError(f"unknown _conflit strategy {raw!r}") from exc
        return strategy, {k: v for k, v in value.items() if k != "_conflit"}
    return MergeStrategy.MERGE, value


if test():
    assert peel_merge_strategy(TaggedOverride({"x": 1}))[0] is MergeStrategy.OVERRIDE
    assert peel_merge_strategy(TaggedOverride(42)) == (MergeStrategy.OVERRIDE, 42)
    assert peel_merge_strategy(TaggedAppend(["a"]))[0] is MergeStrategy.APPEND
    assert peel_merge_strategy({"_conflit": "override", "x": 1}) == (
        MergeStrategy.OVERRIDE,
        {"x": 1},
    )
    # plain dict defaults to MERGE
    assert peel_merge_strategy({"x": 1})[0] is MergeStrategy.MERGE


def _coerce_append_list(peeled: Any) -> list[Any]:
    if isinstance(peeled, list):
        return copy.deepcopy(peeled)
    if isinstance(peeled, dict):
        if len(peeled) != 1:
            raise ValueError(
                "append with a bare mapping expects exactly one list-valued field; "
                f"got keys {list(peeled)!r}"
            )
        (_name, seq), = peeled.items()
        if not isinstance(seq, list):
            raise TypeError("append legacy mapping field must hold a list")
        return copy.deepcopy(seq)
    raise TypeError(f"append expects list payload, got {type(peeled).__name__}")


_MISSING = object()


def _merge_dict(base: dict[str, Any], overlay: Mapping[str, Any], *, path: str = ".") -> None:
    for key, raw_overlay in overlay.items():
        strategy, peeled = peel_merge_strategy(raw_overlay)
        existing = base.get(key, _MISSING)
        key_path = key if path == "." else f"{path}.{key}"
        if stdlib_log.isEnabledFor(logging.DEBUG):
            log.debug(
                "merge.step",
                path=key_path,
                strategy=strategy.value,
                existing_type=type(existing).__name__,
                incoming_type=type(peeled).__name__,
            )

        if strategy == MergeStrategy.OVERRIDE:
            base[key] = copy.deepcopy(peeled)
            continue

        if strategy == MergeStrategy.APPEND:
            incoming_list = _coerce_append_list(peeled)
            if existing is _MISSING or existing is None:
                base[key] = copy.deepcopy(incoming_list)
            elif isinstance(existing, list):
                base[key] = [*existing, *incoming_list]
            else:
                raise TypeError(
                    f"append at {key_path!r}: base must be list or absent, "
                    f"got {type(existing).__name__}"
                )
            continue

        if isinstance(peeled, dict):
            if existing is _MISSING or existing is None:
                nested: dict[str, Any] = {}
                base[key] = nested
                _merge_dict(nested, peeled, path=key_path)
            elif isinstance(existing, dict):
                _merge_dict(existing, peeled, path=key_path)
            else:
                base[key] = copy.deepcopy(peeled)
        else:
            base[key] = copy.deepcopy(peeled)


def _nest_namespace(namespace: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    if namespace == ".":
        return dict(payload)
    out: dict[str, Any] = {}
    cursor = out
    parts = namespace.split(".")
    for part in parts[:-1]:
        nxt: dict[str, Any] = {}
        cursor[part] = nxt
        cursor = nxt
    cursor[parts[-1]] = dict(payload)
    return out


def merge_yamls(namespaces: list[NamespaceDoc]) -> dict[str, Any]:
    """
    Merge namespace/object pairs into one config dictionary.

    Each `(namespace, obj)` tuple is merged in order. Namespace `"."` targets root,
    and dotted namespaces (for example `service.api`) are nested before merging.
    """
    merged: dict[str, Any] = {}
    for namespace, payload in namespaces:
        _merge_namespace(merged, namespace, payload)
    return merged


def _merge_namespace(merged: dict[str, Any], namespace: str, payload: Mapping[str, Any]) -> None:
    if not isinstance(namespace, str):
        raise TypeError("namespace must be a string")
    clean_ns = namespace.strip() or "."
    if clean_ns != "." and any(seg == "" for seg in clean_ns.split(".")):
        raise ValueError(f"namespace contains empty segment: {namespace!r}")
    _merge_dict(merged, _nest_namespace(clean_ns, payload))


if test():
    assert merge_yamls([(".", {"x": 1}), ("svc.api", {"timeout": 5})]) == {
        "x": 1,
        "svc": {"api": {"timeout": 5}},
    }
    assert merge_yamls([(".", {"tags": ["a"]}), (".", {"tags": TaggedAppend(["b"])})]) == {
        "tags": ["a", "b"]
    }

if test():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_s:
        t = Path(tmp_s)
        (t / "hw.yaml").write_text("gpu: a100\ncount: 8\n", encoding="utf-8")
        (t / "main.yaml").write_text(
            "_compose:\n  - hardware: hw.yaml\na: 1\n",
            encoding="utf-8",
        )
        result = load_namespaces(t / "main.yaml")
        assert merge_yamls(result) == {"hardware": {"gpu": "a100", "count": 8}, "a": 1}


def merge_sourced(docs: list[SourcedDoc]) -> dict[str, Any]:
    """`merge_yamls` of sourced records; a record that cannot merge (an `!append` onto a mapping, an unknown
    `_conflit` strategy) is refused by its origin's name."""
    merged: dict[str, Any] = {}
    for namespace, payload, origin in docs:
        try:
            _merge_namespace(merged, namespace, payload)
        except (TypeError, ValueError) as exc:
            raise type(exc)(f"{origin}: {exc}") from None
    return merged


def _peel(value: Any) -> Any:
    return peel_merge_strategy(value)[1] if isinstance(value, (TaggedOverride, TaggedAppend, dict)) else value


def source_of(docs: list[SourcedDoc], loc: Sequence[str | int]) -> str | None:
    """The origin of the last record that sets the longest prefix of the key path `loc` (a validation error's
    `loc`), or None when no record sets its first key."""
    best, best_depth = None, 0
    for namespace, payload, origin in docs:
        node: Any = _nest_namespace(namespace.strip() or ".", payload)
        depth = 0
        for key in loc:
            node = _peel(node)
            if isinstance(node, dict) and key in node:
                node = node[key]
            elif isinstance(node, list) and isinstance(key, int) and -len(node) <= key < len(node):
                node = node[key]
            else:
                break
            depth += 1
        if depth and depth >= best_depth:
            best, best_depth = origin, depth
    return best


def strip_conflit_markers(obj: Any) -> Any:
    if isinstance(obj, TaggedOverride):
        return strip_conflit_markers(obj.value)
    if isinstance(obj, TaggedAppend):
        return [strip_conflit_markers(x) for x in obj.sequence]
    if isinstance(obj, dict):
        return {k: strip_conflit_markers(v) for k, v in obj.items() if str(k) != "_conflit"}
    if isinstance(obj, list):
        return [strip_conflit_markers(x) for x in obj]
    return obj


if test():
    assert strip_conflit_markers({"a": TaggedOverride({"b": 1})}) == {"a": {"b": 1}}
    assert strip_conflit_markers({"a": TaggedOverride([1, 2])}) == {"a": [1, 2]}
    assert strip_conflit_markers({"x": {"_conflit": "override", "y": 2}}) == {"x": {"y": 2}}


def yaml_validate(obj: Mapping[str, Any], config_cls: type[T]) -> T:
    """Validate a merged YAML dict against a Pydantic model class.

    Args:
        obj: Merged config dict, already stripped of conflit markers.
        config_cls: Pydantic model class to validate against.

    Returns:
        Validated instance of ``config_cls``.
    """
    return config_cls.model_validate(dict(obj))


def load(
    config_file: Source | Sequence[Source],
    *,
    compose_key: str = "_compose",
    overrides: Mapping[str, Any] | None = None,
    schema: type[T] | None = None,
    **kwargs: Any,
) -> dict[str, Any] | T:
    """Load, compose, merge, and optionally validate a YAML config file, or a list of sources.

    The three-phase pipeline is:

    1. **Expand** — recursively resolve ``_compose`` entries depth-first into
       ordered ``(namespace, payload)`` pairs.
    2. **Merge** — fold pairs into one dict using override / ``!merge`` /
       ``!append`` semantics.
    3. **Validate** (optional) — pass the merged dict through a Pydantic model.

    Args:
        config_file: Path to the top-level YAML file (may contain ``_compose``), a
            ``MemoryFile``, or a list of them. A list composes in order, as if one
            file listed them in its ``_compose``: each later source lays over the
            earlier ones.
        compose_key: Key used to declare composed files (default ``_compose``).
        overrides: Optional mapping applied as a final override layer on top of
            the composed result.
        schema: Pydantic model class.  When supplied, the merged dict is
            validated and the model instance is returned instead of a plain dict.
            A validation error carries a note per error naming the source that
            set the key (``e.__notes__``).
        **kwargs: Accepts ``as_`` and ``as`` as legacy aliases for ``schema``.

    Returns:
        Merged ``dict[str, Any]`` when ``schema`` is ``None``, or a validated
        instance of ``schema`` otherwise.
    """
    for legacy in ("as_", "as"):
        if legacy in kwargs:
            if schema is not None:
                raise TypeError(f"Provide only one of `schema` or `{legacy}`")
            schema = kwargs.pop(legacy)
    if kwargs:
        unknown = ", ".join(sorted(kwargs))
        raise TypeError(f"Unexpected keyword argument(s): {unknown}")

    docs = expand_sources(config_file, compose_key=compose_key)
    if overrides:
        docs.append((".", dict(overrides), "overrides"))
    clean = strip_conflit_markers(merge_sourced(docs))
    if schema is None:
        return clean
    try:
        return yaml_validate(clean, schema)
    except ValidationError as exc:
        for error in exc.errors():
            origin = source_of(docs, error["loc"])
            if origin is not None:
                exc.add_note(f"{'.'.join(map(str, error['loc']))}: set in {origin}")
        raise


# %%
if test():
    # End-to-end: mirrors the examples/ Orion training config story.
    # base.yaml sets defaults; gpu_layer.yaml patches them (dicts merge by
    # default — no !merge needed) and appends feature flags; experiment.yaml
    # composes both, scopes hardware.yaml under a namespace, and adds metadata.
    import tempfile

    from pydantic import BaseModel as PBM

    class _ModelCfg(PBM):
        num_layers: int
        hidden_dim: int

    class _TrainingCfg(PBM):
        batch_size: int
        max_epochs: int

    with tempfile.TemporaryDirectory() as tmp_s:
        t = Path(tmp_s)
        (t / "base.yaml").write_text(
            """
model:
  num_layers: 6
  hidden_dim: 512
training:
  batch_size: 32
  max_epochs: 20
features:
  - mixed_precision
""",
            encoding="utf-8",
        )
        # Dicts merge by default — no tag needed. gpu_layer.yaml only lists
        # keys it changes; hidden_dim from base.yaml is preserved automatically.
        # !append is still explicit because list accumulation is intentional.
        # !override would be needed only if we wanted to replace a whole dict.
        (t / "gpu_layer.yaml").write_text(
            """
model:
  num_layers: 12
  hidden_dim: 1024
training:
  batch_size: 256
features: !append
  - distributed_training
""",
            encoding="utf-8",
        )
        # hardware.yaml is a flat file composed under a namespace so its keys
        # land at hardware.* without colliding with model/training.
        (t / "hardware.yaml").write_text(
            """
accelerator: a100
count: 8
""",
            encoding="utf-8",
        )
        (t / "experiment.yaml").write_text(
            """
_compose:
  - base.yaml
  - gpu_layer.yaml
  - hardware: hardware.yaml
run_name: orion-v1-large
features: !append
  - wandb_logging
""",
            encoding="utf-8",
        )
        docs = load_namespaces(t / "experiment.yaml")
        assert docs[0][0] == "."   # base layer at root
        assert docs[2][0] == "hardware"  # hardware.yaml scoped under its namespace
        assert load(t / "experiment.yaml") == {
            "model": {"num_layers": 12, "hidden_dim": 1024},
            "training": {"batch_size": 256, "max_epochs": 20},
            "hardware": {"accelerator": "a100", "count": 8},
            "features": ["mixed_precision", "distributed_training", "wandb_logging"],
            "run_name": "orion-v1-large",
        }

        class _HardwareCfg(PBM):
            accelerator: str
            count: int

        class _ExperimentCfgFull(PBM):
            model: _ModelCfg
            training: _TrainingCfg
            hardware: _HardwareCfg
            features: list[str]
            run_name: str

        loaded = load(t / "experiment.yaml", schema=_ExperimentCfgFull)
        assert loaded == _ExperimentCfgFull(
            model=_ModelCfg(num_layers=12, hidden_dim=1024),
            training=_TrainingCfg(batch_size=256, max_epochs=20),
            hardware=_HardwareCfg(accelerator="a100", count=8),
            features=["mixed_precision", "distributed_training", "wandb_logging"],
            run_name="orion-v1-large",
        )
        loaded_via_legacy = load(t / "experiment.yaml", **{"as_": _ExperimentCfgFull})
        assert loaded_via_legacy == loaded


# %% [markdown]
# ## A list of sources, and files held in memory
#
# `load` takes a list of sources, paths and `MemoryFile`s, and composes them in order, as if one file listed them in
# its `_compose`. A small `MemoryFile` laid over a file on disk changes one namespace and leaves the rest as the file
# set it; `!override` and `!append` work in it as in any file.

# %%
if test():
    import tempfile

    from IPython.display import display

    with tempfile.TemporaryDirectory() as tmp_s:
        base = Path(tmp_s) / "base.yaml"
        base.write_text(
            """
namespaces:
  task: {syscalls: [llm, fs], depth: 2}
  task.reader: {syscalls: [llm, fs]}
features: [a]
""",
            encoding="utf-8",
        )
        narrow = MemoryFile(
            "task_override.yaml",
            """
namespaces:
  task.reader:
    syscalls: !override [llm]
  task: {depth: 3}
features: !append [b]
""",
        )
        merged = load([base, narrow])
        assert merged == {
            "namespaces": {"task": {"syscalls": ["llm", "fs"], "depth": 3}, "task.reader": {"syscalls": ["llm"]}},
            "features": ["a", "b"],
        }
        assert load([str(base), narrow]) == merged                         # a path may be a str
        assert load([base]) == load(base)                                  # a list of one is the file
        display(merged)

# %% [markdown]
# A `MemoryFile` may `_compose` files on disk. Its relative entries resolve against its `base_dir`, as a file's resolve
# against its own directory; without one, against the working directory.

# %%
if test():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_s:
        t = Path(tmp_s)
        (t / "base.yaml").write_text("model: {layers: 6, dim: 512}\n", encoding="utf-8")
        (t / "hw.yaml").write_text("gpu: a100\n", encoding="utf-8")
        top = MemoryFile("experiment.yaml", "_compose: [base.yaml, {hardware: hw.yaml}]\nmodel: {layers: 12}\n",
                         base_dir=t)
        assert load(top) == {"model": {"layers": 12, "dim": 512}, "hardware": {"gpu": "a100"}}
        assert load_namespaces(top) == [(".", {"model": {"layers": 6, "dim": 512}}), ("hardware", {"gpu": "a100"}),
                                        (".", {"model": {"layers": 12}})]
        cwd = Path.cwd()
        os.chdir(t)
        try:
            assert load(MemoryFile("e.yaml", "_compose: [base.yaml]\n")) == {"model": {"layers": 6, "dim": 512}}
        finally:
            os.chdir(cwd)
        display(load(top))

# %% [markdown]
# An error names the memory file by its name: a YAML syntax error, a bad `_compose` entry or a missing file it composes,
# a value that cannot merge, and, under a schema, the key the schema refuses (a note on the validation error).

# %%
if test():
    import tempfile

    from pydantic import BaseModel as PBM
    from pydantic import ConfigDict

    class _Ns(PBM):
        model_config = ConfigDict(extra="forbid")
        syscalls: list[str]

    class _Cfg(PBM):
        model_config = ConfigDict(extra="forbid")
        namespaces: dict[str, _Ns]

    with tempfile.TemporaryDirectory() as tmp_s:
        base = Path(tmp_s) / "base.yaml"
        base.write_text("namespaces:\n  task: {syscalls: [llm]}\n", encoding="utf-8")
        refusals = {
            "syntax": (MemoryFile("o.yaml", "namespaces: [\n"), yaml.YAMLError, 'in "o.yaml", line 2'),
            "compose entry": (MemoryFile("o.yaml", "_compose: [{a: 1, b: 2}]\n"), TypeError, "o.yaml: _compose dict"),
            "missing file": (MemoryFile("o.yaml", "_compose: [nowhere.yaml]\n", base_dir=tmp_s), FileNotFoundError,
                             "o.yaml: _compose names nowhere.yaml, which is not a file"),
            "cannot merge": (MemoryFile("o.yaml", "namespaces: !append [x]\n"), TypeError,
                             "o.yaml: append at 'namespaces': base must be list or absent"),
        }
        for what, (memory, error, message) in refusals.items():
            try:
                load([base, memory])
                raise AssertionError(f"{what} is refused")
            except error as e:
                assert message in str(e), (what, str(e))

        bad_key = MemoryFile("task_override.yaml", "namespaces:\n  task: {syscals: [fs]}\n")
        try:
            load([base, bad_key], schema=_Cfg)
            raise AssertionError("an unknown key is refused")
        except ValidationError as e:
            assert "namespaces.task.syscals: set in task_override.yaml" in e.__notes__, e.__notes__
            display(e.__notes__)
        docs = expand_sources([base, bad_key])
        assert source_of(docs, ("namespaces", "task", "syscalls")) == str(base.resolve())
        assert source_of(docs, ("namespaces", "task")) == "task_override.yaml"     # the last to set it
        assert source_of(docs, ("nothing",)) is None

# %% [markdown]
# ## The files a load used
#
# `files_used` lists every file a load reads, in the order it reads them: each file a `_compose` names (a glob's
# matches among them), then the file that names it, and each source of a list in turn. A file on disk is its resolved
# path; a `MemoryFile` is its name. A file that two sources compose is listed once, where it is first read. A file a
# config names in a plain value is not composed, so it is not listed.

# %%
def files_used(config_file: Source | Sequence[Source], *, compose_key: str = "_compose") -> list[str]:
    """Every file `load(config_file)` reads, once each, in the order it reads them: a path for a file on disk, the
    name for a `MemoryFile`."""
    return list(dict.fromkeys(origin for _, _, origin in expand_sources(config_file, compose_key=compose_key)))


# %%
if test():
    import tempfile

    from IPython.display import display

    with tempfile.TemporaryDirectory() as tmp_s:
        t = Path(tmp_s).resolve()
        (t / "parts").mkdir()
        (t / "parts" / "a.yaml").write_text("a: 1\n", encoding="utf-8")
        (t / "parts" / "b.yaml").write_text("b: 2\n", encoding="utf-8")
        (t / "base.yaml").write_text("_compose: [parts/**]\nc: 3\n", encoding="utf-8")
        (t / "main.yaml").write_text("_compose: [base.yaml, {hw: parts/a.yaml}]\nd: 4\n", encoding="utf-8")
        override = MemoryFile("short.yaml", "_compose: [base.yaml]\nd: 5\n", base_dir=t)
        used = files_used([t / "main.yaml", override])
        assert used == [str(t / "parts" / "a.yaml"), str(t / "parts" / "b.yaml"), str(t / "base.yaml"),
                        str(t / "main.yaml"), "short.yaml"]      # each file once, where it is first read
        assert files_used(t / "parts" / "a.yaml") == [str(t / "parts" / "a.yaml")]
        display(used)
