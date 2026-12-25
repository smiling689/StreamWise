#!/usr/bin/env python3
"""Live StreamWise demo dashboard.

Shows, in one window:

  * the configured bandwidth trace and the measured aggregate throughput;
  * the bitrate/resolution requested by each ABR client over time;
  * the resolution currently being played by each client (or STALL).

The dashboard reads the SQLite logs written by ``scripts/demo_enhanced.sh``.
It needs an interactive matplotlib backend (TkAgg is preferred under WSLg).
If none is available it writes a PNG frame instead, so the script still works.
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import re
import sqlite3
import sys
import time
from pathlib import Path

import matplotlib
from matplotlib import font_manager

# Pick an interactive backend before importing pyplot.
_PYPLOT = None
_BACKEND = "Agg"
for _candidate in ("TkAgg", "QtAgg", "WXAgg"):
    try:
        matplotlib.use(_candidate, force=True)
        sys.modules.pop("matplotlib.pyplot", None)
        import matplotlib.pyplot as _plt

        _PYPLOT = _plt
        _BACKEND = _candidate
        break
    except Exception:
        sys.modules.pop("matplotlib.pyplot", None)

if _PYPLOT is None:
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as _plt

    _PYPLOT = _plt

plt = _PYPLOT
from matplotlib.animation import FuncAnimation

# Prefer the poster font when it is installed.
if "TeX Gyre Heros" in {f.name for f in font_manager.fontManager.ttflist}:
    plt.rcParams["font.family"] = "TeX Gyre Heros"
else:
    plt.rcParams["font.family"] = "DejaVu Sans"
plt.rcParams["axes.unicode_minus"] = False

INK = "#1C2832"
NAVY = "#102A3A"
TEAL = "#0E7C76"
AMBER = "#B5791E"
BLUE = "#2E6FBE"
ORANGE = "#D96F2B"
GREEN = "#1C9A76"
GRAY = "#7F8D9B"
GRID = "#D0DAE1"
MUTED = "#5B6873"
TINT = "#E7F1F0"
BG = "#EEF2F4"

CLIENT_COLORS = {
    "throughput": BLUE,
    "bba": ORANGE,
    "fixed": GRAY,
    "qlearning": GREEN,
}

LADDER = {
    0: ("240p", 400),
    1: ("360p", 800),
    2: ("480p", 1200),
    3: ("720p", 2500),
    4: ("1080p", 5000),
    5: ("1080p", 8000),
}


def parse_client(value: str) -> tuple[str, Path]:
    """Parse ``label:path`` from the command line."""
    if ":" not in value:
        raise argparse.ArgumentTypeError("expected label:/path/to/client.db")
    label, path = value.split(":", 1)
    return label, Path(path).expanduser()


def read_trace(path: Path) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2:
            pairs.append((float(parts[0]), float(parts[1])))
    return sorted(pairs)


def trace_at(trace: list[tuple[float, float]], t: float) -> float:
    if not trace:
        return 0.0
    rate = trace[0][1]
    for ts, value in trace:
        if t >= ts:
            rate = value
        else:
            break
    return rate


def configured_series(
    trace: list[tuple[float, float]], now_t: float
) -> tuple[list[float], list[float], list[float], list[float]]:
    """Return full schedule and elapsed-only step series."""
    if not trace:
        return [0.0, max(now_t, 60.0)], [0.0, 0.0], [0.0, now_t], [0.0, 0.0]

    end_t = max(now_t, trace[-1][0] + 10.0, 60.0)

    full_x = [0.0]
    full_y = [trace[0][1]]
    for ts, value in trace:
        if ts <= 0:
            full_y[0] = value
        else:
            full_x.append(ts)
            full_y.append(value)
    full_x.append(end_t)
    full_y.append(full_y[-1])

    now_x = [0.0]
    now_y = [trace_at(trace, 0.0)]
    for ts, value in trace:
        if 0 < ts <= now_t:
            now_x.append(ts)
            now_y.append(value)
    now_x.append(max(now_t, 0.001))
    now_y.append(trace_at(trace, now_t))
    return full_x, full_y, now_x, now_y


def infer_start_ts(server_log: Path) -> float:
    """Use the 'listening on ...' line as t=0 for the bandwidth trace."""
    pattern = re.compile(
        r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}).*listening on"
    )
    try:
        for line in server_log.read_text(encoding="utf-8", errors="ignore").splitlines():
            match = pattern.match(line)
            if match:
                stamp = dt.datetime.strptime(
                    match.group(1), "%Y-%m-%d %H:%M:%S,%f"
                ).timestamp()
                return stamp
    except OSError:
        pass
    return time.time()


def ro_connect(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.5)
        con.row_factory = sqlite3.Row
        con.execute("pragma busy_timeout=500")
        return con
    except sqlite3.Error:
        return None


def table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in con.execute(f"pragma table_info({table})")}
    except sqlite3.Error:
        return set()


def measured_series(
    server_db: Path, start_ts: float, now_t: float
) -> tuple[list[float], list[float]]:
    """Aggregate bytes sent by all clients into 1-second Mbps bins."""
    con = ro_connect(server_db)
    if con is None:
        return [], []
    cols = table_columns(con, "transmissions")
    if not {"start_time", "bytes"} <= cols:
        con.close()
        return [], []

    end_col = "end_time" if "end_time" in cols else None
    tput_col = "throughput_bps" if "throughput_bps" in cols else None
    status_col = "status" if "status" in cols else None

    query_cols = ["start_time", "bytes"]
    if end_col:
        query_cols.append(end_col)
    if tput_col:
        query_cols.append(tput_col)
    if status_col:
        query_cols.append(status_col)

    bins: dict[int, float] = {}
    try:
        rows = con.execute(
            f"select {', '.join(query_cols)} from transmissions"
        ).fetchall()
    except sqlite3.Error:
        con.close()
        return [], []

    for row in rows:
        if status_col and row[status_col] not in (None, "ok"):
            continue
        try:
            start = float(row["start_time"])
            byte_count = float(row["bytes"])
            end = float(row[end_col]) if end_col and row[end_col] else start
            if end <= start:
                if tput_col and row[tput_col]:
                    end = start + byte_count * 8.0 / float(row[tput_col])
                else:
                    end = start + 0.001
            if end <= start:
                continue
            for sec in range(math.floor(start), math.ceil(end) + 1):
                overlap = min(end, sec + 1.0) - max(start, float(sec))
                if overlap <= 0:
                    continue
                share = overlap / (end - start)
                bins[sec] = bins.get(sec, 0.0) + byte_count * 8.0 * share / 1e6
        except (TypeError, ValueError):
            continue
    con.close()

    xs, ys = [], []
    for sec in sorted(bins):
        x = sec + 0.5 - start_ts
        if 0 <= x <= now_t:
            xs.append(x)
            ys.append(bins[sec])
    return xs, ys


def client_snapshot(
    label: str, db_path: Path, start_ts: float, now_t: float
) -> dict:
    con = ro_connect(db_path)
    base = {
        "label": label,
        "color": CLIENT_COLORS.get(label, TEAL),
        "history": [],
        "playing": "—",
        "bitrate": "—",
        "level": "—",
        "buffer": "—",
        "stall_count": 0,
        "active_stall": False,
    }
    if con is None:
        return base

    tables = {
        row[0]
        for row in con.execute(
            "select name from sqlite_master where type='table'"
        )
    }
    session_cols = table_columns(con, "sessions") if "sessions" in tables else set()
    seg_cols = table_columns(con, "segments") if "segments" in tables else set()
    stall_cols = table_columns(con, "stalls") if "stalls" in tables else set()

    now_abs = start_ts + now_t
    started_at = start_ts
    startup = 0.0
    stall_count = 0
    # Client segment/stall timestamps are monotonic values relative to an
    # origin reset just after connect + manifest fetch.  On loopback that
    # origin is within a few milliseconds of sessions.started_at, so use
    # started_at as the absolute reference.
    if "sessions" in tables:
        try:
            row = con.execute("select * from sessions limit 1").fetchone()
            if row:
                if "started_at" in session_cols and row["started_at"]:
                    started_at = float(row["started_at"])
                if "startup_delay_s" in session_cols and row["startup_delay_s"]:
                    startup = float(row["startup_delay_s"])
                if "stall_count" in session_cols and row["stall_count"]:
                    stall_count = int(row["stall_count"])
        except sqlite3.Error:
            pass
    base["stall_count"] = stall_count

    stall_rows = []
    if "stalls" in tables and {"seq", "start_t", "end_t"} <= stall_cols:
        try:
            stall_rows = [dict(r) for r in con.execute("select * from stalls")]
        except sqlite3.Error:
            stall_rows = []
    now_client = now_abs - started_at
    base["active_stall"] = any(
        float(r["start_t"]) <= now_client <= float(r["end_t"]) for r in stall_rows
    )
    stall_end = {int(r["seq"]): float(r["end_t"]) for r in stall_rows}

    segments = []
    if "segments" in tables:
        try:
            segments = [dict(r) for r in con.execute("select * from segments")]
        except sqlite3.Error:
            segments = []

    t_col = "request_t" if "request_t" in seg_cols else (
        "done_t" if "done_t" in seg_cols else None
    )
    if t_col:
        for row in segments:
            try:
                t = started_at + float(row[t_col]) - start_ts
                kbps = float(row.get("bitrate_kbps") or 0)
                if t < -5 or not kbps:
                    continue
                base["history"].append((t, kbps))
            except (TypeError, ValueError):
                continue
        base["history"].sort()

    # Reconstruct the segment currently being played.  Both playback and stall
    # timestamps are relative to the same client origin (~= started_at).
    play_starts: dict[int, float] = {}
    for row in segments:
        try:
            seq = int(row["seq"])
        except (TypeError, ValueError, KeyError):
            continue
        if seq == 0:
            play_starts[seq] = startup
        else:
            previous_end = play_starts.get(seq - 1, startup + 5 * (seq - 1)) + 5
            play_starts[seq] = max(previous_end, stall_end.get(seq, previous_end))

    playing_seq = None
    for seq, start in sorted(play_starts.items()):
        if start <= now_client < start + 5:
            playing_seq = seq
            break
    if playing_seq is None and play_starts:
        playing_seq = max(play_starts)

    by_seq = {}
    for row in segments:
        try:
            by_seq[int(row["seq"])] = row
        except (TypeError, ValueError, KeyError):
            continue

    if base["active_stall"]:
        base["playing"] = "STALL"
    elif playing_seq is not None and playing_seq in by_seq:
        row = by_seq[playing_seq]
        level = row.get("level")
        try:
            level_int = int(level)
        except (TypeError, ValueError):
            level_int = -1
        resolution, nominal = LADDER.get(level_int, ("?", 0))
        kbps = float(row.get("bitrate_kbps") or nominal)
        base["level"] = str(level_int) if level_int >= 0 else "—"
        base["playing"] = resolution
        base["bitrate"] = f"{kbps / 1000:.1f}" if kbps else "—"
        if "buffer_after_s" in row and row["buffer_after_s"] is not None:
            base["buffer"] = f"{float(row['buffer_after_s']):.1f}s"

    con.close()
    return base


def place_window(fig, x: int, y: int, width: int, height: int) -> None:
    manager = plt.get_current_fig_manager()
    window = getattr(manager, "window", None)
    geometry = f"{width}x{height}+{x}+{y}"
    try:
        if window is not None and hasattr(window, "wm_geometry"):
            window.wm_geometry(geometry)
        elif window is not None and hasattr(window, "setGeometry"):
            window.setGeometry(x, y, width, height)
    except Exception:
        pass


def style_axes(ax) -> None:
    ax.set_facecolor("white")
    ax.grid(True, color=GRID, linewidth=0.7, alpha=0.9)
    ax.set_axisbelow(True)
    for spine in ax.spines.values():
        spine.set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=10)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--server-db", type=Path, required=True)
    parser.add_argument("--server-log", type=Path, required=True)
    parser.add_argument(
        "--client",
        type=parse_client,
        action="append",
        required=True,
        help="label:/path/to/client.db, e.g. qlearning:logs/demo/client-qlearning.db",
    )
    parser.add_argument("--refresh-ms", type=int, default=1000)
    parser.add_argument("--x", type=int, default=20)
    parser.add_argument("--y", type=int, default=430)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=880)
    parser.add_argument("--frame-dir", type=Path, default=None)
    args = parser.parse_args()

    trace = read_trace(args.trace)
    start_ts = infer_start_ts(args.server_log)

    fig = plt.figure(figsize=(args.width / 120, args.height / 120), facecolor=BG)
    try:
        plt.get_current_fig_manager().set_window_title("StreamWise - live demo dashboard")
    except Exception:
        pass
    gs = fig.add_gridspec(
        2,
        2,
        height_ratios=[1.2, 1.0],
        width_ratios=[1.45, 1.0],
        hspace=0.30,
        wspace=0.22,
        left=0.065,
        right=0.985,
        top=0.93,
        bottom=0.07,
    )
    ax_bw = fig.add_subplot(gs[0, :])
    ax_hist = fig.add_subplot(gs[1, 0])
    ax_status = fig.add_subplot(gs[1, 1])
    fig.suptitle(
        "StreamWise — live demo dashboard",
        fontsize=20,
        fontweight="bold",
        color=NAVY,
        y=0.975,
    )
    place_window(fig, args.x, args.y, args.width, args.height)

    frame_dir = args.frame_dir
    if frame_dir:
        frame_dir.mkdir(parents=True, exist_ok=True)

    def update(_frame: int):
        now_t = max(0.0, time.time() - start_ts)
        configured = trace_at(trace, now_t)

        # ---- bandwidth panel ------------------------------------------------
        ax_bw.clear()
        style_axes(ax_bw)
        full_x, full_y, now_x, now_y = configured_series(trace, now_t)
        ax_bw.step(
            full_x,
            full_y,
            where="post",
            color=GRAY,
            linewidth=1.6,
            linestyle="--",
            alpha=0.75,
            label="configured trace (full)",
        )
        ax_bw.step(
            now_x,
            now_y,
            where="post",
            color=TEAL,
            linewidth=3.2,
            label="configured so far",
        )
        m_x, m_y = measured_series(args.server_db, start_ts, now_t)
        measured = m_y[-1] if m_y else 0.0
        if m_x:
            ax_bw.plot(
                m_x,
                m_y,
                color=ORANGE,
                linewidth=1.8,
                marker="o",
                markersize=3,
                label="measured aggregate",
            )
        ax_bw.axvline(now_t, color=NAVY, linewidth=1.2, linestyle=":")
        ax_bw.set_xlim(0, max(now_t + 5, (trace[-1][0] + 10) if trace else 60))
        ax_bw.set_ylim(0, max(32.0, max((r for _, r in trace), default=30.0) + 3.0))
        ax_bw.set_xlabel("time since server start (s)", color=MUTED, fontsize=11)
        ax_bw.set_ylabel("bandwidth (Mbit/s)", color=MUTED, fontsize=11)
        ax_bw.set_title("Shared link: configured vs. measured", fontsize=14, color=NAVY, loc="left")
        ax_bw.legend(loc="upper right", fontsize=9, ncol=3, frameon=False)
        ax_bw.text(
            0.012,
            0.94,
            f"now: configured {configured:.1f} Mb/s  |  measured ≈ {measured:.1f} Mb/s",
            transform=ax_bw.transAxes,
            fontsize=12,
            color=NAVY,
            bbox=dict(boxstyle="round,pad=0.35", facecolor=TINT, edgecolor=GRID),
            va="top",
        )

        # ---- ABR decision history -------------------------------------------
        ax_hist.clear()
        style_axes(ax_hist)
        snapshots = []
        for label, db in args.client:
            snapshot = client_snapshot(label, db, start_ts, now_t)
            snapshots.append(snapshot)
            history = snapshot["history"]
            if history:
                xs = [t for t, _ in history]
                ys = [kbps for _, kbps in history]
                ax_hist.step(
                    xs,
                    ys,
                    where="post",
                    color=snapshot["color"],
                    linewidth=2.0,
                    label=label,
                )
                ax_hist.plot(
                    [xs[-1]],
                    [ys[-1]],
                    marker="o",
                    color=snapshot["color"],
                    markersize=6,
                )
        ax_hist.set_xlim(0, max(now_t + 5, 60))
        ax_hist.set_ylim(0, 8800)
        ax_hist.set_yticks([400, 1200, 2500, 5000, 8000])
        ax_hist.set_yticklabels(
            ["240p\n400k", "480p\n1.2M", "720p\n2.5M", "1080p\n5M", "1080p\n8M"],
            fontsize=9,
        )
        ax_hist.set_xlabel("time since server start (s)", color=MUTED, fontsize=11)
        ax_hist.set_title("ABR decisions (requested bitrate)", fontsize=14, color=NAVY, loc="left")
        ax_hist.legend(loc="upper left", fontsize=9, ncol=2, frameon=False)

        # ---- Current playback status ---------------------------------------
        ax_status.clear()
        ax_status.axis("off")
        cell_text = []
        for snapshot in snapshots:
            flag = " "
            if snapshot["active_stall"]:
                flag = "!"
            cell_text.append(
                [
                    flag + snapshot["label"],
                    snapshot["level"],
                    snapshot["playing"],
                    snapshot["bitrate"],
                    snapshot["buffer"],
                    str(snapshot["stall_count"]),
                ]
            )
        table = ax_status.table(
            cellText=cell_text,
            colLabels=["ABR", "Lvl", "Playing", "Mb/s", "Buf", "Stalls"],
            cellLoc="left",
            colLoc="left",
            loc="upper center",
            colWidths=[0.27, 0.10, 0.20, 0.15, 0.14, 0.14],
        )
        table.auto_set_font_size(False)
        table.set_fontsize(11)
        table.scale(1, 1.9)
        for (row, col), cell in table.get_celld().items():
            cell.set_edgecolor(GRID)
            if row == 0:
                cell.set_facecolor(NAVY)
                cell.set_text_props(color="white", fontweight="bold")
            elif col == 0:
                label = cell_text[row - 1][0].lstrip("! ")
                color = CLIENT_COLORS.get(label, TEAL)
                cell.set_facecolor(color)
                cell.set_text_props(color="white", fontweight="bold")
            else:
                cell.set_facecolor("white" if row % 2 else TINT)
                cell.set_text_props(color=INK)
        ax_status.set_title("Current playback", fontsize=14, color=NAVY, loc="left", pad=14)
        ax_status.text(
            0.01,
            0.03,
            "Playing = segment currently on screen; bitrate plot = latest nominal requests.\n"
            "'!' marks an active stall.",
            transform=ax_status.transAxes,
            fontsize=9.5,
            color=MUTED,
            va="bottom",
        )

        if frame_dir:
            fig.savefig(frame_dir / "dashboard.png", dpi=120)
        return []

    anim = FuncAnimation(  # noqa: F841 - keep the animation alive until plt.show()
        fig,
        update,
        interval=args.refresh_ms,
        cache_frame_data=False,
        blit=False,
    )
    if _BACKEND == "Agg":
        print(
            f"No interactive matplotlib backend; writing frames to {frame_dir or './'}",
            file=sys.stderr,
        )
    plt.show()


if __name__ == "__main__":
    main()
