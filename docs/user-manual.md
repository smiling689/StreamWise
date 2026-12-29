# StreamWise User Manual

## 1. Environment Setup

StreamWise runs on Linux, including WSL2 with WSLg. The conda environment provides Python
3.12, FFmpeg/ffplay, and the sqlite3 command-line tool, so no root access is needed.

```bash
conda env create -f environment.yml
conda activate streamwise
pytest            # about 15 s; all tests should pass
```

After `environment.yml` changes:

```bash
conda env update -f environment.yml --prune
```

Optional system tools:

| Tool | Purpose | Install |
| --- | --- | --- |
| Wireshark / tshark | Packet capture (T-04) | `sudo apt install tshark`, then `sudo usermod -aG wireshark "$USER"` and log in again |

Run every command below from the repository root with the environment activated.

## 2. Preparing Media

Download the source video (Big Buck Bunny, CC BY 3.0, 275 MB) and segment 180 s of it. This
takes about 2 minutes on a multi-core machine:

```bash
mkdir -p media/raw
curl -L -o media/raw/bbb.zip https://download.blender.org/demo/movies/BBB/bbb_sunflower_1080p_30fps_normal.mp4.zip
unzip media/raw/bbb.zip -d media/raw && rm media/raw/bbb.zip
streamwise-media segment media/raw/bbb_sunflower_1080p_30fps_normal.mp4 --name bbb --start 30 --duration 180
```

This creates `media/bbb/` with 36 × 6 segments, `manifest.json`, and `quality.json`
(per-segment PSNR). Any video works. Useful options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--name` | (required) | Video name used in file names (letters, digits, `_`) |
| `--segment-duration` | 5 | Seconds per segment; must be a whole number of frames |
| `--start`, `--duration` | 0, all | Portion of the source to use |
| `--ladder` | `240:400,360:800,480:1200,720:2500,1080:5000,1080:8000` | `HEIGHT:KBPS` levels |
| `--preset` | `fast` | x264 preset |
| `--no-quality` | off | Skip the PSNR measurement (run `streamwise-media quality media/<name>` later) |

`media/` is git-ignored, because it can always be regenerated.

## 3. Running the Server

```bash
streamwise-server                                  # port 9000, no bandwidth limit
streamwise-server --rate-mbps 4                    # constant 4 Mbit/s per client
streamwise-server --trace traces/drop.txt          # bandwidth trace, per client
streamwise-server --trace traces/demo_shared.txt --shaping-scope global   # one shared link
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--host`, `--port` | `0.0.0.0`, `9000` | Listen address |
| `--media-dir` | `media` | Directory with segmented videos |
| `--log-db` | `logs/server.db` | SQLite transmission log |
| `--rate-mbps` / `--trace` | none | Constant limit or bandwidth trace file |
| `--shaping-scope` | `connection` | `connection`: independent limit per connection, trace starts at connect; `client`: one limit per client name, shared by its connections; `global`: one limit shared by all clients, trace starts at server start |
| `--burst-kb` | 32 | Token-bucket size |
| `--encryption` | `optional` | `off`, `optional` (encrypt when the client asks) or `required` (reject plaintext clients) |
| `--psk-file` | none | Pre-shared key file; clients must use the same key |
| `--delay-ms` | 0 | Emulated round-trip time added to every request |
| `--reset-after-s` | off | Fault injection: abort every connection this many seconds after it opens |

A trace file holds `<time_s> <mbps>` lines; `#` starts a comment, and each rate holds until
the next line. `streamwise-experiment gen-trace FILE --seed N` generates a fluctuating trace.

Inspect the transmission log:

```bash
sqlite3 -header -column logs/server.db "SELECT segment, bitrate_kbps, bytes, round(duration_s,2) AS s, round(throughput_bps/1e6,2) AS mbps, status, datetime(start_time,'unixepoch','localtime') AS sent FROM transmissions ORDER BY id DESC LIMIT 10"
```

Export it as CSV, e.g. for a spreadsheet:

```bash
sqlite3 -header -csv logs/server.db "SELECT * FROM transmissions" > transmissions.csv
```

## 4. Running a Client

