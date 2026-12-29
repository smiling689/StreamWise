from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from streamwise.abr import create_abr
from streamwise.client.clientlog import ClientLog, SegmentRecord
from streamwise.client.session import ClientConfig, StreamingSession
from streamwise.live.control import (
    RateController,
    fetch_state,
    send_rate,
    start_control_server,
)
from streamwise.live.dashboard import (
    ClientSource,
    DashboardConfig,
    apply_in_flight,
    client_snapshot,
    measured_series,
    start_dashboard_server,
)
from streamwise.live.launcher import (
    _normalize_abr,
    _parse_video_x,
    _parse_video_y,
    _preprocess_argv,
    build_parser,
)
from streamwise.live.server import LiveStreamServer
from streamwise.live.shaper import LiveShaperFactory, LiveTokenBucket
from streamwise.live.trace import LiveBandwidthTrace
from streamwise.live.window_layout import (
    WindowSpec,
    left_half_layout,
    left_video_layout,
    place_windows,
)
from streamwise.server.app import ServerConfig
from streamwise.server.catalog import MediaCatalog
from streamwise.server.shaping import MBPS, BandwidthTrace, ShapingConfig
from streamwise.server.txlog import TransmissionLog


def test_live_run_parser_defaults_to_four_video_windows() -> None:
    args = build_parser().parse_args(["run"])
    assert args.player == "ffplay"
    assert args.mute is False  # audio on by default for all four videos
    assert args.initial_mbps == 30.0
    assert build_parser().parse_args(["run", "--mute"]).mute is True
    assert (args.video_width, args.video_height, args.video_x, args.video_y) == (
        None,
        None,
        None,
        None,
    )
    assert build_parser().parse_args(["run", "--player", "none"]).player == "none"
    assert _parse_video_x("10, 480, 950, 1420") == [10, 480, 950, 1420]
    assert _parse_video_y("40") == [40, 40, 40, 40]
    assert _parse_video_y("10, 20, 30, 40") == [10, 20, 30, 40]
    with pytest.raises(ValueError):
        _parse_video_x("10,480,950")
    with pytest.raises(ValueError):
        _parse_video_x("-1,480,950,1420")


def test_single_demo_parser_and_left_video_layout() -> None:
    args = build_parser().parse_args(["single", "--abr", "qlearning"])
    assert args.command == "single"
    assert args.abr == "qlearning"
    assert args.player == "ffplay"
    assert args.mute is False
    assert args.initial_mbps == 8.0
    pos = build_parser().parse_args(["single", "throughput"])
    assert pos.abr_name == "throughput"
    headless = build_parser().parse_args(["single", "--headless"])
    assert headless.headless is True
    assert build_parser().parse_args(["single", "--mute", "--player", "none"]).mute is True
    assert _normalize_abr("bba") == "buffer"
    assert _normalize_abr("bba-0") == "buffer"
    assert _normalize_abr("ql") == "qlearning"
    assert _normalize_abr("fixed:3") == "fixed:3"
    assert _normalize_abr("throughput:window=5,safety=0.9") == "throughput:window=5,safety=0.9"
    assert _preprocess_argv([]) == ["single"]
    assert _preprocess_argv(["qlearning", "--mute"]) == ["single", "qlearning", "--mute"]
    assert _preprocess_argv(["fixed:3"]) == ["single", "fixed:3"]
    assert _preprocess_argv(["--mute"]) == ["single", "--mute"]
    assert _preprocess_argv(["--headless", "--port", "9001"]) == [
        "single",
        "--headless",
        "--port",
        "9001",
    ]
    assert _preprocess_argv(["run", "--segments", "2"]) == ["run", "--segments", "2"]
    assert _preprocess_argv(["--help"]) == ["--help"]

    width, height, x, y = left_video_layout(2560, 1600, compensate_wslg=True)
    assert width == 1280  # left half of the screen
    assert height == 774  # content_w=1204 -> 677 + 97 WSLg decoration
    assert x == 0
    assert y == (1600 - height) // 2
    w2, h2, x2, y2 = left_video_layout(
        2560, 1600, frame_width=1000, frame_height=600, compensate_wslg=True
    )
    assert (w2, h2) == (1000, 600)
    assert x2 == (1280 - 1000) // 2
    assert y2 == (1600 - 600) // 2


def test_place_windows_watch_requires_stop_event() -> None:
    spec = WindowSpec("StreamWise - single", 0, 0, 100, 100)
    with pytest.raises(ValueError, match="stop_event"):
        place_windows([spec], watch=True)


