"""Unified command-line interface for the new live demo programs.

``streamwise-live`` is additive: the static ``streamwise-server``, ``streamwise-client``,
``streamwise-experiment`` and ``streamwise-sim`` commands and scripts are unchanged.

Subcommands::

    streamwise-live server  ...   # live server with local control API
    streamwise-live web     ...   # browser dashboard (no WSL GUI required)
    streamwise-live run     ...   # server + 4 headless clients + dashboard
    streamwise-live rate 4        # send one rate command to a running live server
    streamwise-live status        # query live server or dashboard state
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from streamwise.abr import create_abr
from streamwise.live.control import (
    LiveControlError,
    fetch_state,
    send_rate,
    validate_rate,
)
from streamwise.live.dashboard import (
    ClientSource,
    DashboardConfig,
    parse_client_source,
    serve_dashboard,
)
from streamwise.live.server import add_server_arguments, run_live_server
from streamwise.live.window_layout import (
    WSLG_DECORATION_HEIGHT,
    WSLG_DECORATION_WIDTH,
    WindowSpec,
    display_size,
    is_wslg,
    left_half_layout,
    left_video_layout,
    place_windows,
)
from streamwise.server.catalog import CatalogError

log = logging.getLogger(__name__)

DEFAULT_CONTROL_URL = "http://127.0.0.1:9100"
DEFAULT_WEB_URL = "http://127.0.0.1:8000"
DEFAULT_CLIENTS: tuple[tuple[str, str, str], ...] = (
    ("throughput", "client1", "throughput"),
    ("bba", "client2", "buffer"),
    ("fixed", "client3", "fixed:3"),
    ("qlearning", "client4", "qlearning"),
)
ABR_ALIASES = {
    "bba": "buffer",
    "bba-0": "buffer",
    "q-learn": "qlearning",
    "q_learning": "qlearning",
    "ql": "qlearning",
}
ABR_SHORTCUTS = frozenset(
    {"throughput", "buffer", "bba", "bba-0", "fixed", "qlearning", "ql", "q-learn", "q_learning"}
)


def _normalize_abr(spec: str) -> str:
    """Accept short aliases such as ``bba`` and ``ql`` while preserving parameters."""
    name, sep, params = spec.partition(":")
    name = name.strip()
    if not name:
        raise ValueError("ABR name must not be empty")
    normalized = ABR_ALIASES.get(name.lower(), name)
    return f"{normalized}:{params}" if sep else normalized


def _preprocess_argv(argv: list[str]) -> list[str]:
    """Convenience shortcuts for the single-video demo.

    No args, a bare ABR name (``qlearning``, ``fixed:3``) or leading single-video
    options (``--mute``, ``--headless``) all mean ``single ...``; explicit
    subcommands and ``--help`` are left untouched.
    """
    if not argv:
        return ["single"]
    first = argv[0]
    base = first.split(":", 1)[0].strip().lower()
    if first not in ("-h", "--help") and (base in ABR_SHORTCUTS or first.startswith("-")):
        return ["single", *argv]
    return argv


def _client_arg(value: str) -> ClientSource:
    try:
        return parse_client_source(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_verbose(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")


def add_web_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--host", default="127.0.0.1", help="web bind address (default: %(default)s)"
    )
    parser.add_argument("--port", type=int, default=8000, help="web port (default: %(default)s)")
    parser.add_argument(
        "--control-url",
        default=DEFAULT_CONTROL_URL,
        help="live server control base URL (default: %(default)s)",
    )
    parser.add_argument(
        "--server-db",
        type=Path,
        default=None,
        help="live server SQLite log DB for measured throughput",
    )
    parser.add_argument(
        "--segment-count",
        type=int,
        default=None,
        help="total segments per client video (avoids treating the final segment as "
        "still downloading when clients have max_segments unset)",
    )
    parser.add_argument(
        "--client",
        type=_client_arg,
        action="append",
        default=[],
        metavar="LABEL=PATH",
        help="headless client SQLite DB to display (repeatable)",
    )
    parser.add_argument(
        "--single",
        action="store_true",
        help="single-video dashboard layout and wording",
    )
    _add_verbose(parser)


def _parse_video_coords(text: str, option: str, *, allow_single: bool = False) -> list[int]:
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if allow_single and len(parts) == 1:
        parts = parts * 4
    if len(parts) != 4:
        raise ValueError(f"{option} expects four comma-separated integers")
    try:
        values = [int(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"{option} expects four comma-separated integers") from exc
    if any(v < 0 for v in values):
        raise ValueError(f"{option} values must be non-negative")
    return values


def _parse_video_x(text: str) -> list[int]:
    return _parse_video_coords(text, "--video-x")


def _parse_video_y(text: str) -> list[int]:
    return _parse_video_coords(text, "--video-y", allow_single=True)


def add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--port", type=int, default=9000, help="TCP server port (default: 9000)")
    parser.add_argument(
        "--player",
        choices=("ffplay", "none"),
        default="ffplay",
        help="ffplay: four video windows + dashboard (default); none: headless clients",
    )
    parser.add_argument(
        "--video-width",
        type=int,
        default=None,
        help="visible ffplay frame width incl. WSLg decoration "
        "(default: auto 2x2 grid on the left 70%% of the screen)",
    )
    parser.add_argument(
        "--video-height",
        type=int,
        default=None,
        help="visible ffplay frame height incl. WSLg decoration (default: 16:9 derived from width)",
    )
    parser.add_argument(
        "--video-y",
        default=None,
        help="visible frame top: one value or four comma-separated values "
        "(default: auto 2x2 grid in the left 70%%)",
    )
    parser.add_argument(
        "--video-x",
        default=None,
        help="four comma-separated visible frame x positions "
        "(default: auto 2x2 grid in the left 70%%)",
    )
    parser.add_argument(
        "--mute",
        action="store_true",
        help="mute audio in all four video windows (default: audio on)",
    )
    parser.add_argument(
        "--web-host", default="127.0.0.1", help="dashboard bind address (default: %(default)s)"
    )
    parser.add_argument("--web-port", type=int, default=8000, help="dashboard port (default: 8000)")
    parser.add_argument(
        "--control-port", type=int, default=9100, help="control API port (default: 9100)"
    )
    parser.add_argument(
        "--initial-mbps", type=float, default=30.0, help="initial shared link rate (default: 30)"
    )
    parser.add_argument("--burst-kb", type=int, default=32, help="token bucket KiB (default: 32)")
    parser.add_argument("--media-dir", type=Path, default=Path("media"), help="media directory")
    parser.add_argument("--video", default="bbb", help="video name (default: bbb)")
    parser.add_argument(
        "--segments", type=int, default=None, help="stop each client after N segments"
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=None,
        help="runtime artifacts directory (default: logs/live-<timestamp>)",
    )
    parser.add_argument(
        "--keep-running",
        action="store_true",
        help="keep server/dashboard alive after clients finish until Ctrl-C",
    )
    parser.add_argument(
        "--ready-timeout", type=float, default=15.0, help="seconds to wait for subprocesses"
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="optional overall wall-clock limit in seconds for the client phase",
    )
    _add_verbose(parser)


def add_single_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "abr_name",
        nargs="?",
        metavar="ABR",
        help="ABR algorithm: throughput | bba | buffer | fixed:3 | qlearning (default: buffer)",
    )
    parser.add_argument(
        "--abr",
        default=None,
        help="ABR spec (same as positional ABR; positional wins if both are given)",
    )
    parser.add_argument("--port", type=int, default=9000, help="TCP server port (default: 9000)")
    parser.add_argument(
        "--player",
        choices=("ffplay", "none"),
        default="ffplay",
        help="ffplay: one video window on the left (default); none: headless client",
    )
    parser.add_argument(
        "--headless",
        "--no-video",
        dest="headless",
        action="store_true",
        help="shortcut for --player none",
    )
    parser.add_argument(
        "--mute",
        action="store_true",
        help="mute audio in ffplay mode (default: sound on for the single video)",
    )
    parser.add_argument(
        "--video-width",
        type=int,
        default=None,
        help="visible ffplay frame width incl. WSLg decoration "
        "(default: auto 16:9 on the left half)",
    )
    parser.add_argument(
        "--video-height",
        type=int,
        default=None,
        help="visible ffplay frame height incl. WSLg decoration (default: 16:9 from width)",
    )
    parser.add_argument(
        "--video-x", type=int, default=None, help="visible frame x position (default: left half)"
    )
    parser.add_argument(
        "--video-y", type=int, default=None, help="visible frame y position (default: centered)"
    )
    parser.add_argument(
        "--web-host", default="127.0.0.1", help="dashboard bind address (default: %(default)s)"
    )
    parser.add_argument("--web-port", type=int, default=8000, help="dashboard port (default: 8000)")
    parser.add_argument(
        "--control-port", type=int, default=9100, help="control API port (default: 9100)"
    )
    parser.add_argument(
        "--initial-mbps", type=float, default=8.0, help="initial link rate (default: 8)"
    )
    parser.add_argument("--burst-kb", type=int, default=32, help="token bucket KiB (default: 32)")
    parser.add_argument("--media-dir", type=Path, default=Path("media"), help="media directory")
    parser.add_argument("--video", default="bbb", help="video name (default: bbb)")
    parser.add_argument(
        "--segments", type=int, default=None, help="stop the client after N segments"
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=None,
        help="runtime artifacts directory (default: logs/live-single-<timestamp>)",
    )
    parser.add_argument(
        "--keep-running",
        action="store_true",
        help="keep server/dashboard alive after the client finishes until Ctrl-C",
    )
    parser.add_argument(
        "--ready-timeout", type=float, default=15.0, help="seconds to wait for subprocesses"
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="optional overall wall-clock limit in seconds for the client phase",
    )
    _add_verbose(parser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="streamwise-live",
        description="Live (runtime-controlled) StreamWise demo; static modes are unchanged.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "quick examples:\n"
            "  streamwise-live                     single video, BBA-0, video + dashboard\n"
            "  streamwise-live throughput          single video with throughput ABR\n"
            "  streamwise-live bba                 single video with BBA-0\n"
            "  streamwise-live fixed:3 --mute      single video with fixed 720p\n"
            "  streamwise-live qlearning           single video with Q-learning\n"
            "  streamwise-live single --headless   no video window (browser dashboard only)\n"
            "  streamwise-live run                 four-client shared-bottleneck demo"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    server = sub.add_parser("server", help="run the live server with a local control API")
    add_server_arguments(server)

    web = sub.add_parser("web", help="run the browser dashboard")
    add_web_arguments(web)

    run = sub.add_parser("run", help="run live server + 4 headless clients + dashboard")
    add_run_arguments(run)

    single = sub.add_parser(
        "single",
        help="single-video demo: left video, right dashboard, copes with bandwidth changes",
        description=(
            "Single-video bandwidth-change demo. Usage: 'streamwise-live single [ABR]' "
            "or just 'streamwise-live [ABR]' (e.g. streamwise-live qlearning)."
        ),
    )
    add_single_arguments(single)

    rate = sub.add_parser("rate", help="change the running live shared link rate")
    rate.add_argument("mbps", type=float, help="new rate in Mbit/s")
    rate.add_argument("--control-url", default=DEFAULT_CONTROL_URL, help="control base URL")
    rate.add_argument("--json", action="store_true", help="print full JSON response")
    _add_verbose(rate)

    status = sub.add_parser("status", help="query live control or dashboard state")
    status.add_argument("--control-url", default=DEFAULT_CONTROL_URL, help="control base URL")
    status.add_argument("--web-url", default=None, help="query dashboard state instead")
    status.add_argument("--json", action="store_true", help="print full JSON state")
    _add_verbose(status)
    return parser


def _print_error(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)


def command_web(args: argparse.Namespace) -> int:
    if args.segment_count is not None and args.segment_count <= 0:
        _print_error("--segment-count must be positive")
        return 2
    config = DashboardConfig(
        control_url=args.control_url,
        server_db=args.server_db,
        clients=tuple(args.client or ()),
        segment_count=args.segment_count,
        single=bool(args.single),
    )
    try:
        serve_dashboard(config, args.host, args.port)
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        _print_error(str(exc))
        return 1
    return 0


def command_rate(args: argparse.Namespace) -> int:
    try:
        rate = validate_rate(args.mbps)
        response = send_rate(args.control_url, rate)
    except ValueError as exc:
        _print_error(str(exc))
        return 2
    except LiveControlError as exc:
        _print_error(str(exc))
        return 1
    if args.json:
        print(json.dumps(response, indent=2))
    else:
        print(
            f"rate set to {response.get('configured_mbps', rate):.2f} Mbit/s "
            f"at t={response.get('elapsed_s', 0.0):.2f} s"
        )
    return 0


def command_status(args: argparse.Namespace) -> int:
    url = args.web_url or args.control_url
    try:
        state = fetch_state(url)
    except LiveControlError as exc:
        _print_error(str(exc))
        return 1
    if args.json:
        print(json.dumps(state, indent=2))
        return 0
    print(
        f"t={state.get('elapsed_s', 0.0):.1f}s  "
        f"configured={state.get('configured_mbps', 0.0):.2f} Mbit/s"
        + (
            f"  measured={state.get('measured_mbps', 0.0):.2f} Mbit/s"
            if "measured_mbps" in state
            else ""
        )
    )
    clients = state.get("clients") or {}
    for label in state.get("client_order") or list(clients):
        c = clients.get(label, {})
        print(
            f"  {label:<11} {c.get('status', '?'):<9} {c.get('playing', '—'):<7} "
            f"{float(c.get('bitrate_kbps') or 0) / 1000:5.2f} Mbit/s  "
            f"buf {float(c.get('buffer_s') or 0):5.1f}s  "
            f"stalls {int(c.get('stall_count') or 0)}" + ("  [STALL]" if c.get("stalled") else "")
        )
    return 0


def _stop_process(proc: subprocess.Popen[Any] | None, name: str) -> None:
    if proc is None or proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.send_signal(signal.SIGINT)
    try:
        proc.wait(timeout=3.0)
        return
    except subprocess.TimeoutExpired:
        pass
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.terminate()
    try:
        proc.wait(timeout=2.0)
        return
    except subprocess.TimeoutExpired:
        pass
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()
    with contextlib.suppress(Exception):
        proc.wait(timeout=2.0)
    log.warning("had to kill %s", name)


def _wait_for(predicate: Any, proc: subprocess.Popen[Any], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        with contextlib.suppress(Exception):
            if predicate():
                return True
        time.sleep(0.1)
    return False


def _manifest_segment_count(media_dir: Path, video: str) -> int | None:
    """Read the manifest segment count before clients start (for end-of-stream logic)."""
    try:
        data = json.loads((media_dir / video / "manifest.json").read_text(encoding="utf-8"))
        count = data.get("segment_count")
        if count is None and isinstance(data.get("segment_durations"), list):
            count = len(data["segment_durations"])
        if count is not None:
            count_int = int(count)
            if count_int > 0:
                return count_int
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def command_run(args: argparse.Namespace) -> int:
    video_x: list[int] = []
    video_y: list[int] = []
    video_width = video_height = 0
    content_w = content_h = 0
    try:
        validate_rate(args.initial_mbps)
        if args.initial_mbps <= 0:
            raise ValueError("--initial-mbps must be positive")
        if args.burst_kb <= 0:
            raise ValueError("--burst-kb must be positive")
        if args.segments is not None and args.segments <= 0:
            raise ValueError("--segments must be positive")
        if args.player == "ffplay":
            if not os.environ.get("DISPLAY"):
                raise ValueError(
                    "--player ffplay requires DISPLAY (WSLg); use --player none for headless"
                )
            if shutil.which("ffplay") is None:
                raise ValueError(
                    "ffplay not found on PATH; activate the streamwise environment "
                    "or use --player none"
                )
            if args.video_width is not None and args.video_width <= 0:
                raise ValueError("--video-width must be positive")
            if args.video_height is not None and args.video_height <= 0:
                raise ValueError("--video-height must be positive")
            screen_w, screen_h = display_size() or (2560, 1600)
            video_width, video_height, auto_x, auto_y = left_half_layout(
                screen_w,
                screen_h,
                frame_width=args.video_width,
                frame_height=args.video_height,
            )
            video_x = _parse_video_x(args.video_x) if args.video_x else auto_x
            video_y = _parse_video_y(args.video_y) if args.video_y else auto_y
            if is_wslg():
                content_w = video_width - WSLG_DECORATION_WIDTH
                content_h = video_height - WSLG_DECORATION_HEIGHT
            else:
                content_w, content_h = video_width, video_height
            if content_w < 200 or content_h < 120:
                raise ValueError("video frame too small; increase --video-width/--video-height")
    except ValueError as exc:
        _print_error(str(exc))
        return 2

    log_dir = args.log_dir or Path("logs") / f"live-{time.strftime('%Y%m%d-%H%M%S')}"
    log_dir.mkdir(parents=True, exist_ok=True)
    server_db = log_dir / "server.db"
    control_url = f"http://127.0.0.1:{args.control_port}"
    web_url = f"http://127.0.0.1:{args.web_port}"

    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"

    server_cmd = [
        sys.executable,
        "-m",
        "streamwise.live",
        "server",
        "--host",
        "127.0.0.1",
        "--port",
        str(args.port),
        "--media-dir",
        str(args.media_dir),
        "--log-db",
        str(server_db),
        "--initial-mbps",
        str(args.initial_mbps),
        "--burst-kb",
        str(args.burst_kb),
        "--control-host",
        "127.0.0.1",
        "--control-port",
        str(args.control_port),
    ]
    if args.verbose:
        server_cmd.append("--verbose")
    clients = [(key, name, abr, log_dir / f"client-{key}.db") for key, name, abr in DEFAULT_CLIENTS]

    server_log = (log_dir / "server.log").open("w", encoding="utf-8")
    web_log = (log_dir / "web.log").open("w", encoding="utf-8")
    server_proc: subprocess.Popen[Any] | None = None
    web_proc: subprocess.Popen[Any] | None = None
    client_procs: dict[str, subprocess.Popen[Any]] = {}
    client_logs: list[Any] = []
    layout_stop = threading.Event()
    layout_thread: threading.Thread | None = None
    layout_log: Any = None
    stop_requested = False

    def on_signal(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    old_int = signal.getsignal(signal.SIGINT)
    old_term = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    code = 0
    try:
        print(f"logs: {log_dir}")
        server_proc = subprocess.Popen(
            server_cmd,
            stdout=server_log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        if not _wait_for(
            lambda: fetch_state(control_url, timeout=0.4), server_proc, args.ready_timeout
        ):
            _print_error(f"live server did not become ready; see {log_dir / 'server.log'}")
            return 1

        web_cmd = [
            sys.executable,
            "-m",
            "streamwise.live",
            "web",
            "--host",
            args.web_host,
            "--port",
            str(args.web_port),
            "--control-url",
            control_url,
            "--server-db",
            str(server_db),
        ]
        for key, _name, _abr, db_path in clients:
            web_cmd += ["--client", f"{key}={db_path}"]
        segment_count = _manifest_segment_count(args.media_dir, args.video)
        if segment_count is not None:
            web_cmd += ["--segment-count", str(segment_count)]
        if args.verbose:
            web_cmd.append("--verbose")
        web_proc = subprocess.Popen(
            web_cmd,
            stdout=web_log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        if not _wait_for(lambda: fetch_state(web_url, timeout=0.5), web_proc, args.ready_timeout):
            _print_error(f"dashboard did not become ready; see {log_dir / 'web.log'}")
            return 1

        for idx, (key, name, abr, db_path) in enumerate(clients):
            cmd = [
                sys.executable,
                "-m",
                "streamwise.client",
                "--port",
                str(args.port),
                "--name",
                name,
                "--abr",
                abr,
                "--log-db",
                str(db_path),
            ]
            client_env = env
            if args.player == "ffplay":
                x, y = video_x[idx], video_y[idx]
                cmd += [
                    "--player",
                    "ffplay",
                    "--window-pos",
                    f"{x},{y}",
                    "--window-size",
                    f"{content_w}x{content_h}",
                ]
                if args.mute:
                    cmd.append("--mute")
                client_env = dict(env)
                client_env["SDL_VIDEO_WINDOW_POS"] = f"{x},{y}"
                client_env["SDL_VIDEO_CENTERED"] = "0"
            else:
                cmd += ["--player", "none"]
            if args.video != "bbb":
                cmd += ["--video", args.video]
            if args.segments is not None:
                cmd += ["--segments", str(args.segments)]
            client_log = (log_dir / f"client-{key}.log").open("w", encoding="utf-8")
            client_logs.append(client_log)
            client_procs[key] = subprocess.Popen(
                cmd,
                stdout=client_log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=client_env,
            )

        if args.player == "ffplay":
            layout_log = (log_dir / "layout.log").open("w", encoding="utf-8")
            specs = [
                WindowSpec(
                    f"StreamWise - {name}",
                    video_x[i],
                    video_y[i],
                    video_width,
                    video_height,
                )
                for i, (_key, name, _abr, _db_path) in enumerate(clients)
            ]

            def report_layout(message: str) -> None:
                with contextlib.suppress(Exception):
                    layout_log.write(message + "\n")
                    layout_log.flush()

            layout_thread = threading.Thread(
                target=place_windows,
                args=(specs,),
                kwargs={"stop_event": layout_stop, "report": report_layout, "watch": True},
                name="streamwise-live-layout",
                daemon=True,
            )
            layout_thread.start()
            print(
                "video: 4 ffplay windows on the left 70% of the screen "
                "(throughput, bba, fixed, qlearning)"
            )
        else:
            print("clients: throughput, bba, fixed, qlearning (headless)")

        print(f"dashboard: {web_url}  (control: {control_url})")
        if args.player == "ffplay":
            print("browser: open the dashboard and snap it to the right 30% of the screen")
        print("drag the slider in the browser; press Ctrl-C to stop")

        started = time.monotonic()
        while True:
            if stop_requested:
                break
            if args.timeout is not None and time.monotonic() - started > args.timeout:
                print("timeout reached; stopping")
                break
            if server_proc.poll() is not None:
                _print_error("live server exited unexpectedly")
                code = 1
                break
            if web_proc.poll() is not None:
                _print_error("dashboard exited unexpectedly")
                code = 1
                break
            if all(p.poll() is not None for p in client_procs.values()) and not args.keep_running:
                break
            time.sleep(0.2)

        if all(p.poll() == 0 for p in client_procs.values()):
            print("all four clients completed")
        elif any(p.poll() not in (None, 0) for p in client_procs.values()):
            code = 1
            for key, proc in client_procs.items():
                if proc.poll() not in (None, 0):
                    _print_error(f"client {key} exited with {proc.returncode}")
        if stop_requested:
            print("interrupted; stopping all processes")
        return code
    finally:
        layout_stop.set()
        if layout_thread is not None:
            layout_thread.join(timeout=1.0)
        if layout_log is not None:
            with contextlib.suppress(Exception):
                layout_log.close()
        for key, proc in client_procs.items():
            _stop_process(proc, f"client {key}")
        _stop_process(web_proc, "dashboard")
        _stop_process(server_proc, "live server")
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)
        with contextlib.suppress(Exception):
            server_log.close()
        with contextlib.suppress(Exception):
            web_log.close()
        for handle in client_logs:
            with contextlib.suppress(Exception):
                handle.close()
        print(f"logs: {log_dir}")


def command_single(args: argparse.Namespace) -> int:
    try:
        raw_abr = args.abr_name or args.abr or "buffer"
        args.abr = _normalize_abr(raw_abr)
    except ValueError as exc:
        _print_error(str(exc))
        return 2
    if args.headless:
        args.player = "none"
    video_x = video_y = 0
    video_width = video_height = 0
    content_w = content_h = 0
    abr_label = args.abr.split(":", 1)[0].strip() or "single"
    try:
        validate_rate(args.initial_mbps)
        if args.initial_mbps <= 0:
            raise ValueError("--initial-mbps must be positive")
        if args.initial_mbps > 12.0:
            raise ValueError("--initial-mbps for the single-video demo must be <= 12 Mbit/s")
        if args.burst_kb <= 0:
            raise ValueError("--burst-kb must be positive")
        if args.segments is not None and args.segments <= 0:
            raise ValueError("--segments must be positive")
        try:
            create_abr(args.abr)
        except (ValueError, OSError) as exc:
            raise ValueError(f"invalid --abr: {exc}") from exc
        if args.player == "ffplay":
            if not os.environ.get("DISPLAY"):
                raise ValueError(
                    "--player ffplay requires DISPLAY (WSLg); use --player none for headless"
                )
            if shutil.which("ffplay") is None:
                raise ValueError(
                    "ffplay not found on PATH; activate the streamwise environment "
                    "or use --player none"
                )
            for name, value in (
                ("--video-width", args.video_width),
                ("--video-height", args.video_height),
            ):
                if value is not None and value <= 0:
                    raise ValueError(f"{name} must be positive")
            for name, value in (("--video-x", args.video_x), ("--video-y", args.video_y)):
                if value is not None and value < 0:
                    raise ValueError(f"{name} must be non-negative")
            screen_w, screen_h = display_size() or (2560, 1600)
            video_width, video_height, auto_x, auto_y = left_video_layout(
                screen_w,
                screen_h,
                frame_width=args.video_width,
                frame_height=args.video_height,
            )
            video_x = args.video_x if args.video_x is not None else auto_x
            video_y = args.video_y if args.video_y is not None else auto_y
            if is_wslg():
                content_w = video_width - WSLG_DECORATION_WIDTH
                content_h = video_height - WSLG_DECORATION_HEIGHT
            else:
                content_w, content_h = video_width, video_height
            if content_w < 200 or content_h < 120:
                raise ValueError("video frame too small; increase --video-width/--video-height")
    except ValueError as exc:
        _print_error(str(exc))
        return 2

    log_dir = args.log_dir or Path("logs") / f"live-single-{time.strftime('%Y%m%d-%H%M%S')}"
    log_dir.mkdir(parents=True, exist_ok=True)
    server_db = log_dir / "server.db"
    client_db = log_dir / f"client-{abr_label}.db"
    control_url = f"http://127.0.0.1:{args.control_port}"
    web_url = f"http://127.0.0.1:{args.web_port}"

    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"

    server_cmd = [
        sys.executable,
        "-m",
        "streamwise.live",
        "server",
        "--host",
        "127.0.0.1",
        "--port",
        str(args.port),
        "--media-dir",
        str(args.media_dir),
        "--log-db",
        str(server_db),
        "--initial-mbps",
        str(args.initial_mbps),
        "--burst-kb",
        str(args.burst_kb),
        "--control-host",
        "127.0.0.1",
        "--control-port",
        str(args.control_port),
    ]
    if args.verbose:
        server_cmd.append("--verbose")

    server_log = (log_dir / "server.log").open("w", encoding="utf-8")
    web_log = (log_dir / "web.log").open("w", encoding="utf-8")
    client_log: Any = None
    server_proc: subprocess.Popen[Any] | None = None
    web_proc: subprocess.Popen[Any] | None = None
    client_proc: subprocess.Popen[Any] | None = None
    layout_stop = threading.Event()
    layout_thread: threading.Thread | None = None
    layout_log: Any = None
    stop_requested = False

    def on_signal(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    old_int = signal.getsignal(signal.SIGINT)
    old_term = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    code = 0
    try:
        print(f"logs: {log_dir}")
        server_proc = subprocess.Popen(
            server_cmd,
            stdout=server_log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        if not _wait_for(
            lambda: fetch_state(control_url, timeout=0.4), server_proc, args.ready_timeout
        ):
            _print_error(f"live server did not become ready; see {log_dir / 'server.log'}")
            return 1

        web_cmd = [
            sys.executable,
            "-m",
            "streamwise.live",
            "web",
            "--host",
            args.web_host,
            "--port",
            str(args.web_port),
            "--control-url",
            control_url,
            "--server-db",
            str(server_db),
            "--client",
            f"{abr_label}={client_db}",
            "--single",
        ]
        segment_count = _manifest_segment_count(args.media_dir, args.video)
        if segment_count is not None:
            web_cmd += ["--segment-count", str(segment_count)]
        if args.verbose:
            web_cmd.append("--verbose")
        web_proc = subprocess.Popen(
            web_cmd,
            stdout=web_log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        if not _wait_for(lambda: fetch_state(web_url, timeout=0.5), web_proc, args.ready_timeout):
            _print_error(f"dashboard did not become ready; see {log_dir / 'web.log'}")
            return 1

        cmd = [
            sys.executable,
            "-m",
            "streamwise.client",
            "--port",
            str(args.port),
            "--name",
            "single",
            "--abr",
            args.abr,
            "--log-db",
            str(client_db),
        ]
        client_env = env
        if args.player == "ffplay":
            cmd += [
                "--player",
                "ffplay",
                "--window-pos",
                f"{video_x},{video_y}",
                "--window-size",
                f"{content_w}x{content_h}",
            ]
            if args.mute:
                cmd.append("--mute")
            client_env = dict(env)
            client_env["SDL_VIDEO_WINDOW_POS"] = f"{video_x},{video_y}"
            client_env["SDL_VIDEO_CENTERED"] = "0"
        else:
            cmd += ["--player", "none"]
        if args.video != "bbb":
            cmd += ["--video", args.video]
        if args.segments is not None:
            cmd += ["--segments", str(args.segments)]
        client_log = (log_dir / "client-single.log").open("w", encoding="utf-8")
        client_proc = subprocess.Popen(
            cmd,
            stdout=client_log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=client_env,
        )

        if args.player == "ffplay":
            layout_log = (log_dir / "layout.log").open("w", encoding="utf-8")

            def report_layout(message: str) -> None:
                with contextlib.suppress(Exception):
                    layout_log.write(message + "\n")
                    layout_log.flush()

            single_specs = [
                WindowSpec("StreamWise - single", video_x, video_y, video_width, video_height)
            ]
            layout_thread = threading.Thread(
                target=place_windows,
                args=(single_specs,),
                kwargs={"stop_event": layout_stop, "report": report_layout, "watch": True},
                name="streamwise-live-single-layout",
                daemon=True,
            )
            layout_thread.start()
            print(f"video: 1 ffplay window on the left half (ABR: {args.abr})")
        else:
            print(f"client: headless (ABR: {args.abr})")

        print(f"dashboard: {web_url}  (control: {control_url})")
        if args.player == "ffplay":
            print("browser: open the dashboard and snap it to the right half of the screen")
        print("drag the slider in the browser; press Ctrl-C to stop")

        started = time.monotonic()
        while True:
            if stop_requested:
                break
            if args.timeout is not None and time.monotonic() - started > args.timeout:
                print("timeout reached; stopping")
                break
            if server_proc.poll() is not None:
                _print_error("live server exited unexpectedly")
                code = 1
                break
            if web_proc.poll() is not None:
                _print_error("dashboard exited unexpectedly")
                code = 1
                break
            if client_proc.poll() is not None and not args.keep_running:
                break
            time.sleep(0.2)

        if client_proc.poll() == 0:
            print(f"client completed (ABR: {args.abr})")
        elif client_proc.poll() not in (None, 0):
            code = 1
            _print_error(f"client exited with {client_proc.returncode}")
        if stop_requested:
            print("interrupted; stopping all processes")
        return code
    finally:
        layout_stop.set()
        if layout_thread is not None:
            layout_thread.join(timeout=1.0)
        if layout_log is not None:
            with contextlib.suppress(Exception):
                layout_log.close()
        _stop_process(client_proc, "single client")
        _stop_process(web_proc, "dashboard")
        _stop_process(server_proc, "live server")
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)
        with contextlib.suppress(Exception):
            server_log.close()
        with contextlib.suppress(Exception):
            web_log.close()
        if client_log is not None:
            with contextlib.suppress(Exception):
                client_log.close()
        print(f"logs: {log_dir}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(_preprocess_argv(raw_argv))
    verbose = bool(getattr(args, "verbose", False))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    try:
        if args.command == "server":
            try:
                asyncio.run(run_live_server(args))
            except KeyboardInterrupt:
                return 0
            except (CatalogError, OSError, ValueError) as exc:
                _print_error(str(exc))
                return 1
            return 0
        if args.command == "web":
            return command_web(args)
        if args.command == "run":
            return command_run(args)
        if args.command == "single":
            return command_single(args)
        if args.command == "rate":
            return command_rate(args)
        if args.command == "status":
            return command_status(args)
    except LiveControlError as exc:
        _print_error(str(exc))
        return 1
    except (CatalogError, OSError, ValueError) as exc:
        _print_error(str(exc))
        return 1
    parser.error(f"unknown command {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