```bash
streamwise-client --name client1                       # buffer-based ABR, ffplay window
streamwise-client --name client2 --abr throughput --mute
streamwise-client --name probe --player none --segments 6   # headless, first 6 segments
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--host`, `--port` | `127.0.0.1`, `9000` | Server address |
| `--video` | `bbb` | Video name |
| `--abr` | `buffer` | `throughput`, `buffer`, `qlearning`, or `fixed:<level\|min\|max>`; parameters as in `throughput:window=5,safety=0.9` or `buffer:reservoir_s=5,cushion_s=15` |
| `--max-buffer` | 30 | Buffer cap (s) |
| `--startup-buffer` | 5 | Media buffered before playback starts (s) |
| `--segments` | all | Only stream the first N segments |
| `--player` | `ffplay` | `none` runs headless |
| `--mute` | off | No audio |
| `--window-size`, `--window-pos` | `640x360`, auto | Player window geometry |
| `--download-dir` | `download` | Segment cache root |
| `--log-db` / `--no-log` | `logs/client.db` | SQLite session log |
| `--encrypt` | off | Require an AES-256-GCM encrypted connection |
| `--psk-file` | none | Pre-shared key file; authenticates the server (implies `--encrypt`) |
| `--transport` | `segment` | `segment`: one request per segment; `window`: sliding window of chunk requests that survives connection failures |
| `--window`, `--chunk-kb`, `--connections` | 16, 64, 1 | Sliding-window parameters |

The client prints one line per segment (level, measured throughput, download time, buffer
level, stalls), marks `UP`/`DOWN` switches, and ends with a summary. Each segment is stored
in `download/<session>/` until it has been played, and the directory is removed when the
client exits, including after Ctrl-C.

### Encrypted Streaming (extension E-02)

```bash
openssl rand -hex 32 > secret.psk                  # shared key (keep it out of git)
streamwise-server --encryption required --psk-file secret.psk
streamwise-client --name client1 --psk-file secret.psk
```

`--encrypt` without a key also works; it protects against eavesdropping but not against an
active man-in-the-middle (see [encryption.md](encryption.md)). A client with a different key
fails with `key confirmation failed`, and a plaintext client gets `server error 426`. The
`encryption` column of the server's `sessions` table records what each connection used.
`streamwise-experiment crypto-bench` measures the encryption cost, and
`streamwise-experiment run experiments/encryption.toml` repeats the main evaluation encrypted.

### Sliding-Window Streaming (extension E-03)

```bash
streamwise-server --rate-mbps 4 --shaping-scope client --reset-after-s 15
streamwise-client --name client1 --transport window --connections 2
streamwise-client --name client2                     # segment transport: fails at the first reset
```

The window client logs every connection failure and reconnect, keeps playing, and prints a
summary such as `window: 2 connection failures, 2 reconnects, 11 chunks re-requested
(0.68 MB), peak reassembly 1 chunks`.
`streamwise-experiment window-bench` runs the full evaluation; see
[sliding-window.md](sliding-window.md). The long video it uses is prepared once with:

```bash
streamwise-media segment media/raw/bbb_sunflower_1080p_30fps_normal.mp4 --name bbblong --start 0 --duration 600 --no-quality
```

## 5. Live Demo

```bash
scripts/demo.sh                       # 3 clients, shared 30 -> 4 -> 30 Mbit/s link
SEGMENTS=8 scripts/demo.sh            # short rehearsal
scripts/demo.sh traces/drop_recover.txt 9001
```

The script starts a server with `--shaping-scope global` and three client windows side by
side: client 1 uses throughput-based ABR (with sound), client 2 buffer-based ABR, and client 3
the non-adaptive baseline `fixed:3` (always 720p); clients 2 and 3 are muted. During the drop
the adaptive clients switch down while the fixed client stalls. Logs go to `logs/demo-<time>/`. Press
Ctrl-C to stop everything.

### Enhanced four-client demo with a live dashboard

```bash
scripts/demo_enhanced.sh                        # 4 clients + live dashboard, full 180 s
SEGMENTS=18 scripts/demo_enhanced.sh            # quick rehearsal across the 50 s drop
scripts/demo_enhanced.sh traces/drop_recover.txt 9001
```

This starts the same globally shaped server and **four** player windows: `throughput`,
`buffer` (BBA-0), `fixed:3`, and `qlearning` (the checked-in `models/qlearning-bbb.json`).
A fifth window runs `scripts/demo_dashboard.py`, which plots the configured bandwidth
trace, the measured aggregate throughput, and the requested bitrate of each ABR; its
status table shows the resolution currently being played by each client (or an active
stall). All four players are muted so the dashboard remains readable; add narration in
post-production if needed.

