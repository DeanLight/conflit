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
# # Showing YAML in a notebook
#
# `show_yaml` shows a YAML file, or YAML text, exactly as written: comments, order and
# spacing kept. In Jupyter it renders as a highlighted `yaml` block under an optional title;
# anywhere else its `str` is the text itself, so `print(show_yaml(...))` prints the file.
#
# `keys=` keeps only some top-level keys, each with the comment lines directly above it.
# Top-level keys, not line ranges: a docs notebook that shows "the `records` part" keeps
# showing it after the file gains or loses lines above it.
#
# `show_loaded` shows what `load` returns for a file: the composed, merged result, as YAML.

# %%
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from juplit import test

from conflit.config import YamlRootError, load


@dataclass(frozen=True, slots=True)
class ShownYaml:
    """YAML text to show: highlighted in Jupyter, the text itself everywhere else."""

    text: str
    title: str | None = None

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        if self.title is None:
            return self.text
        return f"# {self.title}\n{self.text}"

    def _repr_markdown_(self) -> str:
        longest_run = max((len(run) for run in re.findall(r"`+", self.text)), default=0)
        fence = "`" * max(3, longest_run + 1)
        block = f"{fence}yaml\n{self.text.rstrip(chr(10))}\n{fence}"
        if self.title is None:
            return block
        return f"**{_escape_markdown(self.title)}**\n\n{block}"