def test_left_half_layout_is_2x2_grid() -> None:
    width, height, xs, ys = left_half_layout(2560, 1600, compensate_wslg=True)
    assert 800 <= width <= 900
    assert xs[0] < xs[1]
    assert xs[0] == xs[2] and xs[1] == xs[3]
    assert ys[0] == ys[1] and ys[2] == ys[3]
    assert ys[0] < ys[2]
    assert width > 0 and height > 0
    # The 2x2 video area fills the left 70% of the screen, not just 50%.
    left_edge = round(2560 * 0.70)
    assert xs[0] == 0
    assert xs[1] + width == left_edge
    # Frames touch with no gap horizontally and vertically.
    assert xs[1] == xs[0] + width
    assert ys[2] == ys[0] + height
    assert xs[1] + width > 1280
    # Custom frame size / positions remain supported and still touch.
    w2, h2, xs2, ys2 = left_half_layout(
        2560, 1600, frame_width=500, frame_height=300, compensate_wslg=True
    )
    assert (w2, h2) == (500, 300)
    assert xs2[1] == xs2[0] + w2
    assert ys2[2] == ys2[0] + h2
    assert xs2[0] < xs2[1] < left_edge
    assert ys2[0] < ys2[2]


def test_live_trace_preserves_past_and_changes_future() -> None:
    now = [0.0]
    trace = LiveBandwidthTrace(30.0, clock=lambda: now[0], started_at=1000.0)
    assert trace.rate_at(0) == 30 * MBPS
    assert trace.bytes_between(0, 10) == pytest.approx(30 * MBPS / 8 * 10)

    now[0] = 10.0
    trace.set_rate(4.0)
    assert trace.history() == [(0.0, 30.0), (10.0, 4.0)]
    # Past integration is unchanged; only time after the change uses 4 Mbps.
    assert trace.bytes_between(0, 10) == pytest.approx(30 * MBPS / 8 * 10)
    assert trace.bytes_between(10, 20) == pytest.approx(4 * MBPS / 8 * 10)
    assert trace.bytes_between(0, 20) == pytest.approx((30 + 4) * MBPS / 8 * 10)
    assert trace.rate_at(9.99) == 30 * MBPS
    assert trace.rate_at(10.0) == 4 * MBPS
    assert trace.current_mbps() == 4.0

    static = BandwidthTrace((0.0, 10.0), (30 * MBPS, 4 * MBPS))
    for t0, nbytes in [(0, 123_456), (9.5, 8_000_000), (15, 250_000)]:
        assert trace.bytes_between(t0, t0 + trace.time_to_send(t0, nbytes)) == pytest.approx(nbytes)
        assert trace.time_to_send(t0, nbytes) == pytest.approx(static.time_to_send(t0, nbytes))


def test_apply_in_flight_exposes_downloading_quality() -> None:
    snapshot = {
        "server_session_id": "server-1",
        "status": "running",
        "next_seq": 2,
        "next_level": None,
        "next_resolution": None,
        "next_bitrate_kbps": None,
    }
    result = apply_in_flight(
        snapshot,
        {
            "server-1": {
                "seq": 2,
                "level": 5,
                "resolution": "1080p",
                "bitrate_kbps": 8000,
                "started_at": 1000.0,
            }
        },
    )
    assert result is snapshot
    assert result["next_seq"] == 2
    assert result["next_level"] == 5
    assert result["next_resolution"] == "1080p"
    assert result["next_bitrate_kbps"] == 8000.0

    # A completed session or a different server session is left untouched.
    completed = {"server_session_id": "server-1", "status": "completed"}
    assert apply_in_flight(completed, {"server-1": {"seq": 2, "level": 3}}) == {
        "server_session_id": "server-1",
        "status": "completed",
    }
    assert apply_in_flight(snapshot, {"other": {"seq": 2, "level": 3}}) == snapshot


def test_live_trace_validation_and_past_change() -> None:
    now = [0.0]
    trace = LiveBandwidthTrace(8.0, clock=lambda: now[0])
    for bad in (-1, -0.1, float("nan"), float("inf"), "bad"):
        with pytest.raises(ValueError):
            trace.set_rate(bad)

    now[0] = 5.0
    trace.set_rate(2.0)
    with pytest.raises(ValueError, match="past"):
        trace.set_rate(4.0, at=1.0)
    # Same timestamp replaces the last piece rather than appending a duplicate time.
    trace.set_rate(3.0, at=5.0)
    assert trace.history() == [(0.0, 8.0), (5.0, 3.0)]
    assert trace.rate_at(5.0) == 3 * MBPS

    # Zero is allowed: the link is blocked, and time_to_send is infinite until raised.
    now[0] = 6.0
    trace.set_rate(0.0)
    assert trace.current_mbps() == 0.0
    assert trace.bytes_between(6.0, 16.0) == 0.0
    assert trace.time_to_send(6.0, 1000) == float("inf")
    now[0] = 7.0
    trace.set_rate(2.0)
    assert trace.time_to_send(7.0, 1000) == pytest.approx(1000 / (2 * MBPS / 8))


