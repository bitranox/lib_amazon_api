"""Run in a fresh interpreter by test_runtime: is Amazon's English date form read under a German locale?

Switches the time locale to German, then prints one line: the abbreviated month name strftime
writes for October in that locale (so the caller can tell the switch took), and the ISO form of
``Mon Oct 28 18:49:32 UTC 2019`` read through ``AmazonDatetime``. Prints ``NO-GERMAN-LOCALE``
when the machine has none of the German locales tried. A fresh interpreter, because the locale
is process-wide state that would leak into every other test.
"""

from __future__ import annotations

import locale
from datetime import datetime

from pydantic import TypeAdapter

from lib_amazon_api.apis._runtime import AmazonDatetime

# POSIX names first, then the names Windows takes (a BCP 47 tag, then the long form).
_GERMAN = ("de_AT.UTF-8", "de_AT.utf8", "de_DE.UTF-8", "de_DE.utf8", "de-AT", "German_Austria.1252")


def _switch_to_german() -> bool:
    for name in _GERMAN:
        try:
            locale.setlocale(locale.LC_TIME, name)
        except locale.Error:
            continue
        return True
    return False


def main() -> None:
    """Print the month name and the parsed instant, or NO-GERMAN-LOCALE."""
    if not _switch_to_german():
        print("NO-GERMAN-LOCALE")
        return
    month = datetime(2019, 10, 28).strftime("%b")
    moment = TypeAdapter(AmazonDatetime).validate_python("Mon Oct 28 18:49:32 UTC 2019")
    print(month, moment.isoformat())


if __name__ == "__main__":
    main()