def _escape_markdown(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>#])", r"\\\1", text)


if test():
    shown = ShownYaml("a: 1  # one\n", title="tiny_file.yaml")
    assert str(shown) == "a: 1  # one\n"
    assert repr(shown) == "# tiny_file.yaml\na: 1  # one\n"
    assert shown._repr_markdown_() == "**tiny\\_file.yaml**\n\n```yaml\na: 1  # one\n```"
    # A fence inside the text never closes the block early.
    assert ShownYaml("doc: |\n  ```py\n  x\n  ```\n")._repr_markdown_().startswith("````yaml\n")

# %% [markdown]
# Picking top-level keys: each key's span runs from its line to the next key's, and takes the
# comment lines directly above it (a comment separated by a blank line, like a file header,
# stays with what precedes it). Spans that are not adjacent in the file are joined by a blank line.


# %%
def _top_level_spans(text: str) -> dict[str, tuple[int, int]]:
    """Map each top-level key to the ``[start, end)`` line span it covers in ``text``."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(root, yaml.MappingNode):
        raise YamlRootError("keys= needs YAML whose root is a mapping")
    lines = text.splitlines()
    starts: list[tuple[str, int]] = []
    for key_node, _value in root.value:
        start = key_node.start_mark.line
        while start > 0 and lines[start - 1].lstrip().startswith("#"):
            start -= 1
        starts.append((str(key_node.value), start))
    ends = [start for _key, start in starts[1:]] + [len(lines)]
    return {key: (start, end) for (key, start), end in zip(starts, ends)}


def _select_keys(text: str, keys: list[str]) -> str:
    spans = _top_level_spans(text)
    missing = [key for key in keys if key not in spans]
    if missing:
        raise KeyError(f"no top-level key {missing!r}; the file has {list(spans)!r}")
    lines = text.splitlines()
    merged: list[list[int]] = []
    for start, end in sorted(spans[key] for key in set(keys)):
        if merged and merged[-1][1] == start:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    blocks = ["\n".join(lines[start:end]).rstrip() for start, end in merged]
    return "\n\n".join(blocks) + "\n"


if test():
    example = """\
# File header, kept with nothing below it.

# Records come first.
records:
  runs: {key: Name}

layout:
  - heading: Runs
edits: !append
  - log_run
"""
    assert _select_keys(example, ["records"]) == "# Records come first.\nrecords:\n  runs: {key: Name}\n"
    # Adjacent keys keep the file's own spacing; order follows the file, not the argument.
    assert _select_keys(example, ["edits", "layout"]) == "layout:\n  - heading: Runs\nedits: !append\n  - log_run\n"
    assert _select_keys(example, ["records", "edits"]).count("\n\n") == 1
    try:
        _select_keys(example, ["views"])
    except KeyError as exc:
        assert "'records', 'layout', 'edits'" in str(exc)
    else:
        raise AssertionError("an unknown key must be refused")


# %%
def show_yaml(
    path: str | Path | None = None,
    *,
    text: str | None = None,
    keys: list[str] | None = None,
    title: str | None = None,
) -> ShownYaml:
    """Show a YAML file, or YAML text, exactly as written.

    Args:
        path: The YAML file to show. Give this or ``text``.
        text: YAML text to show instead of a file.
        keys: Show only these top-level keys, each with the comment lines directly
            above it, in the file's order.
        title: Caption shown above the block. Defaults to the file's name (and the
            keys shown), or none for ``text``.

    Returns:
        A ``ShownYaml``: Jupyter renders it as a highlighted ``yaml`` block, and its
        ``str`` is the text, so ``print`` gives the YAML itself.
    """
    if (path is None) == (text is None):
        raise TypeError("give exactly one of `path` or `text`")
    if path is not None:
        text = Path(path).read_text(encoding="utf-8")
    assert text is not None
    if keys is not None:
        text = _select_keys(text, list(keys))
    if title is None and path is not None:
        title = Path(path).name
        if keys is not None:
            title = f"{title}: {', '.join(_top_level_spans(text))}"
    return ShownYaml(text=text, title=title)


if test():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_s:
        source = Path(tmp_s) / "runs.pmfile.yaml"
        source.write_text(example, encoding="utf-8")

        whole = show_yaml(source)
        assert str(whole) == example  # byte for byte: comments, order, tags kept
        assert whole.title == "runs.pmfile.yaml"

        part = show_yaml(str(source), keys=["edits", "records"])
        assert part.title == "runs.pmfile.yaml: records, edits"
        assert str(part).startswith("# Records come first.\nrecords:")

        captioned = show_yaml(source, keys=["layout"], title="The document's layout")
        assert captioned.title == "The document's layout"

    assert show_yaml(text="a: 1\n").title is None
    for bad in ({}, {"path": "x.yaml", "text": "a: 1\n"}):
        try:
            show_yaml(**bad)
        except TypeError:
            pass
        else:
            raise AssertionError(f"show_yaml({bad}) must be refused")


# %%
def show_loaded(
    path: str | Path,
    *,
    keys: list[str] | None = None,
    title: str | None = None,
    **load_kwargs: Any,
) -> ShownYaml:
    """Show what ``load`` returns for a file, as YAML: composed, merged, markers stripped.

    Comments are gone, as ``load`` drops them; keys keep the order the merge gave them.

    Args:
        path: The top-level YAML file, as given to ``load``.
        keys: Show only these top-level keys of the result.
        title: Caption shown above the block. Defaults to ``"<file name> (loaded)"``.
        **load_kwargs: Passed to ``load`` (``compose_key``, ``overrides``); not ``schema``.

    Returns:
        A ``ShownYaml`` of the loaded result.
    """
    if "schema" in load_kwargs:
        raise TypeError("show_loaded shows the merged dict; leave out `schema`")
    loaded = load(Path(path), **load_kwargs)
    assert isinstance(loaded, dict)
    if keys is not None:
        missing = [key for key in keys if key not in loaded]
        if missing:
            raise KeyError(f"no top-level key {missing!r}; the result has {list(loaded)!r}")
        loaded = {key: value for key, value in loaded.items() if key in keys}
    if title is None:
        title = f"{Path(path).name} (loaded)"
    dumped = yaml.safe_dump(loaded, sort_keys=False, allow_unicode=True)
    return ShownYaml(text=dumped, title=title)


if test():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_s:
        t = Path(tmp_s)
        (t / "base.yaml").write_text("model:\n  layers: 6\n  dim: 512\nfeatures: [amp]\n", encoding="utf-8")
        (t / "run.yaml").write_text(
            "_compose:\n  - base.yaml\n# deeper\nmodel:\n  layers: 12\nfeatures: !append [ddp]\n",
            encoding="utf-8",
        )
        loaded = show_loaded(t / "run.yaml")
        assert loaded.title == "run.yaml (loaded)"
        assert str(loaded) == "model:\n  layers: 12\n  dim: 512\nfeatures:\n- amp\n- ddp\n"

        only_features = show_loaded(t / "run.yaml", keys=["features"], overrides={"features": ["cpu"]})
        assert str(only_features) == "features:\n- cpu\n"
