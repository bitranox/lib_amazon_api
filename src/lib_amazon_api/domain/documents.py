"""How much of a JSON document is held while it is parsed into its typed model.

A report or feed processing report is parsed either whole (``parse_document``), which holds the
document and its model at once, or row by row (``iter_rows``), which holds one row at a time.
:class:`DocumentLimits` bounds both, so a document larger than expected, or a broken one whose
row never ends, is refused instead of filling the memory.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["DEFAULT_MAX_DOCUMENT_BYTES", "DEFAULT_MAX_ROW_BYTES", "MAX_LIMIT_BYTES", "DocumentLimits"]

#: The default for :attr:`DocumentLimits.max_document_bytes`: 32 MiB. A whole parse holds the
#: document, the parsed JSON and the model at once, several times the document's size; at this
#: cap that stays in the hundreds of megabytes. A larger report is read with ``iter_rows``.
DEFAULT_MAX_DOCUMENT_BYTES = 32 * 1024 * 1024
#: The default for :attr:`DocumentLimits.max_row_bytes`: 1 MiB, about 200 times the largest row
#: in Amazon's example documents (under 5 KB), so only a broken document, whose row never ends,
#: reaches it.
DEFAULT_MAX_ROW_BYTES = 1024 * 1024
#: The largest value either limit accepts: 1 TiB, far beyond what fits in memory.
MAX_LIMIT_BYTES = 1024**4


@dataclass(frozen=True, slots=True)
class DocumentLimits:
    """The byte limits of a typed parse; ``[amazon.documents]`` sets them.

    Attributes:
        max_document_bytes: The most bytes ``parse_document`` reads; a longer document is refused
            as soon as the count passes it, before the rest is read.
        max_row_bytes: The most bytes ``iter_rows`` holds for one row (one element of a root
            array) or one other root member; a longer one is refused.

    Raises:
        ValueError: A limit is not a whole number from 1 to :data:`MAX_LIMIT_BYTES`.

    Examples:
        >>> DocumentLimits().max_row_bytes
        1048576
        >>> DocumentLimits(max_row_bytes=0)
        Traceback (most recent call last):
        ...
        ValueError: max_row_bytes must be a whole number from 1 to 1099511627776, not 0
    """

    max_document_bytes: int = DEFAULT_MAX_DOCUMENT_BYTES
    max_row_bytes: int = DEFAULT_MAX_ROW_BYTES

    def __post_init__(self) -> None:
        """Refuse a limit that is not a whole number of bytes in range."""
        for name in ("max_document_bytes", "max_row_bytes"):
            value: object = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_LIMIT_BYTES:
                raise ValueError(f"{name} must be a whole number from 1 to {MAX_LIMIT_BYTES}, not {value!r}")
