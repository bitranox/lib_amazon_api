"""The per-call deadline gives control back on time and never holds the process open afterwards."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path

import pytest

from lib_amazon_api.adapters.deadline import call_with_deadline

_SRC = Path(__file__).resolve().parent.parent / "src"


@pytest.mark.os_agnostic
def test_a_call_past_its_deadline_gives_control_back_on_time() -> None:
    started = time.monotonic()

    with pytest.raises(FutureTimeoutError):
        call_with_deadline(lambda: time.sleep(5), timeout=0.2)

    assert time.monotonic() - started < 2


@pytest.mark.os_agnostic
def test_an_exception_of_the_work_reaches_the_caller() -> None:
    def fail() -> None:
        raise LookupError("from the worker")

    with pytest.raises(LookupError, match="from the worker"):
        call_with_deadline(fail, timeout=1.0)


@pytest.mark.os_agnostic
def test_a_worker_left_behind_by_a_timeout_does_not_hold_the_process_open() -> None:
    """The child's timed-out call leaves a worker sleeping for a minute; the child must still end at once."""
    # The child imports the tree under test, not whatever copy the venv's install points at.
    tree = os.pathsep.join([str(_SRC), os.environ.get("PYTHONPATH", "")])

    done = subprocess.run(
        [sys.executable, "-m", "deadline_exit_probe"],
        cwd=Path(__file__).parent,
        env={**os.environ, "PYTHONPATH": tree},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    marker, _, library = done.stdout.strip().partition(" ")
    assert marker == "timed-out"
    assert Path(library).resolve().is_relative_to(_SRC.resolve())
