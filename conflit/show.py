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
# # Printing YAML in colour
#
# `show_yaml` prints a YAML config the way it is written, comments kept, with keys, strings, numbers, booleans,
# comments and tags (`!override`, `!append`) each in their own colour. Where colour cannot be read (a pipe, a file,
# CI logs, `NO_COLOR`), it prints the plain text. A notebook gets ANSI codes in its stream output, which Jupyter and
# nbconvert show in colour.

# %%
from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

import yaml
from juplit import test

from conflit.config import MemoryFile

BACKGROUND = "dark"           # the palette of the 16 standard ANSI colours, which every theme maps to its own shades


# %%
def wants_color(file: TextIO | None = None) -> bool:
    """NO_COLOR set: False. FORCE_COLOR set: True. An IPython kernel printing to sys.stdout: True. A terminal: True.
    Anything else (a pipe, a file, CI logs): False."""
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    out = sys.stdout if file is None else file
    if out is sys.stdout and "ipykernel" in sys.modules:
        return True
    return bool(getattr(out, "isatty", lambda: False)())


def highlight_yaml(text: str, *, bg: str = BACKGROUND) -> str:
    """`text` with the 16 standard ANSI colour codes added (a light or a dark theme shows each in shades that read on
    it); with the codes taken out it is `text` again. Plain text when pygments
    is missing."""
    try:
        from pygments import highlight
        from pygments.formatters import TerminalFormatter
        from pygments.lexers import YamlLexer
    except ImportError:
        return text
    coloured = highlight(text, YamlLexer(), TerminalFormatter(bg=bg))
    return coloured if text.endswith("\n") else coloured.rstrip("\n")


def show_yaml(source: str | os.PathLike | MemoryFile | Mapping[str, Any] | Sequence[Any], *,
              file: TextIO | None = None, color: bool | None = None, bg: str = BACKGROUND) -> None:
    """Print YAML, in colour where it can be read in colour. A path (a str with no newline, or a PathLike) is read as
    written, comments kept; a MemoryFile prints its text; a str with a newline is YAML text; a mapping or a list is
    dumped first (yaml.safe_dump, keys in their order). color=None asks wants_color(file)."""
    if isinstance(source, MemoryFile):
        text = source.text
    elif isinstance(source, os.PathLike) or (isinstance(source, str) and "\n" not in source):
        text = Path(source).read_text()
    elif isinstance(source, str):
        text = source
    else:
        text = yaml.safe_dump(source, sort_keys=False)
    use = wants_color(file) if color is None else color
    print(highlight_yaml(text, bg=bg) if use else text, end="" if text.endswith("\n") else "\n", file=file)


# %%
if test():
    import io
    import re
    import tempfile

    ANSI = re.compile(r"\x1b\[[0-9;]*m")
    text = "# a comment\nsyscalls:\n  llm: {config: !override {models: [mini]}}\n  n: 3\n"
    assert ANSI.sub("", highlight_yaml(text)) == text                    # the colour codes add nothing else
    assert highlight_yaml(text) != text                                  # and there are some

    out = io.StringIO()
    show_yaml(text, file=out, color=False)
    assert out.getvalue() == text                                        # plain when colour is off

    out = io.StringIO()
    show_yaml(MemoryFile("override.yaml", text), file=out, color=False)
    assert out.getvalue() == text                                        # a memory file prints its text

    out = io.StringIO()
    show_yaml({"b": 1, "a": [1, 2]}, file=out, color=False)
    assert out.getvalue() == "b: 1\na:\n- 1\n- 2\n"                      # a mapping keeps its key order

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "c.yaml"
        path.write_text(text)
        for given in (path, str(path)):
            out = io.StringIO()
            show_yaml(given, file=out, color=True)
            assert ANSI.sub("", out.getvalue()) == text                  # a path is read as written

    assert not wants_color(io.StringIO())                                # a file is never coloured
    os.environ["FORCE_COLOR"] = "1"
    try:
        assert wants_color(io.StringIO())
        os.environ["NO_COLOR"] = "1"
        assert not wants_color(io.StringIO())                            # NO_COLOR wins
    finally:
        os.environ.pop("FORCE_COLOR", None)
        os.environ.pop("NO_COLOR", None)
