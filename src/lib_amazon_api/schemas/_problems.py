"""How the document readers and the notification reader read JSON, and name what they refuse.

Both share it, so the JSON is read the same and a refusal reads the same whatever was refused.
Each problem names where it is (``loc`` joined with dots) and what is wrong, never the value: a
report row or a notification can carry personal data.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pydantic_core

from ..apis._runtime import worded_for_json
from ..domain.errors import SHOWN_PROBLEMS, problem_line

if TYPE_CHECKING:
    from pydantic import ValidationError

__all__ = ["problems", "strict_json"]


def strict_json(text: str | bytes | bytearray) -> object:
    """Read ``text`` as JSON, refusing ``NaN`` and ``Infinity``, without a cache of repeated strings.

    The cache would grow with the distinct strings of a whole report read row by row.

    Args:
        text: The JSON text.

    Returns:
        The value: a dict, list, str, int, float, bool or None.

    Raises:
        ValueError: The text is not valid JSON, or holds ``NaN`` or ``Infinity``.

    Examples:
        >>> strict_json(b'{"a": [1, 2.5]}')
        {'a': [1, 2.5]}
        >>> strict_json("NaN")
        Traceback (most recent call last):
        ...
        ValueError: expected value at line 1 column 1
    """
    parsed: object = pydantic_core.from_json(text, cache_strings=False, allow_inf_nan=False)
    return parsed


def problems(error: ValidationError) -> str:
    """Return the first :data:`SHOWN_PROBLEMS` problems of ``error``, and how many more there are.

    Each is worded as for JSON input (:func:`~lib_amazon_api.apis._runtime.worded_for_json`): the
    readers validate the JSON tree :func:`strict_json` builds, or the text itself, and a refusal
    reads the same either way.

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
    items = worded_for_json(error)
    lines = [problem_line(loc, message=message, empty="<value>") for loc, message in items[:SHOWN_PROBLEMS]]
    more = len(items) - SHOWN_PROBLEMS
    return "; ".join(lines) + (f"; and {more} more" if more > 0 else "")
