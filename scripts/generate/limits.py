"""Write the limits a model states for a value (its size, length, range, pattern) as one sentence.

The generated code enforces none of these limits: a request outside them is sent and Amazon
answers it. The sentence goes into the docstring so a reader learns, for example, that a
parameter documented as "a comma-delimited list" takes at most one item.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .jsonutil import as_map

if TYPE_CHECKING:
    from .jsonutil import JsonMap

__all__ = ["limits_note", "with_limits"]


def _number(value: object) -> str | None:
    """Return a JSON number as text, or None for anything else (a bool is not a number here)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return str(value)


def _count(value: object, unit: str) -> str | None:
    text = _number(value)
    if text is None:
        return None
    return f"{text} {unit}" if text == "1" else f"{text} {unit}s"


def _between(node: JsonMap, low_key: str, high_key: str, unit: str) -> list[str]:
    low, high = _count(node.get(low_key), unit), _count(node.get(high_key), unit)
    if low is not None and low == high:
        return [f"exactly {low}"]
    return ([f"at least {low}"] if low is not None else []) + ([f"at most {high}"] if high is not None else [])


def _range(node: JsonMap) -> list[str]:
    parts: list[str] = []
    low, high = _number(node.get("minimum")), _number(node.get("maximum"))
    if low is not None:
        parts.append(f"more than {low}" if node.get("exclusiveMinimum") is True else f"at least {low}")
    if high is not None:
        parts.append(f"less than {high}" if node.get("exclusiveMaximum") is True else f"at most {high}")
    step = _number(node.get("multipleOf"))
    if step is not None:
        parts.append(f"a multiple of {step}")
    return parts


def _limits(node: JsonMap) -> list[str]:
    parts = _between(node, "minItems", "maxItems", "item")
    if node.get("uniqueItems") is True:
        parts.append("no item twice")
    parts += _between(node, "minLength", "maxLength", "character")
    parts += _range(node)
    pattern = node.get("pattern")
    if isinstance(pattern, str):
        parts.append(f"matching the pattern ``{pattern}``")
    return parts


def limits_note(node: JsonMap) -> str:
    """Return the sentence naming the limits ``node`` states, or "" when it states none.

    Args:
        node: A parameter or schema object of the model.

    Returns:
        For example ``Limits in the model: at most 1 item; each item at most 10 characters.``

    Examples:
        >>> limits_note({"type": "array", "maxItems": 1, "items": {"type": "string", "maxLength": 10}})
        'Limits in the model: at most 1 item; each item at most 10 characters.'
        >>> limits_note({"type": "integer", "minimum": 1, "maximum": 20})
        'Limits in the model: at least 1; at most 20.'
        >>> limits_note({"type": "string"})
        ''
    """
    parts = _limits(node)
    if "items" in node:
        item_parts = _limits(as_map(node["items"], "items"))
        if item_parts:
            parts.append("each item " + ", ".join(item_parts))
    return "Limits in the model: " + "; ".join(parts) + "." if parts else ""


def with_limits(doc: str, node: JsonMap) -> str:
    """Return ``doc`` with the limits sentence of ``node`` as a paragraph of its own.

    Args:
        doc: The description from the model, possibly empty.
        node: The parameter or schema object it describes.

    Returns:
        The description, followed by the limits sentence when the model states any.

    Examples:
        >>> with_limits("Store ids.", {"maxItems": 1})
        'Store ids.\\n\\nLimits in the model: at most 1 item.'
        >>> with_limits("", {"maxLength": 3})
        'Limits in the model: at most 3 characters.'
    """
    note = limits_note(node)
    if not note:
        return doc
    return f"{doc.rstrip()}\n\n{note}" if doc.strip() else note
