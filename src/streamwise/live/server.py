"""New live server program: runtime-adjustable shared bandwidth for demos.

The static ``streamwise-server`` and its trace/token-bucket code stay untouched.  This
program composes the existing protocol, catalog, request handling and transmission log
with the new :class:`~streamwise.live.shaper.LiveShaperFactory` and exposes a local
control API.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
from dataclasses import replace
from pathlib import Path

from streamwise.common.crypto import load_psk
from streamwise.live.control import RateController, start_control_server, validate_rate
from streamwise.live.shaper import LiveShaperFactory
from streamwise.live.trace import LiveBandwidthTrace
from streamwise.server.app import ServerConfig, StreamServer
from streamwise.server.catalog import MediaCatalog
from streamwise.server.shaping import ShapingConfig
from streamwise.server.txlog import TransmissionLog

log = logging.getLogger(__name__)


def add_server_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default="0.0.0.0", help="TCP bind address (default: %(default)s)")
    parser.add_argument("--port", type=int, default=9000, help="TCP port (default: %(default)s)")
    parser.add_argument("--media-dir", type=Path, default=Path("media"), help="segmented videos")
    parser.add_argument(
        "--log-db", type=Path, default=Path("logs/live/server.db"), help="SQLite transmission log"
    )
    parser.add_argument(
        "--initial-mbps", type=float, default=30.0, help="initial shared link rate (default: 30)"
    )
    parser.add_argument(
        "--burst-kb", type=int, default=32, help="token bucket size in KiB (default: %(default)s)"
    )
    parser.add_argument(
        "--control-host",
        default="127.0.0.1",
        help="control API bind address (default: %(default)s)",
    )
    parser.add_argument(
        "--control-port", type=int, default=9100, help="control API port (default: %(default)s)"
    )
    parser.add_argument(
        "--encryption",
        choices=["off", "optional", "required"],
        default="optional",
        help="AES-256-GCM mode (default: %(default)s)",
    )
    parser.add_argument("--psk-file", type=Path, help="pre-shared key file for encryption")
    parser.add_argument(
        "--delay-ms", type=float, default=0.0, help="emulated RTT added to every request"
    )
    parser.add_argument(
        "--reset-after-s",
        type=float,
        help="fault injection: abort every connection this many seconds after it opens",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")


class LiveStreamServer(StreamServer):
    """The existing request-handling server with the new live shaper injected."""

    def __init__(
        self,
        config: ServerConfig,
        catalog: MediaCatalog,
        txlog: TransmissionLog,
        shapers: LiveShaperFactory,
    ) -> None:
        # Let the static base constructor build the unchanged chunking/handler machinery
        # without constructing a static trace bucket, then inject the live factory.
        static_config = replace(
            config,
            shaping=ShapingConfig(
                trace=None,
                scope="global",
                burst_bytes=config.shaping.burst_bytes,
            ),
        )
        super().__init__(static_config, catalog, txlog)
        self._shapers = shapers  # type: ignore[assignment]


def build_server_config(args: argparse.Namespace) -> ServerConfig:
    if args.initial_mbps <= 0:
        raise ValueError("--initial-mbps must be positive")
    validate_rate(args.initial_mbps)
    if args.burst_kb <= 0:
        raise ValueError("--burst-kb must be positive")
    psk = load_psk(args.psk_file) if args.psk_file else None
    return ServerConfig(
        host=args.host,
        port=args.port,
        shaping=ShapingConfig(trace=None, scope="global", burst_bytes=args.burst_kb * 1024),
        encryption=args.encryption,
        psk=psk,
        delay_s=args.delay_ms / 1000,
        reset_after_s=args.reset_after_s,
    )


async def run_live_server(args: argparse.Namespace) -> None:
    """Run the live server until SIGINT/SIGTERM (or task cancellation)."""
    live_config = build_server_config(args)
    catalog = MediaCatalog.load(args.media_dir)
    txlog = TransmissionLog(args.log_db)
    try:
        trace = LiveBandwidthTrace(args.initial_mbps)
        loop = asyncio.get_running_loop()
        shapers = LiveShaperFactory(trace, live_config.shaping.burst_bytes, loop=loop)
        controller = RateController(trace, shapers)
        server = LiveStreamServer(live_config, catalog, txlog, shapers)
        control = start_control_server(controller, args.control_host, args.control_port)
        stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        try:
            await server.start()
            log.info(
                "live server: initial rate %.2f Mbit/s, control API %s",
                args.initial_mbps,
                control.url,
            )
            await stop.wait()
            log.info("live server shutting down (%d active connections)", server.active_connections)
        finally:
            for sig in (signal.SIGINT, signal.SIGTERM):
                with contextlib.suppress(NotImplementedError):
                    loop.remove_signal_handler(sig)
            await server.close()
            control.close()
    finally:
        txlog.close()