The script is sized for a 2560x1440 desktop (four 580x380 player frames at the top,
dashboard below). WSLg/SDL ignores ffplay's `-left`/`-top`, so the script also runs
`scripts/demo_layout.py`, a small X11 helper that moves and resizes the visible
Windows frames by title after they appear. `WIN_W`/`WIN_H` are the visible frame
sizes (including the ~76x97 px WSLg decoration); override `WIN_W`, `WIN_H`, `DASH_X`,
`DASH_Y`, `DASH_W`, and `DASH_H` for other screens, and `X1`–`X4` for the four player
x positions (for a 1920px screen use e.g.
`X1=10 X2=480 X3=950 X4=1420 WIN_W=450 WIN_H=307 DASH_Y=370 DASH_H=680`). Each client writes its own SQLite log under
`logs/demo-enhanced-<time>/`; the dashboard reads those logs with read-only SQLite
connections. It requires an interactive matplotlib backend (TkAgg/QtAgg); if none is
found it falls back to saving `dashboard.png` in the log directory. Press Ctrl-C to stop
all processes.

### Live runtime-controlled demo (`streamwise-live`, WSLg optional)

The static commands above and the static trace/experiment paths are unchanged. The
`streamwise-live` entry point is a separate live-demo stack with a browser dashboard and
a slider that changes the shared bottleneck rate at runtime instead of replaying a preset
trace. The single-video demo is the default (no subcommand needed); the four-client
shared-bottleneck demo remains available as `streamwise-live run`.

```bash
# One-time after pulling the package (if the console script is not registered yet)
pip install -e . --no-deps
```

#### Single-video bandwidth-change demo

For showing one video adapting while bandwidth changes, run the `single` demo. The bare
`streamwise-live` command selects it with the default ABR (BBA-0), initial 8 Mbit/s link
rate, audio on, one video window on the left half and the browser dashboard on the right:

```bash
# Shortest forms: no subcommand needed, just the ABR name (default: buffer/BBA-0)
streamwise-live                    # single video, BBA-0
streamwise-live throughput         # single video with throughput ABR
streamwise-live bba                # alias for buffer (BBA-0)
streamwise-live fixed:3 --mute     # fixed 720p, silent
streamwise-live --mute             # default BBA-0, silent
streamwise-live qlearning          # Q-learning ABR

# Explicit subcommand and positional ABR also work
streamwise-live single
streamwise-live single throughput
streamwise-live single --abr qlearning --segments 18

# Headless (no WSLg video window), useful for CI or browser-only display
streamwise-live single --headless
streamwise-live throughput --no-video
```

Aliases: `bba`/`bba-0` → `buffer`, `ql`/`q-learn`/`q_learning` → `qlearning`.

Common options (all have the defaults shown; advanced orchestration flags are in
`streamwise-live single --help`):

| Option | Default | Meaning |
| --- | --- | --- |
| `ABR` (positional) / `--abr SPEC` | `buffer` (BBA-0) | `throughput`, `buffer`/`bba`, `fixed:<level\|min\|max>` (e.g. `fixed:3`), `qlearning`/`ql`; parameters as in `throughput:window=5,safety=0.9`. The positional form wins if both are given. |
| `--headless`, `--no-video` | off | same as `--player none`: no ffplay window |
| `--mute` | off | mute audio (sound is on by default) |
| `--initial-mbps` | 8 | initial link rate; must be > 0 and <= 12 Mbit/s |
| `--segments N` | all | stop the client after N segments |
| `--log-dir DIR` | `logs/live-single-<time>` | runtime artifacts (SQLite DBs, process logs, `layout.log`) |
| `--port`, `--web-port`, `--control-port` | 9000, 8000, 9100 | TCP server, dashboard and control API ports |
| `--video`, `--media-dir` | `bbb`, `media` | video name and media directory |
| `--video-width`, `--video-height`, `--video-x`, `--video-y` | auto | override the automatic left-half ffplay frame |

This starts one live server, one client and a single-video dashboard. The ffplay
window is placed automatically on the left half of the screen (16:9 preserved, WSLg
decoration compensated) and kept there if SDL/WSLg tries to re-centre it; open
`http://127.0.0.1:8000` in a browser and put it on the right half. The dashboard shows
one large playback card (current resolution/level, nominal bitrate, live buffer, stall
count and STALL label), the downloaded-segment strip, the shared-link bandwidth chart
and the per-client ABR requested-bitrate chart.

