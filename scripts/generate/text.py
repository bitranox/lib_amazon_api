"""Turn Amazon's description texts into docstring bodies the generated files can hold.

The generated files are pure ASCII: typographic punctuation is replaced by its ASCII form and
any other non-ASCII character is written as a backslash-u escape, which the (non-raw) docstring
turns back into the character at run time. Backslashes and triple quotes are escaped so the
text cannot end the docstring early. Long lines are wrapped to fit the line length.
"""

from __future__ import annotations

import textwrap

__all__ = [
    "LINE_LENGTH",
    "append_docstring",
    "docstring_lines",
    "escape_docstring",
    "one_paragraph",
]

# Code points, not literal characters, so this source file stays ASCII as well.
_TYPOGRAPHIC = str.maketrans(
    {
        chr(0x2018): "'",
        chr(0x2019): "'",
        chr(0x201C): '"',
        chr(0x201D): '"',
        chr(0x2013): "-",
        chr(0x2014): "-",
        chr(0x2026): "...",
        chr(0x00A0): " ",
        chr(0x202F): " ",
        chr(0x2009): " ",
        chr(0x200B): "",
        chr(0xFEFF): "",
    }
)
_ASCII_END = 128
#: The longest line of a generated file (the project's ruff line length).
LINE_LENGTH = 160
# What a docstring line holds beside its text: the opening or closing triple quote and the margin
# the formatter keeps.
_DOCSTRING_FRAME = 8


def escape_docstring(text: str) -> str:
    """Return ``text`` safe inside a triple-quoted, non-raw, ASCII-only docstring.

    Examples:
        >>> escape_docstring("it" + chr(0x2019) + "s caf" + chr(0xE9))
        "it's caf\\\\u00e9"
    """
    text = text.translate(_TYPOGRAPHIC).replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    return "".join(char if ord(char) < _ASCII_END else f"\\u{ord(char):04x}" for char in text)


def one_paragraph(text: str) -> str:
    """Collapse all whitespace of ``text`` into single spaces.

    Examples:
        >>> one_paragraph("a  b" + chr(10) + chr(10) + " c ")
        'a b c'
    """
    return " ".join(text.split())


def _wrap(line: str, width: int) -> list[str]:
    """Wrap one line, keeping its indentation; a bullet's continuation lines align under its text."""
    stripped = line.lstrip()
    indent = line[: len(line) - len(stripped)]
    hanging = indent + ("  " if stripped[:2] in {"* ", "- "} else "")
    return textwrap.wrap(stripped, width=width, initial_indent=indent, subsequent_indent=hanging, break_long_words=False, break_on_hyphens=False)


def docstring_lines(text: str, *, width: int) -> list[str]:
    """Return the lines of a docstring body, wrapped to ``width`` and escaped.

    Paragraph breaks and Markdown table rows are kept; a line longer than ``width`` is wrapped
    at spaces (a single word longer than the width stays whole).

    Args:
        text: The description.
        width: The longest line wanted, indentation excluded.

    Returns:
        The lines without a trailing empty line.
    """
    lines: list[str] = []
    for raw in text.strip().splitlines():
        line = raw.rstrip()
        if len(line) <= width or line.lstrip().startswith("|"):
            lines.append(line)
            continue
        lines.extend(_wrap(line, width))
    while lines and not lines[-1].strip():
        lines.pop()
    escaped = [escape_docstring(line) for line in lines]
    # A text ending in a quote would run into the closing triple quote of a one-line docstring.
    if escaped and escaped[-1].endswith('"'):
        escaped[-1] = escaped[-1][:-1] + '\\"'
    return escaped


def append_docstring(lines: list[str], text: str, *, indent: str) -> None:
    """Append ``text`` as a docstring at ``indent`` to ``lines``, the layout every generated module uses.

    A body of one line goes on one line with its quotes; a longer one opens on its first line and
    closes on a line of its own. An empty text adds nothing.

    Args:
        lines: The lines of the file being rendered.
        text: The description.
        indent: The indentation of the docstring.

    Examples:
        >>> rendered: list[str] = []
        >>> append_docstring(rendered, "One line.", indent="    ")
        >>> len(rendered), rendered[0].count(chr(34)), rendered[0].strip().strip(chr(34))
        (1, 6, 'One line.')
    """
    body = docstring_lines(text, width=LINE_LENGTH - len(indent) - _DOCSTRING_FRAME)
    if not body:
        return
    if len(body) == 1:
        lines.append(f'{indent}"""{body[0]}"""')
        return
    lines.append(f'{indent}"""{body[0]}')
    lines.extend(f"{indent}{line}" if line.strip() else "" for line in body[1:])
    lines.append(f'{indent}"""')
