"""How a refusal of a document, a row or a notification names the problems pydantic found.

The document readers and the notification reader share it, so a refusal reads the same whatever
was refused. Each problem names where it is (``loc`` joined with dots) and what is wrong, never
the value: a report row or a notification can carry personal data.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pydantic import ValidationError

__all__ = ["SHOWN_PROBLEMS", "problems"]

#: How many validation problems a refusal names; the rest are counted.
SHOWN_PROBLEMS = 3


def problems(error: ValidationError) -> str:
    """Return the first :data:`SHOWN_PROBLEMS` problems of ``error``, and how many more there are.

    Args:
        error: What pydantic raised.

    Returns:
        ``"<where>: <what>"`` per problem, joined with ``"; "``, plus ``"; and N more"`` past the
        shown ones.

    Examples:
        >>> from pydantic import BaseModel, ValidationError
        >>> class Row(BaseModel):
        ...     a: int
        ...     b: int
        >>> try:
        ...     Row.model_validate({"a": "x"})
        ... except ValidationError as exc:
        ...     print(problems(exc))
        a: Input should be a valid integer, unable to parse string as an integer; b: Field required
    """
    items = error.errors(include_input=False, include_url=False)
    lines = [f"{'.'.join(str(part) for part in item['loc']) or '<value>'}: {item['msg']}" for item in items[:SHOWN_PROBLEMS]]
    more = len(items) - SHOWN_PROBLEMS
    return "; ".join(lines) + (f"; and {more} more" if more > 0 else "")