The single-video slider controls the dynamic link in the **0–12 Mbit/s** range (step
0.1; presets 12/8/4/2/1/0.5/0). Setting 0 blocks the link until the slider is raised
again, so the buffer drains and playback stalls; this is intentional and useful for
showing recovery. `streamwise-live rate/status` keep working against the same control
API (0–40 Mbit/s). Logs go to `logs/live-single-<timestamp>/` by default.

#### Four-client shared-bottleneck demo

```bash
# Live server + 4 clients (throughput, BBA-0, fixed:3, qlearning) + browser UI
streamwise-live run --initial-mbps 30
streamwise-live run --segments 18 --initial-mbps 30   # quick rehearsal
streamwise-live run --log-dir logs/live-test --port 9000 --web-port 8000
streamwise-live run --mute --player none               # headless, silent
```

`streamwise-live run` launches the four existing clients with `ffplay` video windows by
default, plus the browser dashboard, and writes logs to `logs/live-<timestamp>/` (or
`--log-dir`). The initial shared link rate defaults to 30 Mbit/s. The launcher queries
the X11 screen size and automatically lays the four 16:9 video frames out as a gapless
2x2 grid **on the left 70% of the screen** (visible frames include the WSLg decoration;
on a 2560x1600 desktop this is 896x558 at x = 0/896 and y = 242/800, touching
edge-to-edge). On WSLg SDL ignores ffplay's own `-left`/`-top`, so an X11 helper moves the
windows by title after they appear and keeps watching so a late WSLg re-centre does not
undo the layout. Open the browser dashboard (`http://127.0.0.1:8000`) on the right 30%,
optionally with F11 full-screen. Override the automatic grid with `--video-width`,
`--video-height`, `--video-y` (one value or four comma-separated values) and
`--video-x "x1,x2,x3,x4"`. All four players play audio by default; add `--mute` to mute
all of them. Use `--player none` for a headless run with no WSLg dependency.

The four-client dashboard slider covers **0.1–40 Mbit/s** (presets
30/8/4/2/1/0.5/0.1); the control API accepts 0–40 Mbit/s (0 blocks the shared link).
`streamwise-live run` passes the manifest segment count to the dashboard so the end of
the video is not mistaken for a stall or a nonexistent next segment; standalone
`streamwise-live web` accepts `--segment-count N` for the same purpose.

#### Dashboard and control API

Open `http://127.0.0.1:8000` in a Windows browser; the page polls `/api/v1/state` every
500 ms. The control API (`POST /api/v1/rate {"mbps": 4.0}` on `127.0.0.1:9100`) is shared
by the slider, the `rate` command and tests. Only the shared (`global`) link is
live-controlled; the encoding, client playback model, ABR algorithms and log schemas are
unchanged.

- **Playback cards**: status, ABR name, playing resolution/level, nominal bitrate, stall
  count and an estimated `buffer (live)` value: the newest logged `buffer_after_s` minus
  playback time elapsed since that segment arrived (clamped at zero; zero/STALL while
  stalled), because clients log buffer only when a segment finishes downloading.
- **Downloaded segments**: each numbered chip is a completed segment, coloured by quality
  level (legend: 240p 400k through 1080p 8M); its hover tooltip shows sequence number,
  resolution and nominal bitrate. The segment currently being played has a pulsing gold
  ring (and a `▶ playing now` tooltip). A dashed chip after the completed ones marks the
  next/in-flight segment; when the live server reports an active `GET_SEGMENT` for that
  session, the dashed chip is tinted with the selected quality colour and its tooltip
  shows resolution/bitrate (otherwise it is neutral until the download completes). The
  live server exposes this via the control state's `in_flight` map keyed by server
  session ID.
- **Shared link bandwidth chart**: configured setpoint (teal step line) vs. measured
  aggregate throughput (orange line with a small dot per measured sample).
- **ABR requested bitrate chart**: one step line per client colour showing the nominal
  bitrate requested for each segment. **Every dot on the line is one segment decision**,
  placed at the request time (x) and selected bitrate (y); the step line holds that
  selection until the next decision. The dot is *not* measured throughput and does not
  mean the segment finished downloading; the latest dot is simply the most recent
  decision. The chart legend includes `dot = one segment decision`.

#### Running the pieces separately

```bash
streamwise-live server --initial-mbps 30 --control-port 9100
streamwise-live web --port 8000 --control-url http://127.0.0.1:9100
streamwise-live rate 4
streamwise-live status
streamwise-live status --web-url http://127.0.0.1:8000
```

## 6. Experiments and Report

