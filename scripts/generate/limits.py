"""The limits a model states for a value (its size, length, range, pattern): reading, wording, checking.

:func:`read_limits` takes the keywords of one schema or parameter object that apply to the kind
of value it describes: the item counts to a list, the lengths and the pattern to a string, the
range to a number. A keyword written on another kind (``pattern`` on a number) applies to
nothing in JSON Schema; it is left out and named in the generator's report. One such keyword is
read anyway: ``minLength`` and ``maxLength`` on an array are the item counts they evidently mean
(Amazon's messaging model limits five attachment lists that way), and each such reading is
reported too.
The schema converter adds the limits of a referenced alias and of an array's items.

The generated client checks a request against every limit before sending (``RequestBuilder``);
answers are never checked. The limits also
go into the docstring as one sentence, so a reader learns, for example, that a parameter
documented as "a comma-delimited list" takes at most one item.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from pydantic_core import SchemaError, SchemaValidator, core_schema

from .ir import Limits
from .jsonutil import UnhandledConstructError

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .ir import ModelDecl
    from .jsonutil import JsonMap

__all__ = ["LIMIT_KEYS", "LimitNotes", "check_model_patterns", "check_pattern", "limits_note", "patterns", "read_limits", "render_limits", "with_limits"]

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
    "minProperties": ("object", "min_properties"),
}

#: The limit keywords a schema or parameter object may carry.
LIMIT_KEYS = frozenset(_KEYWORDS)
_FLAGS = frozenset({"uniqueItems", "exclusiveMinimum", "exclusiveMaximum"})
_COUNTS = frozenset({"minItems", "maxItems", "minLength", "maxLength", "minProperties"})
# The length keywords read as item counts on an array, with the attribute each fills.
_LENGTHS_AS_COUNTS = {"minLength": "min_items", "maxLength": "max_items"}

# The attributes the generated client checks (and the flag that names the keywords in a
# refusal), in the order the runtime ``Limits`` declares them.
_CHECKED = (
    "min_items",
    "max_items",
    "unique_items",
    "min_length",
    "max_length",
    "minimum",
    "maximum",
    "exclusive_minimum",
    "exclusive_maximum",
    "multiple_of",
    "pattern",
    "min_properties",
    "lengths_count_items",
)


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


@dataclass(slots=True)
class LimitNotes:
    """What :func:`read_limits` did with the keywords that do not apply to the kind of value, for the report.

    Attributes:
        ignored: One line per keyword left out.
        counted: One line per ``minLength`` or ``maxLength`` on an array read as an item count.
    """

    ignored: list[str] = field(default_factory=list[str])
    counted: list[str] = field(default_factory=list[str])


def _lengths_as_counts(node: JsonMap, where: str, notes: LimitNotes) -> dict[str, object]:
    """The item counts an array states as ``minLength``/``maxLength``; refused beside ``minItems``/``maxItems``.

    Both spellings on one list would leave it open which count is meant, so the generator stops
    there rather than pick one (no model in the vendored spec does it).
    """
    lengths = [key for key in _LENGTHS_AS_COUNTS if key in node]
    if not lengths:
        return {}
    if "minItems" in node or "maxItems" in node:
        raise UnhandledConstructError(where, "a list with both an item count (minItems/maxItems) and a length (minLength/maxLength)")
    notes.counted += [f"{where}: {key} {node[key]!r} on a list" for key in lengths]
    return {_LENGTHS_AS_COUNTS[key]: _value(node, key, where) for key in lengths} | {"lengths_count_items": True}


def read_limits(node: JsonMap, *, kind: str | None, what: str, where: str, notes: LimitNotes) -> Limits | None:
    """Return the limits ``node`` states for a value of ``kind``, or None when it states none.

    ``minLength`` and ``maxLength`` on an array are read as its item counts; every other keyword
    that does not apply to ``kind`` is left out.

    Args:
        node: A schema or parameter object.
        kind: ``array``, ``string``, ``number`` or ``object``: the kind of value the generated
            type holds (``object`` for a model or a map); None for any other (a bool, a date).
        what: That kind in words, for the report (``a list``).
        where: The node's JSON pointer.
        notes: Receives one line per keyword left out and per length read as an item count.

    Returns:
        The limits, without items (the converter adds those).

    Raises:
        UnhandledConstructError: A keyword whose value has the wrong JSON type, or an array with
            both an item count and a length.

    Examples:
        >>> read_limits({"type": "string", "maxLength": 3}, kind="string", what="a string", where="#/x", notes=LimitNotes()) == Limits(max_length=3)
        True
        >>> notes = LimitNotes()
        >>> counted = read_limits({"type": "array", "maxLength": 5}, kind="array", what="a list", where="#/a", notes=notes)
        >>> counted == Limits(max_items=5, lengths_count_items=True)
        True
        >>> notes.counted
        ['#/a: maxLength 5 on a list']
        >>> read_limits({"type": "integer", "pattern": "^[0-9]+$"}, kind="number", what="a number", where="#/y", notes=notes), notes.ignored
        (None, ['#/y: pattern does not apply to a number'])
    """
    found = _lengths_as_counts(node, where, notes) if kind == "array" else {}
    for key, (applies_to, attribute) in _KEYWORDS.items():
        if key not in node or (kind == "array" and key in _LENGTHS_AS_COUNTS):
            continue
        value = _value(node, key, where)
        if applies_to != kind:
            notes.ignored.append(f"{where}: {key} does not apply to {what}")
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


def patterns(limits: Limits | None) -> list[str]:
    """Return the patterns of ``limits`` and of the limits of its items, outermost first.

    Examples:
        >>> patterns(Limits(pattern="^a$", items=Limits(pattern="^b$")))
        ['^a$', '^b$']
        >>> patterns(None)
        []
    """
    if limits is None:
        return []
    return ([limits.pattern] if limits.pattern is not None else []) + patterns(limits.items)


def check_model_patterns(models: Iterable[ModelDecl]) -> None:
    """Refuse a pattern on a field of ``models`` that the client's regex engine cannot compile.

    Raises:
        UnhandledConstructError: A field's pattern does not compile there; it names the field's pointer.
    """
    for model in models:
        for item in model.fields:
            for pattern in patterns(item.limits):
                check_pattern(pattern, where=f"{model.origin}/properties/{item.json_name}")


def render_limits(limits: Limits, *, name: str) -> str:
    """Return the constructor call of the runtime ``Limits`` for the checked keywords of ``limits``.

    Args:
        limits: The limits.
        name: The name the generated module imports the runtime class under.

    Returns:
        For example ``_Limits(min_items=1, items=_Limits(max_length=10))``.

    Examples:
        >>> render_limits(Limits(max_items=2, unique_items=True, items=Limits(pattern="^a$")), name="_Limits")
        "_Limits(max_items=2, unique_items=True, items=_Limits(pattern='^a$'))"
        >>> render_limits(Limits(multiple_of=5), name="_Limits")
        '_Limits(multiple_of=5)'
        >>> render_limits(Limits(minimum=0, exclusive_minimum=True), name="_Limits")
        '_Limits(minimum=0, exclusive_minimum=True)'
        >>> render_limits(Limits(max_items=5, lengths_count_items=True), name="_Limits")
        '_Limits(max_items=5, lengths_count_items=True)'
        >>> render_limits(Limits(min_properties=1), name="_Limits")
        '_Limits(min_properties=1)'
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
    if parts and limits.lengths_count_items:
        parts[-1] += " (written as minLength/maxLength on the list)"
    if limits.unique_items:
        parts.append("no item twice")
    parts += _between(limits.min_length, limits.max_length, "character")
    parts += _range(limits)
    if limits.pattern is not None:
        parts.append(f"matching the pattern ``{limits.pattern}``")
    if limits.min_properties is not None:
        parts.append("at least 1 entry" if limits.min_properties == 1 else f"at least {limits.min_properties} entries")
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
        >>> limits_note(Limits(min_items=1, max_items=5, lengths_count_items=True))
        'Limits in the model: at least 1 item; at most 5 items (written as minLength/maxLength on the list).'
        >>> limits_note(Limits(min_properties=2))
        'Limits in the model: at least 2 entries.'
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
