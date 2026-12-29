"""Browser dashboard for the live demo (no WSL GUI needed)."""

from __future__ import annotations

import contextlib
import json
import logging
import math
import sqlite3
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from streamwise.live.control import (
    MAX_REQUEST_BODY,
    LiveControlError,
    RunningHTTPServer,
    fetch_state,
    send_rate,
    validate_rate,
)

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_SEGMENT_S = 5.0


@dataclass(frozen=True, slots=True)
class ClientSource:
    label: str
    db_path: Path


@dataclass(frozen=True, slots=True)
class DashboardConfig:
    control_url: str
    server_db: Path | None
    clients: tuple[ClientSource, ...] = ()
    segment_count: int | None = None
    single: bool = False


def parse_client_source(value: str) -> ClientSource:
    """Parse ``label=path`` (or legacy ``label:path``) into a ClientSource."""
    sep = "=" if "=" in value else ":"
    if sep not in value:
        raise ValueError("client must be LABEL=PATH")
    label, raw_path = value.split(sep, 1)
    label = label.strip()
    if not label or not raw_path.strip():
        raise ValueError("client must be LABEL=PATH with non-empty parts")
    return ClientSource(label, Path(raw_path).expanduser())


def _connect_ro(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.5)
        con.row_factory = sqlite3.Row
        con.execute("pragma busy_timeout=500")
        return con
    except sqlite3.Error:
        return None


def _table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(row[1]) for row in con.execute(f"pragma table_info({table})")}
    except sqlite3.Error:
        return set()


def _tables(con: sqlite3.Connection) -> set[str]:
    try:
        return {
            str(row[0]) for row in con.execute("select name from sqlite_master where type='table'")
        }
    except sqlite3.Error:
        return set()


def measured_series(server_db: Path | None, started_at: float) -> list[dict[str, float]]:
    """Aggregate server bytes into 1-second bins, relative to server start."""
    if server_db is None:
        return []
    con = _connect_ro(server_db)
    if con is None:
        return []
    try:
        if "transmissions" not in _tables(con):
            return []
        cols = _table_columns(con, "transmissions")
        if not {"start_time", "end_time", "bytes"} <= cols:
            return []
        status_col = ", status" if "status" in cols else ""
        rows = con.execute(
            f"select start_time, end_time, bytes{status_col} from transmissions"
        ).fetchall()
        bins: dict[int, float] = {}
        for row in rows:
            if "status" in cols and row["status"] not in (None, "ok"):
                continue
            try:
                start = float(row["start_time"])
                end = float(row["end_time"])
                byte_count = float(row["bytes"])
            except (TypeError, ValueError):
                continue
            if end <= start or byte_count <= 0:
                continue
            first_sec = math.floor(start)
            last_sec = math.ceil(end)
            for sec in range(first_sec, last_sec + 1):
                overlap = min(end, sec + 1.0) - max(start, float(sec))
                if overlap <= 0:
                    continue
                share = overlap / (end - start)
                bins[sec] = bins.get(sec, 0.0) + byte_count * 8.0 * share / 1e6
        result = []
        for sec in sorted(bins):
            t = sec + 0.5 - started_at
            if t < -0.5:
                continue
            result.append({"t": round(max(0.0, t), 3), "mbps": round(bins[sec], 3)})
        return result
    except sqlite3.Error:
        return []
    finally:
        con.close()


