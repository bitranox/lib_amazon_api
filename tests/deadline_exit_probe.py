"""Run in a fresh interpreter by test_deadline: a call times out, then the process should end at once.

Usage: ``python -m deadline_exit_probe``. The timed-out call leaves its worker sleeping for a
minute; the process prints ``timed-out`` and the file the library was imported from (so the
caller can tell it ran the tree under test), then returns from the module. How long the process
takes to exit after that is what the caller measures.
"""

from __future__ import annotations

import time
from concurrent.futures import TimeoutError as FutureTimeoutError

import lib_amazon_api
from lib_amazon_api.adapters.deadline import call_with_deadline

try:
    call_with_deadline(lambda: time.sleep(60), timeout=0.2)
except FutureTimeoutError:
    print("timed-out", lib_amazon_api.__file__)
