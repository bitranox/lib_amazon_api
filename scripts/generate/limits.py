"""The limits a model states for a value (its size, length, range, pattern): reading, wording, checking.

:func:`read_limits` takes the keywords of one schema or parameter object that apply to the kind
of value it describes: the item counts to a list, the lengths and the pattern to a string, the
range to a number. A keyword written on another kind (``maxLength`` on an array, ``pattern`` on
a number) applies to nothing in JSON Schema; it is left out and named in the generator's report.
The schema converter adds the limits of a referenced alias and of an array's items.

The generated client checks a request against every limit but ``uniqueItems`` and
``multipleOf`` before sending (``RequestBuilder``); answers are never checked. The limits also
go into the docstring as one sentence, so a reader learns, for example, that a parameter
documented as "a comma-delimited list" takes at most one item.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from pydantic_core import SchemaError, SchemaValidator, core_schema

from .ir import Limits
from .jsonutil import UnhandledConstructError

if TYPE_CHECKING:
    from .jsonutil import JsonMap

__all__ = ["LIMIT_KEYS", "check_pattern", "limits_note", "read_limits", "render_limits", "with_limits"]

# Each keyword with the kind of value it applies to and the Limits attribute it fills.
_KEYWORDS: dict[str, tuple[str, str]] = {
    "minItems": ("array", "min_items"),
    "maxItems": ("array", "max_items"),
    "uniqueItems": ("array", "unique_items"),
    "minLength": ("string", "min_length"),
    "maxLength": ("string", "max_length"),
    "pattern": ("string", "pattern"),
    "minimum": ("number", "minimum"),
    "maximum": ("number", "maximum"),
    "exclusiveMinimum": ("number", "exclusive_minimum"),
    "exclusiveMaximum": ("number", "exclusive_maximum"),
    "multipleOf": ("number", "multiple_of"),
}

#: The limit keywords a schema or parameter object may carry.
LIMIT_KEYS = frozenset(_KEYWORDS)
_FLAGS = frozenset({"uniqueItems", "exclusiveMinimum", "exclusiveMaximum"})
_COUNTS = frozenset({"minItems", "maxItems", "minLength", "maxLength"})

# The attributes the generated client checks; unique_items and multiple_of are only documented.
_CHECKED = ("min_items", "max_items", "min_length", "max_length", "minimum", "maximum", "exclusive_minimum", "exclusive_maximum", "pattern")


def _value(node: JsonMap, key: str, where: str) -> object:
    value = node[key]
    if key in _FLAGS:
        valid = isinstance(value, bool)
    elif key == "pattern":
        valid = isinstance(value, str)
    elif key in _COUNTS:
        valid = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    else:
        valid = isinstance(value, int | float) and not isinstance(value, bool)
    if not valid:
        raise UnhandledConstructError(where, f"{key} with the value {value!r}")
    return value


def read_limits(node: JsonMap, *, kind: str | None, what: str, where: str, ignored: list[str]) -> Limits | None:
    """Return the limits ``node`` states for a value of ``kind``, or None when it states none.

    Args:
        node: A schema or parameter object.
        kind: ``array``, ``string`` or ``number``: the kind of value the generated type holds;
            None for any other (a bool, a date, a model, a map).
        what: That kind in words, for the report (``a list``).
        where: The node's JSON pointer.
        ignored: Receives one line per keyword that does not apply to ``kind``.

    Returns:
        The limits, without items (the converter adds those).

    Raises:
        UnhandledConstructError: A keyword whose value has the wrong JSON type.

    Examples:
        >>> read_limits({"type": "string", "maxLength": 3}, kind="string", what="a string", where="#/x", ignored=[]) == Limits(max_length=3)
        True
        >>> report: list[str] = []
        >>> read_limits({"type": "array", "maxLength": 5}, kind="array", what="a list", where="#/a", ignored=report), report
        (None, ['#/a: maxLength does not apply to a list'])
    """
    found: dict[str, object] = {}
    for key, (applies_to, attribute) in _KEYWORDS.items():
        if key not in node:
            continue
        value = _value(node, key, where)
        if applies_to != kind:
            ignored.append(f"{where}: {key} does not apply to {what}")
        else:
            found[attribute] = value
    return replace(Limits(), **found) if found else None


def check_pattern(pattern: str, *, where: str) -> None:
    """Refuse a request pattern that the client's regex engine (pydantic-core's, Rust ``regex``) cannot compile.

    Args:
        pattern: The pattern.
        where: Where it is declared, for the refusal.

    Raises:
        UnhandledConstructError: It does not compile there (look-around, a backreference ...).

    Examples:
        >>> check_pattern("^[A-Z]{2}$", where="#/x")
        >>> check_pattern("^(?=A)B$", where="#/x")
        Traceback (most recent call last):
        ...
        generate.jsonutil.UnhandledConstructError: #/x: the request pattern '^(?=A)B$' does not compile in the client's regex engine (Rust regex)
    """
    try:
        SchemaValidator(core_schema.str_schema(pattern=pattern))
    except SchemaError:
        raise UnhandledConstructError(where, f"the request pattern {pattern!r} does not compile in the client's regex engine (Rust regex)") from None


def render_limits(limits: Limits, *, name: str) -> str:
    """Return the constructor call of the runtime ``Limits`` for the checked keywords of ``limits``.

    Args:
        limits: The limits.
        name: The name the generated module imports the runtime class under.

    Returns:
        For example ``_Limits(min_items=1, items=_Limits(max_length=10))``.

    Examples:
        >>> render_limits(Limits(max_items=2, unique_items=True, items=Limits(pattern="^a$")), name="_Limits")
        "_Limits(max_items=2, items=_Limits(pattern='^a$'))"
        >>> render_limits(Limits(minimum=0, exclusive_minimum=True), name="_Limits")
        '_Limits(minimum=0, exclusive_minimum=True)'
    """
    # By identity: a bound of 0 equals False, and a ``not in (None, False)`` test would drop it.
    values = [(attribute, getattr(limits, attribute)) for attribute in _CHECKED]
    arguments = [f"{attribute}={value!r}" for attribute, value in values if value is not None and value is not False]
    if limits.items is not None and limits.items.checked:
        arguments.append(f"items={render_limits(limits.items, name=name)}")
    return f"{name}({', '.join(arguments)})"


def _number(value: float | None) -> str | None:
    return None if value is None else str(value)


def _count(value: int | None, unit: str) -> str | None:
    if value is None:
        return None
    return f"{value} {unit}" if value == 1 else f"{value} {unit}s"


def _between(low_value: int | None, high_value: int | None, unit: str) -> list[str]:
    low, high = _count(low_value, unit), _count(high_value, unit)
    if low is not None and low == high:
        return [f"exactly {low}"]
    return ([f"at least {low}"] if low is not None else []) + ([f"at most {high}"] if high is not None else [])


def _range(limits: Limits) -> list[str]:
    parts: list[str] = []
    low, high = _number(limits.minimum), _number(limits.maximum)
    if low is not None:
        parts.append(f"more than {low}" if limits.exclusive_minimum else f"at least {low}")
    if high is not None:
        parts.append(f"less than {high}" if limits.exclusive_maximum else f"at most {high}")
    step = _number(limits.multiple_of)
    if step is not None:
        parts.append(f"a multiple of {step}")
    return parts


def _parts(limits: Limits) -> list[str]:
    parts = _between(limits.min_items, limits.max_items, "item")
    if limits.unique_items:
        parts.append("no item twice")
    parts += _between(limits.min_length, limits.max_length, "character")
    parts += _range(limits)
    if limits.pattern is not None:
        parts.append(f"matching the pattern ``{limits.pattern}``")
    if limits.items is not None:
        item_parts = _parts(limits.items)
        if item_parts:
            parts.append("each item " + ", ".join(item_parts))
    return parts


def limits_note(limits: Limits | None) -> str:
    """Return the sentence naming ``limits``, or "" when there are none.

    Args:
        limits: The limits of a parameter or field.

    Returns:
        For example ``Limits in the model: at most 1 item; each item at most 10 characters.``

    Examples:
        >>> limits_note(Limits(max_items=1, items=Limits(max_length=10)))
        'Limits in the model: at most 1 item; each item at most 10 characters.'
        >>> limits_note(Limits(minimum=1, maximum=20))
        'Limits in the model: at least 1; at most 20.'
        >>> limits_note(None)
        ''
    """
    parts = [] if limits is None else _parts(limits)
    return "Limits in the model: " + "; ".join(parts) + "." if parts else ""


def with_limits(doc: str, limits: Limits | None) -> str:
    """Return ``doc`` with the limits sentence as a paragraph of its own.

    Args:
        doc: The description from the model, possibly empty.
        limits: The limits of the parameter or field it describes.

    Returns:
        The description, followed by the limits sentence when there are limits.

    Examples:
        >>> with_limits("Store ids.", Limits(max_items=1))
        'Store ids.\\n\\nLimits in the model: at most 1 item.'
        >>> with_limits("", Limits(max_length=3))
        'Limits in the model: at most 3 characters.'
    """
    note = limits_note(limits)
    if not note:
        return doc
    return f"{doc.rstrip()}\n\n{note}" if doc.strip() else note
