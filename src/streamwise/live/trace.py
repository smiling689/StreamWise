"""Runtime-mutable, piecewise-constant bandwidth trace.

This module belongs to the separate dynamic (live demo) stack.  Static traces in
:mod:`streamwise.server.shaping` are untouched; :class:`LiveBandwidthTrace` implements the
same read-only methods so a :class:`~streamwise.server.shaping.TokenBucket` or
:class:`~streamwise.live.shaper.LiveTokenBucket` can consume it.
"""

from __future__ import annotations

import bisect
import math
import time
from collections.abc import Callable

from streamwise.server.shaping import MBPS


class LiveBandwidthTrace:
    """A bandwidth trace whose current rate can be changed while the server runs.

    Rate changes are appended at the current elapsed time (or an explicit ``at`` time that
    must not be in the past), so the already-elapsed history and any tokens accumulated under
    the old rate are never rewritten.
    """

    def __init__(
        self,
        initial_mbps: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        start: float | None = None,
        started_at: float | None = None,
    ) -> None:
        rate = _validate_rate(initial_mbps)
        self._clock = clock
        self._start = clock() if start is None else float(start)
        self._started_at = time.time() if started_at is None else float(started_at)
        self._times: list[float] = [0.0]
        self._rates_bps: list[float] = [rate * MBPS]
        self._mbps: list[float] = [rate]
        self._version = 0

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    @property
    def start(self) -> float:
        return self._start

    @property
    def started_at(self) -> float:
        """Wall-clock Unix time when the trace clock started (for dashboards)."""
        return self._started_at

    @property
    def version(self) -> int:
        return self._version

    @property
    def times(self) -> tuple[float, ...]:
        return tuple(self._times)

    @property
    def rates_bps(self) -> tuple[float, ...]:
        return tuple(self._rates_bps)

    @property
    def end_time(self) -> float:
        return self._times[-1]

    def elapsed(self) -> float:
        """Seconds since the trace clock started."""
        return max(0.0, self._clock() - self._start)

    def current_mbps(self) -> float:
        return self._mbps[-1]

    def history(self) -> list[tuple[float, float]]:
        """All rate changes as ``(elapsed_s, mbps)`` pairs."""
        return list(zip(self._times, self._mbps, strict=True))

    def set_rate(self, mbps: float, *, at: float | None = None) -> float:
        """Change the rate now (or at a future/equal ``at`` time); return the event time.

        A change cannot be inserted before the latest breakpoint.  A change at the exact last
        breakpoint replaces it, which is useful when two updates arrive in the same tick.
        """
        rate = _validate_rate(mbps)
        t = self.elapsed() if at is None else float(at)
        if not math.isfinite(t) or t < 0:
            raise ValueError("rate-change time must be finite and non-negative")
        last_t = self._times[-1]
        if t < last_t - 1e-9:
            raise ValueError(
                f"cannot change rate in the past (requested {t:.6f}s, last change {last_t:.6f}s)"
            )
        if t <= last_t + 1e-9:
            self._rates_bps[-1] = rate * MBPS
            self._mbps[-1] = rate
            self._version += 1
            return last_t
        self._times.append(t)
        self._rates_bps.append(rate * MBPS)
        self._mbps.append(rate)
        self._version += 1
        return t

    def rate_at(self, t: float) -> float:
        times = self._times
        i = max(0, bisect.bisect_right(times, t) - 1)
        return self._rates_bps[i]

    def bytes_between(self, t0: float, t1: float) -> float:
        """Bytes the link can carry in ``[t0, t1]`` under the current breakpoint list."""
        if t1 <= t0:
            return 0.0
        times = tuple(self._times)
        rates = tuple(self._rates_bps)
        total = 0.0
        i = max(0, bisect.bisect_right(times, t0) - 1)
        t = t0
        while t < t1:
            end = times[i + 1] if i + 1 < len(times) else math.inf
            seg_end = min(end, t1)
            total += rates[i] / 8.0 * (seg_end - t)
            t = seg_end
            i += 1
        return total

    def time_to_send(self, t0: float, nbytes: float) -> float:
        """Smallest ``dt`` such that ``bytes_between(t0, t0 + dt) >= nbytes``."""
        if nbytes <= 0:
            return 0.0
        times = tuple(self._times)
        rates = tuple(self._rates_bps)
        remaining = nbytes
        i = max(0, bisect.bisect_right(times, t0) - 1)
        t = t0
        while True:
            rate = rates[i] / 8.0
            end = times[i + 1] if i + 1 < len(times) else math.inf
            if rate <= 0:
                if math.isinf(end):
                    return math.inf
                t = end
                i += 1
                continue
            capacity = rate * (end - t)
            if capacity >= remaining:
                return t + remaining / rate - t0
            remaining -= capacity
            t = end
            i += 1


def _validate_rate(mbps: float) -> float:
    try:
        rate = float(mbps)
    except (TypeError, ValueError) as exc:
        raise ValueError("rate must be a finite non-negative number (Mbit/s)") from exc
    if not math.isfinite(rate) or rate < 0:
        raise ValueError("rate must be a finite non-negative number (Mbit/s)")
    return rate
