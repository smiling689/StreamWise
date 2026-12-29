"""Live token bucket and shaper factory for runtime bandwidth control.

Only the dynamic live demo uses this module; the static token bucket in
:mod:`streamwise.server.shaping` remains untouched.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math

from streamwise.live.trace import LiveBandwidthTrace

log = logging.getLogger(__name__)


class LiveTokenBucket:
    """A shared token bucket whose fill trace can change at runtime.

    On a rate change the bucket is notified, so a sender waiting for tokens recomputes its
    remaining sleep under the new rate instead of sleeping for the old estimate.
    """

    def __init__(
        self,
        trace: LiveBandwidthTrace,
        burst_bytes: int,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        if burst_bytes <= 0:
            raise ValueError("burst_bytes must be positive")
        self._trace = trace
        self._burst = float(burst_bytes)
        self._tokens = float(burst_bytes)
        self._last = trace.elapsed()
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()
        self._loop = loop or asyncio.get_running_loop()

    @property
    def trace(self) -> LiveBandwidthTrace:
        return self._trace

    @property
    def burst_bytes(self) -> int:
        return int(self._burst)

    def notify(self) -> None:
        """Wake waiting senders after a rate change (safe from another thread)."""
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._wake.set)

    def _refill(self, now_elapsed: float) -> None:
        if now_elapsed > self._last:
            gained = self._trace.bytes_between(self._last, now_elapsed)
            self._tokens = min(self._burst, self._tokens + gained)
            self._last = now_elapsed

    async def consume(self, nbytes: int) -> None:
        async with self._lock:
            remaining = float(nbytes)
            while remaining > 0:
                take = min(remaining, self._burst)
                now = self._trace.elapsed()
                self._refill(now)
                if self._tokens + 1e-9 >= take:
                    self._tokens -= take
                    remaining -= take
                    continue

                deficit = take - self._tokens
                version = self._trace.version
                delay = self._trace.time_to_send(now, deficit)
                self._wake.clear()
                if self._trace.version != version:
                    # A rate change raced with clearing the event; recompute immediately.
                    continue
                if math.isinf(delay):
                    # Zero link rate: sleep until a rate change wakes the bucket.
                    await self._wake.wait()
                else:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._wake.wait(), timeout=max(0.0, delay))


class LiveShaperFactory:
    """Create shapers for the live server.

    Live demos use one shared bottleneck link (``global``); every connection and client
    receives the same bucket.  The static server's ``ShaperFactory`` owns connection/client
    scopes and is not changed by this module.
    """

    def __init__(
        self,
        trace: LiveBandwidthTrace,
        burst_bytes: int,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self._trace = trace
        self._loop = loop or asyncio.get_running_loop()
        self._bucket = LiveTokenBucket(trace, burst_bytes, loop=self._loop)

    @property
    def trace(self) -> LiveBandwidthTrace:
        return self._trace

    @property
    def bucket(self) -> LiveTokenBucket:
        return self._bucket

    def for_connection(self) -> LiveTokenBucket:
        return self._bucket

    def for_client(self, client_name: str, connection_shaper: LiveTokenBucket) -> LiveTokenBucket:
        del client_name
        return connection_shaper

    def set_rate(self, mbps: float) -> float:
        """Append a rate change now and wake any senders sleeping on the old rate."""
        at = self._trace.set_rate(mbps)
        self._bucket.notify()
        return at