```bash
streamwise-experiment run experiments/smoke.toml      # ~40 s pipeline check
streamwise-experiment run experiments/default.toml    # full evaluation, ~8-10 min
streamwise-experiment report results/<dir>            # rebuild the report
```

An experiment runs one server per network scenario and one headless client process per
ABR, all in parallel. The output directory contains `summary.md` / `summary.csv`,
`figures/metrics.png`, `figures/timeline-<scenario>.png`, the SQLite logs, and the logs of
every process. To define new scenarios and algorithms, copy `experiments/default.toml`.

### Q-learning ABR (extension E-01)

The trained model `models/qlearning-bbb.json` is part of the repository; use it with
`--abr qlearning`. To retrain or re-evaluate it, first download the measured 3G traces:

```bash
scripts/fetch_hsdpa_traces.sh                     # -> traces/hsdpa (git-ignored)
streamwise-sim train --seed 1 --out models/qlearning-bbb.json
streamwise-sim evaluate --abr throughput --abr buffer --abr qlearning --reference qlearning
streamwise-sim validate results/default           # simulator vs. a real experiment
streamwise-experiment run experiments/qlearning.toml
```

The model is tied to the bitrate ladder it was trained on; with other media, retrain it. See
[intelligent-abr.md](intelligent-abr.md) for the method and the results.

## 7. Packet Capture with Wireshark

```bash
scripts/capture.sh 9000 logs/session.pcapng     # in one terminal; Ctrl-C to stop
streamwise-client --segments 4                  # in another
tshark -X lua_script:tools/wireshark/streamwise.lua -r logs/session.pcapng -Y streamwise
```

For the Wireshark GUI, copy `tools/wireshark/streamwise.lua` into the personal plugins
folder (*Help > About Wireshark > Folders*) and restart Wireshark. The filter `streamwise`
then shows decoded messages, e.g. `GET_SEGMENT id=3 bbb-1080p-8000k-2.ts`. On an encrypted
connection only `HELLO` and `WELCOME` are readable; later messages appear as, e.g.,
`GET_SEGMENT [encrypted] id=3 (35 bytes)` with their ciphertext and GCM tag. Use
*Statistics > I/O Graphs* or *Statistics > TCP Stream Graphs* to show throughput changes
during a bandwidth drop.

## 8. Troubleshooting and Player Debugging

| Symptom | Cause / fix |
| --- | --- |
| `ffplay not found on PATH` | The conda environment is not activated: `conda activate streamwise`. |
| No player window | Check `echo $DISPLAY` (WSLg sets `:0`). Test the player alone: `ffplay -f lavfi -i testsrc`. Over SSH without X, use `--player none`. |
| Audio errors or no sound | No audio device is available (e.g. remote session): use `--mute`. Under WSLg, PulseAudio is provided at `/mnt/wslg/PulseServer`. |
| `streamwise-live` video window appears centred or jumps back | WSLg/SDL may centre new ffplay windows; the launcher's X11 helper moves the single video to the left half (and the four windows to the 2x2 grid) and keeps watching for recentering. Check `echo $DISPLAY`; see `layout.log` in the run's `--log-dir`, override with `--video-x/--video-y/--video-width/--video-height`, or use `--headless`. |
| Single-video playback stalls after dragging the slider to 0 | Expected: 0 Mbit/s blocks the link; raise the slider above 0 and the client resumes. |
| Player window closed early | The client logs a warning and continues headless; metrics are unaffected. |
| Video shows artefacts after a switch | Check the media with `ffmpeg -v warning -i <seg-a.ts> ...`; segments made by `streamwise-media` decode cleanly when mixed (see `tests/test_media.py`). Re-segment media made by other tools. |
| `address already in use` | Another server or live demo is on the port: `pgrep -af streamwise`, or pass `--port` (and `--web-port`/`--control-port` for `streamwise-live`). |
| `connecting to ... timed out` / `ConnectionRefusedError` | The server is not running, or the host/port is wrong; check the firewall when crossing machines. |
| `missing segment` / `size ... != manifest size` at server start | The media directory is incomplete or modified; re-run `streamwise-media segment`. |
| `tshark: Couldn't run dumpcap ... Permission denied` | Add yourself to the `wireshark` group (see §1) and log in again. |

To debug the player in isolation, feed it segments by hand:

```bash
cat media/bbb/bbb-360p-800k-0.ts media/bbb/bbb-1080p-8000k-1.ts | ffplay -i pipe:0
```
