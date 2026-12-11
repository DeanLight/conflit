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
# # Printing YAML and Python in colour
#
# `show_yaml` prints a YAML config the way it is written, comments kept, with keys, strings, numbers, booleans,
# comments and tags (`!override`, `!append`) each in their own colour. `pprint_python` does the same for a Python
# file or source. Where colour cannot be read (a pipe, a file, CI logs, `NO_COLOR`), each prints the plain text. A
# notebook gets ANSI codes in its stream output, which Jupyter and nbconvert show in colour.

# %%
from __future__ import annotations

import inspect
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


def _highlight(text: str, lexer_name: str, bg: str) -> str:
    """`text` with the 16 standard ANSI colour codes that the pygments lexer `lexer_name` gives it. Plain text when
    pygments is missing."""
    try:
        from pygments import highlight
        from pygments.formatters import TerminalFormatter
        from pygments.lexers import get_lexer_by_name
    except ImportError:
        return text
    coloured = highlight(text, get_lexer_by_name(lexer_name), TerminalFormatter(bg=bg))
    return coloured if text.endswith("\n") else coloured.rstrip("\n")


def _read(source: str | os.PathLike) -> str:
    """A path (a str with no newline, or a PathLike) read as written; any other str is the text itself."""
    if isinstance(source, os.PathLike) or "\n" not in source:
        return Path(source).read_text()
    return source


def _print(text: str, lexer_name: str, file: TextIO | None, color: bool | None, bg: str) -> None:
    use = wants_color(file) if color is None else color
    print(_highlight(text, lexer_name, bg) if use else text, end="" if text.endswith("\n") else "\n", file=file)


def highlight_yaml(text: str, *, bg: str = BACKGROUND) -> str:
    """`text` with the 16 standard ANSI colour codes added (a light or a dark theme shows each in shades that read on
    it); with the codes taken out it is `text` again. Plain text when pygments
    is missing."""
    return _highlight(text, "yaml", bg)


def show_yaml(source: str | os.PathLike | MemoryFile | Mapping[str, Any] | Sequence[Any], *,
              file: TextIO | None = None, color: bool | None = None, bg: str = BACKGROUND) -> None:
    """Print YAML, in colour where it can be read in colour. A path (a str with no newline, or a PathLike) is read as
    written, comments kept; a MemoryFile prints its text; a str with a newline is YAML text; a mapping or a list is
    dumped first (yaml.safe_dump, keys in their order). color=None asks wants_color(file)."""
    if isinstance(source, MemoryFile):
        text = source.text
    elif isinstance(source, (str, os.PathLike)):
        text = _read(source)
    else:
        text = yaml.safe_dump(source, sort_keys=False)
    _print(text, "yaml", file, color, bg)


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


# %% [markdown]
# `pprint_python` prints Python source with keywords, names, strings, numbers and comments each in their own colour.
# It takes a path, source text, or a function, class or module, whose source `inspect.getsource` finds.

# %%
def highlight_python(text: str, *, bg: str = BACKGROUND) -> str:
    """`text` with the 16 standard ANSI colour codes of Python syntax added; with the codes taken out it is `text`
    again. Plain text when pygments is missing."""
    return _highlight(text, "python", bg)


def pprint_python(source: str | os.PathLike | Any, *, file: TextIO | None = None, color: bool | None = None,
                  bg: str = BACKGROUND) -> None:
    """Print Python source, in colour where it can be read in colour. A path (a str with no newline, or a PathLike)
    is read as written; a str with a newline is source text; a function, class or module prints its source.
    color=None asks wants_color(file)."""
    text = _read(source) if isinstance(source, (str, os.PathLike)) else inspect.getsource(source)
    _print(text, "python", file, color, bg)


# %%
if test():
    code = "# a comment\ndef f(x: int) -> str:\n    return f\"{x}\"  # why\n"
    assert ANSI.sub("", highlight_python(code)) == code                  # the colour codes add nothing else
    assert highlight_python(code) != code

    out = io.StringIO()
    pprint_python(code, file=out, color=False)
    assert out.getvalue() == code                                        # source text, plain when colour is off

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "m.py"
        path.write_text(code)
        for given in (path, str(path)):
            out = io.StringIO()
            pprint_python(given, file=out, color=True)
            assert ANSI.sub("", out.getvalue()) == code                  # a path is read as written

    out = io.StringIO()
    pprint_python(wants_color, file=out, color=False)
    assert out.getvalue().startswith("def wants_color(")                 # a function prints its source
    pprint_python(code, color=True)                                      # what a notebook shows
