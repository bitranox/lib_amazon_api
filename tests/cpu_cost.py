"""Measure how much CPU time a piece of work costs per unit, for tests that check how cost grows.

A wall-clock ratio swings with whatever else runs on the host: under a load average of about 72
on 16 cores, a decompression check meant to read about 8 read 34.7 and 20.6. This thread's CPU
time does not count the time other processes take, so a ratio of two readings stays put. The
work must run in the calling thread (CPU time of other threads is not counted).

Windows counts thread time in ticks of 15.625 ms (measured with Python 3.14), so each reading
repeats the work until it spans at least :data:`CPU_SECONDS_PER_READING`: 16 ticks, so one tick
moves a reading by at most about 6 percent.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["CPU_SECONDS_PER_READING", "cpu_seconds_per_unit", "growth_ratio"]

#: The least CPU time of the calling thread one reading spans.
CPU_SECONDS_PER_READING = 0.25


def cpu_seconds_per_unit(work: Callable[[], object], units: int) -> float:
    """Return the calling thread's CPU time per unit of ``work``, repeating it until a reading is long enough.

    Args:
        work: Runs once over ``units`` units (bytes, items) in the calling thread.
        units: How many units one run handles.

    Returns:
        CPU seconds per unit.
    """
    runs = 0
    start = time.thread_time()
    while (elapsed := time.thread_time() - start) < CPU_SECONDS_PER_READING:
        work()
        runs += 1
    return elapsed / (runs * units)


def growth_ratio(small: Callable[[], object], small_units: int, large: Callable[[], object], large_units: int, *, readings: int = 3) -> float:
    """Return how many times more CPU time per unit the large work costs than the small one.

    Each size is read ``readings`` times, the two in turn, and the lowest reading of each counts:
    a reading can only be raised by interference, never lowered. Work whose cost grows with its
    size gives about 1; work that grows with the square of its size gives about the size ratio.

    Args:
        small: The work on the small input.
        small_units: The units ``small`` handles.
        large: The work on the large input.
        large_units: The units ``large`` handles.
        readings: Readings per size.

    Returns:
        The large work's lowest cost per unit divided by the small work's.
    """
    small_costs: list[float] = []
    large_costs: list[float] = []
    for _ in range(readings):
        small_costs.append(cpu_seconds_per_unit(small, small_units))
        large_costs.append(cpu_seconds_per_unit(large, large_units))
    return min(large_costs) / min(small_costs)