async def test_live_bucket_waits_at_zero_rate_and_wakes_on_increase() -> None:
    trace = LiveBandwidthTrace(4.0)
    shaper = LiveShaperFactory(trace, 4 * 1024)
    shaper.set_rate(0.0)
    task = asyncio.create_task(shaper.bucket.consume(24 * 1024))
    await asyncio.sleep(0.1)
    assert not task.done()
    started = time.monotonic()
    shaper.set_rate(100.0)
    await asyncio.wait_for(task, timeout=1.0)
    assert time.monotonic() - started < 0.8


async def test_live_bucket_wakes_when_rate_increases() -> None:
    trace = LiveBandwidthTrace(0.1)
    shaper = LiveShaperFactory(trace, 4 * 1024)
    started = time.monotonic()
    task = asyncio.create_task(shaper.bucket.consume(24 * 1024))
    await asyncio.sleep(0.05)
    shaper.set_rate(100.0)
    await asyncio.wait_for(task, timeout=1.0)
    # At 0.1 Mbps the 24 KiB would need ~1.9 s; the increase must wake the sender quickly.
    assert time.monotonic() - started < 0.8


async def test_live_bucket_paces_at_current_rate() -> None:
    trace = LiveBandwidthTrace(16.0)
    bucket = LiveTokenBucket(trace, burst_bytes=16 * 1024)
    started = time.monotonic()
    for _ in range(30):
        await bucket.consume(10_000)
    elapsed = time.monotonic() - started
    expected = (30 * 10_000 - 16 * 1024) / (16.0 * MBPS / 8)
    assert elapsed == pytest.approx(expected, rel=0.1)