def _segment_records(segments: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    by_seq: dict[int, dict[str, Any]] = {}
    for row in segments:
        with contextlib.suppress(TypeError, ValueError):
            by_seq[int(row["seq"])] = row
    return by_seq


def client_snapshot(
    label: str,
    db_path: Path,
    server_started_at: float,
    server_elapsed: float,
    default_segment_count: int | None = None,
) -> dict[str, Any]:
    base: dict[str, Any] = {
        "label": label,
        "client_name": label,
        "abr": "",
        "status": "waiting",
        "level": None,
        "resolution": "—",
        "playing": "—",
        "bitrate_kbps": 0.0,
        "buffer_s": 0.0,
        "stall_count": 0,
        "stalled": False,
        "history": [],
        "downloaded": [],
        "playing_seq": None,
        "next_seq": None,
        "next_level": None,
        "next_resolution": None,
        "next_bitrate_kbps": None,
        "server_session_id": None,
    }
    con = _connect_ro(db_path)
    if con is None:
        return base
    try:
        tables = _tables(con)
        if "sessions" not in tables:
            return base
        session_row = con.execute("select * from sessions limit 1").fetchone()
        if session_row is None:
            return base
        session = dict(session_row)
        started_at = float(session.get("started_at") or server_started_at)
        origin_offset = started_at - server_started_at
        now_client = server_elapsed - origin_offset
        base["client_name"] = str(session.get("client_name") or label)
        base["server_session_id"] = session.get("server_session_id")
        base["abr"] = str(session.get("abr") or "")
        base["status"] = str(session.get("status") or "running")
        startup = float(session.get("startup_delay_s") or 0.0)

        planned = 0
        with contextlib.suppress(Exception):
            cfg = json.loads(session.get("config") or "{}")
            if isinstance(cfg, dict) and cfg.get("max_segments"):
                planned = int(cfg["max_segments"])
        if planned <= 0 and default_segment_count:
            planned = int(default_segment_count)

        segments: list[dict[str, Any]] = []
        seg_cols = _table_columns(con, "segments") if "segments" in tables else set()
        if {"seq", "bitrate_kbps"} <= seg_cols:
            segments = [dict(r) for r in con.execute("select * from segments")]
        stalls: list[dict[str, Any]] = []
        stall_cols = _table_columns(con, "stalls") if "stalls" in tables else set()
        if {"seq", "start_t", "end_t"} <= stall_cols:
            stalls = [dict(r) for r in con.execute("select * from stalls")]

        history: list[list[float]] = []
        for row in segments:
            try:
                request_t = float(row.get("request_t") or 0.0)
                kbps = float(row.get("bitrate_kbps") or 0.0)
            except (TypeError, ValueError):
                continue
            if kbps > 0:
                history.append([round(max(0.0, origin_offset + request_t), 3), kbps])
        history.sort()
        base["history"] = history

        by_seq = _segment_records(segments)
        downloaded: list[dict[str, Any]] = []
        for seq in sorted(by_seq):
            seg_row = by_seq[seq]
            try:
                downloaded.append(
                    {
                        "seq": seq,
                        "level": int(seg_row.get("level") or 0),
                        "resolution": str(seg_row.get("resolution") or ""),
                        "bitrate_kbps": float(seg_row.get("bitrate_kbps") or 0.0),
                        "done_t": round(origin_offset + float(seg_row.get("done_t") or 0.0), 3),
                    }
                )
            except (TypeError, ValueError):
                continue
        base["downloaded"] = downloaded
        next_seq: int | None = None
        if base["status"] == "running":
            last_seq = max(by_seq) if by_seq else -1
            if planned <= 0 or last_seq + 1 < planned:
                next_seq = last_seq + 1
        base["next_seq"] = next_seq
        stall_ends = {
            int(r["seq"]): float(r["end_t"])
            for r in stalls
            if r.get("seq") is not None and r.get("end_t") is not None
        }
        play_starts: dict[int, float] = {}
        for seq in sorted(by_seq):
            if seq == 0:
                start = startup
            else:
                prev = play_starts.get(seq - 1, startup + DEFAULT_SEGMENT_S * (seq - 1))
                natural = prev + DEFAULT_SEGMENT_S
                start = max(natural, stall_ends.get(seq, natural))
            play_starts[seq] = start

        row_active_stall = any(
            float(r["start_t"]) <= now_client < float(r["end_t"])
            for r in stalls
            if r.get("start_t") is not None and r.get("end_t") is not None
        )
        playing_seq: int | None = None
        for seq, start in sorted(play_starts.items()):
            if start <= now_client < start + DEFAULT_SEGMENT_S:
                playing_seq = seq
                break
        # An in-progress stall is not written to the client's ``stalls`` table until it
        # ends (static client logging is unchanged).  Detect it from the playback timeline
        # and count it immediately, so the dashboard increments as soon as playback stalls.
        inferred_active_stall = False
        if (
            playing_seq is None
            and not row_active_stall
            and base["status"] == "running"
            and play_starts
            and now_client >= startup
        ):
            last_seq = max(play_starts)
            last_end = play_starts[last_seq] + DEFAULT_SEGMENT_S
            expects_more = planned <= 0 or last_seq < planned - 1
            if now_client >= last_end and expects_more:
                inferred_active_stall = True
        active_stall = row_active_stall or inferred_active_stall
        base["stalled"] = active_stall
        base["playing_seq"] = playing_seq if not active_stall else None
        # A stall row exists only after the stall ends; count an inferred live stall right
        # away, and do not double-count a row that is itself still active.
        completed_or_recorded = len(stalls) if stalls else int(session.get("stall_count") or 0)
        base["stall_count"] = completed_or_recorded + (
            1 if inferred_active_stall and not row_active_stall else 0
        )

        target_seq = playing_seq
        if target_seq is None:
            ordered_seqs = sorted(by_seq)
            if ordered_seqs:
                target_seq = ordered_seqs[-1]
        row = by_seq.get(target_seq) if target_seq is not None else None
        if row is not None:
            with contextlib.suppress(TypeError, ValueError):
                base["level"] = int(row["level"])
            base["resolution"] = str(row.get("resolution") or "—")
            with contextlib.suppress(TypeError, ValueError):
                base["bitrate_kbps"] = float(row.get("bitrate_kbps") or 0.0)

        if active_stall:
            base["playing"] = "STALL"
        elif now_client >= startup and playing_seq is not None and row is not None:
            base["playing"] = str(row.get("resolution") or "—")
        elif not history:
            base["playing"] = "connecting"
        elif now_client < startup:
            base["playing"] = "buffering"
        else:
            base["playing"] = "—"

        # Live buffer estimate.  The client SQLite log only stores the buffer right after
        # each segment finishes downloading (``buffer_after_s``); while no new segment
        # arrives, playback keeps draining it.  Start from the newest logged value and
        # subtract the time spent playing since that arrival (0 during an active stall).
        if by_seq:
            latest_row = by_seq[max(by_seq)]
            with contextlib.suppress(TypeError, ValueError):
                buffer_after = float(latest_row.get("buffer_after_s") or 0.0)
                done_t = float(latest_row.get("done_t") or 0.0)
                if active_stall:
                    live_buffer = 0.0
                elif now_client < startup:
                    live_buffer = buffer_after
                else:
                    drained_for = max(0.0, now_client - max(done_t, startup))
                    live_buffer = max(0.0, buffer_after - drained_for)
                base["buffer_s"] = round(live_buffer, 2)
        return base
    except sqlite3.Error:
        return base
    finally:
        con.close()


def apply_in_flight(
    snapshot: dict[str, Any], in_flight: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Attach the selected quality of a currently transmitting segment, when known."""
    session_id = snapshot.get("server_session_id")
    if not session_id or snapshot.get("status") != "running":
        return snapshot
    info = in_flight.get(str(session_id))
    if not isinstance(info, dict) or info.get("seq") is None:
        return snapshot
    try:
        snapshot["next_seq"] = int(info["seq"])
    except (TypeError, ValueError):
        return snapshot
    with contextlib.suppress(TypeError, ValueError):
        if info.get("level") is not None:
            snapshot["next_level"] = int(info["level"])
    if info.get("resolution") is not None:
        snapshot["next_resolution"] = str(info["resolution"])
    with contextlib.suppress(TypeError, ValueError):
        if info.get("bitrate_kbps") is not None:
            snapshot["next_bitrate_kbps"] = float(info["bitrate_kbps"])
    return snapshot


def build_state(config: DashboardConfig) -> dict[str, Any]:
    control_state = fetch_state(config.control_url, timeout=1.5)
    started_at = float(control_state.get("started_at", time.time()))
    elapsed = float(control_state.get("elapsed_s", 0.0))
    series = measured_series(config.server_db, started_at)
    measured = series[-1]["mbps"] if series else 0.0
    in_flight = control_state.get("in_flight") or {}
    clients = {
        source.label: apply_in_flight(
            client_snapshot(
                source.label,
                source.db_path,
                started_at,
                elapsed,
                config.segment_count,
            ),
            in_flight,
        )
        for source in config.clients
    }
    return {
        **control_state,
        "measured_mbps": measured,
        "measured_series": series,
        "clients": clients,
        "client_order": [source.label for source in config.clients],
        "single": config.single,
    }


class DashboardHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], config: DashboardConfig) -> None:
        self.config = config
        super().__init__(address, _DashboardHandler)


class _DashboardHandler(BaseHTTPRequestHandler):
    server_version = "StreamWiseLiveWeb/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _send(self, status: int, content_type: str, body: bytes, cache: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if not cache else "public, max-age=60")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)

    def _serve_static(self, name: str, content_type: str) -> None:
        path = STATIC_DIR / name
        try:
            body = path.read_bytes()
        except OSError:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
            return
        self._send(HTTPStatus.OK, content_type, body)

    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        path = urlsplit(self.path).path
        server = cast(DashboardHTTPServer, self.server)
        if path == "/api/v1/state":
            try:
                state = build_state(server.config)
            except LiveControlError as exc:
                self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, **state})
            return
        if path == "/api/v1/health":
            try:
                fetch_state(server.config.control_url, timeout=0.8)
            except LiveControlError as exc:
                self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True})
            return
        if path in ("/", "/index.html"):
            self._serve_static("index.html", "text/html; charset=utf-8")
            return
        if path == "/app.js":
            self._serve_static("app.js", "text/javascript; charset=utf-8")
            return
        if path == "/style.css":
            self._serve_static("style.css", "text/css; charset=utf-8")
            return
        if path == "/favicon.ico":
            self._send(HTTPStatus.NO_CONTENT, "image/x-icon", b"")
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server naming
        path = urlsplit(self.path).path
        server = cast(DashboardHTTPServer, self.server)
        if path != "/api/v1/rate":
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_REQUEST_BODY:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid body size"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid JSON"})
            return
        if not isinstance(body, dict) or "mbps" not in body:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'expected {"mbps": <number>}'}
            )
            return
        try:
            rate = validate_rate(body["mbps"])
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        try:
            response = send_rate(server.config.control_url, rate, timeout=1.5)
        except LiveControlError as exc:
            self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(exc)})
            return
        self._send_json(HTTPStatus.OK, response)


def start_dashboard_server(
    config: DashboardConfig, host: str = "127.0.0.1", port: int = 8000
) -> RunningHTTPServer:
    httpd = DashboardHTTPServer((host, port), config)
    actual_host, actual_port = httpd.server_address[:2]
    thread = threading.Thread(
        target=httpd.serve_forever,
        kwargs={"poll_interval": 0.2},
        name="streamwise-live-web",
        daemon=True,
    )
    thread.start()
    log.info("live dashboard listening on http://%s:%d", actual_host, actual_port)
    return RunningHTTPServer(httpd, thread, str(actual_host), int(actual_port))


def serve_dashboard(config: DashboardConfig, host: str = "127.0.0.1", port: int = 8000) -> None:
    """Blocking dashboard server used by ``streamwise-live web``."""
    httpd = DashboardHTTPServer((host, port), config)
    host_actual, port_actual = httpd.server_address[:2]
    log.info("live dashboard listening on http://%s:%d", host_actual, port_actual)
    try:
        httpd.serve_forever(poll_interval=0.3)
    finally:
        httpd.server_close()


__all__ = [
    "ClientSource",
    "DashboardConfig",
    "DashboardHTTPServer",
    "apply_in_flight",
    "build_state",
    "client_snapshot",
    "measured_series",
    "parse_client_source",
    "serve_dashboard",
    "start_dashboard_server",
]