async def test_control_api_round_trip() -> None:
    trace = LiveBandwidthTrace(30.0, started_at=1000.0)
    shaper = LiveShaperFactory(trace, 32 * 1024)
    controller = RateController(trace, shaper)
    controller.set_in_flight_provider(
        lambda: {"server-1": {"seq": 2, "level": 5, "resolution": "1080p", "bitrate_kbps": 8000}}
    )
    server = start_control_server(controller, "127.0.0.1", 0)
    try:
        state = await asyncio.to_thread(fetch_state, server.url)
        assert state["configured_mbps"] == 30.0
        assert state["rate_history"] == [{"t": 0.0, "mbps": 30.0}]
        assert state["in_flight"]["server-1"]["level"] == 5

        changed = await asyncio.to_thread(send_rate, server.url, 4.0)
        assert changed["ok"] is True
        assert changed["configured_mbps"] == 4.0
        assert len(changed["rate_history"]) == 2
        assert trace.current_mbps() == 4.0
        # Zero blocks the link (used by the single-video 0–12 Mbit/s slider).
        zero = await asyncio.to_thread(send_rate, server.url, 0.0)
        assert zero["configured_mbps"] == 0.0
        assert trace.current_mbps() == 0.0
        with pytest.raises(ValueError):
            send_rate(server.url, -0.1)
        with pytest.raises(ValueError):
            send_rate(server.url, 40.1)

        # Raw HTTP accepts 40 Mbps (the upper slider bound) and rejects higher values.
        request = urllib.request.Request(
            f"{server.url}/api/v1/rate",
            data=json.dumps({"mbps": 40}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            payload = json.loads(response.read())
        assert payload["configured_mbps"] == 40.0
        assert trace.current_mbps() == 40.0

        bad = urllib.request.Request(
            f"{server.url}/api/v1/rate",
            data=json.dumps({"mbps": 40.1}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(bad, timeout=2)
        assert excinfo.value.code == 400
    finally:
        server.close()


async def test_live_server_serves_existing_client(tmp_path: Path, fake_media) -> None:
    media_dir, manifest = fake_media
    trace = LiveBandwidthTrace(8.0)
    shaper = LiveShaperFactory(trace, 32 * 1024)
    config = ServerConfig(
        host="127.0.0.1",
        port=0,
        shaping=ShapingConfig(trace=None, scope="global", burst_bytes=32 * 1024),
    )
    txlog = TransmissionLog(tmp_path / "server.db")
    server = LiveStreamServer(config, MediaCatalog.load(media_dir), txlog, shaper)
    await server.start()
    try:
        client = StreamingSession(
            ClientConfig(
                host="127.0.0.1",
                port=server.port,
                video="test",
                name="live-client",
                max_buffer_s=2.0,
                startup_buffer_s=0.2,
                download_dir=tmp_path / "download",
                log_db=tmp_path / "client.db",
            ),
            create_abr("throughput"),
        )
        shaper.set_rate(16.0)
        result = await asyncio.wait_for(client.run(), timeout=30)
        assert result.status == "completed", result.error
        assert [seg.seq for seg in result.segments] == list(range(manifest.segment_count))
        assert trace.current_mbps() == 16.0
        assert trace.history()[-1][1] == 16.0
    finally:
        await server.close(grace=1.0)
        txlog.close()


def _write_client_db(path: Path, started_at: float) -> None:
    log = ClientLog(path)
    log.session_started(
        "throughput-1234",
        "throughput",
        "bbb",
        "throughput(window=5, safety=0.9)",
        "127.0.0.1:9000",
        started_at,
        {"max_segments": 36},
    )
    for seq, level, resolution, kbps in [
        (0, 0, "240p", 400),
        (1, 4, "1080p", 5000),
    ]:
        log.segment(
            "throughput-1234",
            SegmentRecord(
                seq=seq,
                level=level,
                resolution=resolution,
                bitrate_kbps=kbps,
                filename=f"bbb-{resolution}-{kbps}k-{seq}.ts",
                bytes=1000,
                wait_s=0.0,
                request_t=0.1 + seq,
                first_byte_t=0.15 + seq,
                done_t=0.3 + seq,
                throughput_bps=8_000_000,
                buffer_before_s=0.2,
                buffer_after_s=1.0 + seq,
            ),
        )
    log.close()


def test_client_snapshot_and_measured_series(tmp_path: Path) -> None:
    server_started_at = 1000.0
    client_db = tmp_path / "client.db"
    _write_client_db(client_db, server_started_at + 0.2)

    snapshot = client_snapshot("throughput", client_db, server_started_at, 1.8)
    assert snapshot["status"] == "running"
    assert snapshot["playing"] == "240p"
    assert snapshot["playing_seq"] == 0
    assert snapshot["resolution"] == "240p"
    assert snapshot["bitrate_kbps"] == 400.0
    # Latest segment arrived at done_t=1.3 (relative origin), buffer_after_s=2.0.
    # now_client = elapsed - origin_offset (0.2) = 1.6, so it drained for 0.3 s.
    assert snapshot["buffer_s"] == pytest.approx(1.7, abs=0.02)
    assert snapshot["history"][0][1] == 400.0
    assert snapshot["history"][1][1] == 5000.0
    assert [s["seq"] for s in snapshot["downloaded"]] == [0, 1]
    assert snapshot["downloaded"][0]["level"] == 0
    assert snapshot["downloaded"][0]["resolution"] == "240p"
    assert snapshot["downloaded"][0]["bitrate_kbps"] == 400.0
    assert snapshot["downloaded"][1]["level"] == 4
    assert snapshot["downloaded"][1]["resolution"] == "1080p"
    assert snapshot["downloaded"][1]["bitrate_kbps"] == 5000.0
    assert snapshot["next_seq"] == 2

    later = client_snapshot("throughput", client_db, server_started_at, 5.5)
    assert later["playing"] == "1080p"
    assert later["playing_seq"] == 1
    assert later["resolution"] == "1080p"
    assert later["bitrate_kbps"] == 5000.0
    # By now playback has drained the last logged buffer completely.
    assert later["buffer_s"] == 0.0

    # Empty/missing server DB is safe and yields an empty measured series.
    assert measured_series(None, server_started_at) == []
    assert measured_series(tmp_path / "missing.db", server_started_at) == []


def test_client_snapshot_counts_stall_at_start(tmp_path: Path) -> None:
    server_started_at = 1000.0
    client_db = tmp_path / "stall.db"
    log = ClientLog(client_db)
    log.session_started(
        "throughput-stall",
        "throughput",
        "bbb",
        "throughput(window=5, safety=0.9)",
        "127.0.0.1:9000",
        server_started_at + 0.1,
        {"max_segments": 36},
    )
    log.segment(
        "throughput-stall",
        SegmentRecord(
            seq=0,
            level=0,
            resolution="240p",
            bitrate_kbps=400,
            filename="bbb-240p-400k-0.ts",
            bytes=1000,
            wait_s=0.0,
            request_t=0.1,
            first_byte_t=0.15,
            done_t=0.3,
            throughput_bps=8_000_000,
            buffer_before_s=0.0,
            buffer_after_s=5.0,
        ),
    )
    log.close()

    # Playing the only downloaded segment: no stall yet.
    before = client_snapshot("throughput", client_db, server_started_at, 2.0)
    assert before["stalled"] is False
    assert before["stall_count"] == 0
    assert before["playing"] == "240p"
    assert before["playing_seq"] == 0
    assert before["next_seq"] == 1
    assert [seg["seq"] for seg in before["downloaded"]] == [0]
    # Segment 0 arrived at done_t=0.3 with 5.0 s buffer; now_client=1.9 so 3.4 s remain.
    assert before["buffer_s"] == pytest.approx(3.4, abs=0.02)

    # The segment ends at t=5; the next segment has not arrived yet, so the stall is live.
    during = client_snapshot("throughput", client_db, server_started_at, 5.2)
    assert during["stalled"] is True
    assert during["playing"] == "STALL"
    assert during["playing_seq"] is None
    assert during["stall_count"] == 1
    assert during["buffer_s"] == 0.0


def test_last_segment_not_marked_as_stalling_or_next(tmp_path: Path) -> None:
    server_started_at = 1000.0
    db = tmp_path / "fixed.db"
    log = ClientLog(db)
    log.session_started(
        "fixed-1",
        "client3",
        "bbb",
        "fixed:3",
        "127.0.0.1:9000",
        server_started_at,
        {"max_segments": None},
    )
    for seq in (0, 1):
        log.segment(
            "fixed-1",
            SegmentRecord(
                seq=seq,
                level=3,
                resolution="720p",
                bitrate_kbps=2500,
                filename=f"bbb-720p-2500k-{seq}.ts",
                bytes=1000,
                wait_s=0.0,
                request_t=0.1 + seq * 0.1,
                first_byte_t=0.2 + seq * 0.1,
                done_t=0.3 + seq * 0.1,
                throughput_bps=8_000_000,
                buffer_before_s=0.0,
                buffer_after_s=5.0 + seq * 5.0,
            ),
        )
    log.close()

    # Only two segments exist. While the second one plays there is no next download.
    mid = client_snapshot("fixed", db, server_started_at, 5.3, default_segment_count=2)
    assert mid["playing_seq"] == 1
    assert mid["next_seq"] is None
    assert mid["stalled"] is False

    # After the final segment ends (before the session row turns completed) neither a
    # bogus STALL nor a made-up segment #2 may appear.
    end = client_snapshot("fixed", db, server_started_at, 10.2, default_segment_count=2)
    assert end["playing_seq"] is None
    assert end["next_seq"] is None
    assert end["stalled"] is False
    assert end["playing"] != "STALL"


async def test_dashboard_http_round_trip(tmp_path: Path) -> None:
    trace = LiveBandwidthTrace(30.0, started_at=time.time())
    shaper = LiveShaperFactory(trace, 32 * 1024)
    control = start_control_server(RateController(trace, shaper), "127.0.0.1", 0)
    client_db = tmp_path / "client.db"
    _write_client_db(client_db, trace.started_at + 0.1)
    config = DashboardConfig(
        control_url=control.url,
        server_db=None,
        clients=(ClientSource("throughput", client_db),),
        single=True,
    )
    web = start_dashboard_server(config, "127.0.0.1", 0)
    try:
        state = await asyncio.to_thread(fetch_state, web.url)
        assert state["ok"] is True
        assert state["configured_mbps"] == 30.0
        assert state["single"] is True
        assert state["clients"]["throughput"]["label"] == "throughput"
        assert state["client_order"] == ["throughput"]
        downloaded = state["clients"]["throughput"]["downloaded"]
        assert [seg["seq"] for seg in downloaded] == [0, 1]
        assert downloaded[1]["bitrate_kbps"] == 5000.0
        assert state["clients"]["throughput"]["next_seq"] == 2

        request = urllib.request.Request(
            f"{web.url}/api/v1/rate",
            data=json.dumps({"mbps": 4.0}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            payload = json.loads(response.read())
        assert payload["configured_mbps"] == 4.0
        assert trace.current_mbps() == 4.0

        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(f"{web.url}/api/v1/rate", timeout=2)
        assert excinfo.value.code == 404
    finally:
        web.close()
        control.close()
