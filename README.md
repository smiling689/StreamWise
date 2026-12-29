# StreamWise

Course project for CS3953 Computer Networks — **Topic 8: Streaming Video Transmission System Design and AI-Driven Adaptive Bitrate**.

StreamWise streams segmented video over a custom TCP protocol and plays it in real time. Each client adapts its bitrate with a rule-based or a learned (Q-learning) algorithm, and the evaluation tooling measures rebuffering, PSNR, and QoE under emulated network conditions. Besides the mandatory part it implements three extensions: intelligent ABR (E-01), end-to-end AES encryption (E-02) and sliding-window streaming (E-03).

- **Media pipeline** — FFmpeg turns a video into a 6-level bitrate ladder (240p–1080p) of 5 s MPEG-TS segments. Every segment is checked to be aligned across levels, so segments of different levels can be concatenated.
- **Server** — asyncio TCP server handling many clients at once. A token-bucket bandwidth shaper replays traces, per client or on one shared link, and every transmission is logged to SQLite.
- **Client** — downloader, real-time playback model (buffer, startup, stalls), ffplay player, per-session download cache, and an SQLite session log.
- **ABR** — throughput-based (harmonic mean), buffer-based (BBA-0), and fixed baselines behind a pluggable interface.
- **Q-learning ABR** (extension) — trained offline in a simulator that is validated against the real system; evaluated on held-out real 3G traces, where it halves the share of sessions that stall.
- **Encryption** (extension) — optional end-to-end AES-256-GCM with an X25519 key exchange in the handshake and an optional pre-shared key; tampering, replay and wrong keys are detected.
- **Sliding-window streaming** (extension) — segments fetched as chunks through a receiver-side sliding window over several connections; long streams keep playing through connection resets.
- **Evaluation** — parallel scenario runner, bandwidth traces, QoE/PSNR report with charts, a Wireshark dissector, a three-client scripted demo, and the interactive `streamwise-live` demo (single video or four clients, browser dashboard, runtime bandwidth slider).

## Quick Start

```bash
conda env create -f environment.yml
conda activate streamwise
pytest
```

Prepare the media once (see the [user manual](docs/user-manual.md#2-preparing-media)), then:

```bash
streamwise-server --rate-mbps 6           # terminal 1
streamwise-client --name client1          # terminal 2: plays in an ffplay window
scripts/demo.sh                           # or: 3 clients on a shared link with a bandwidth drop
streamwise-experiment run experiments/default.toml   # full evaluation and report
```

Extensions:

```bash
streamwise-client --name c1 --abr qlearning                       # E-01: trained Q-learning ABR
streamwise-server --encryption required                           # E-02: encrypted connections only
streamwise-client --name c2 --encrypt
streamwise-server --rate-mbps 4 --shaping-scope client --reset-after-s 15   # E-03: connection faults
streamwise-client --name c3 --transport window --connections 2
```

## Interactive Live Demo

`streamwise-live` is the runtime-controlled demo with a live bandwidth slider; the static
commands above are unchanged.

```bash
streamwise-live                        # single video, BBA-0, initial 8 Mbit/s, audio on
streamwise-live throughput             # same demo with throughput ABR
streamwise-live bba                    # alias for buffer; qlearning can also be written ql
streamwise-live fixed:3 --mute         # fixed 720p, silent
streamwise-live qlearning --headless   # no video window (browser dashboard only)
streamwise-live run                    # four clients on a shared bottleneck link
```

The single-video demo starts a live server, one client and a dashboard at
`http://127.0.0.1:8000`, places the ffplay window on the left half of the screen and
expects the dashboard on the right half. Drag the **0–12 Mbit/s** slider (0 blocks the
link) to change bandwidth live; the four-client `run` demo uses a **0.1–40 Mbit/s**
slider. Audio is on by default in both modes (add `--mute` to silence). Logs go to
`logs/live-single-<time>/` for single and `logs/live-<time>/` for `run`. See the
[user manual](docs/user-manual.md#single-video-bandwidth-change-demo) for options,
dashboard charts (including the ABR decision dots) and programmatic control
(`streamwise-live rate/status`, `server`, `web`).

## Results at a Glance

| Topic | Result | Details |
| --- | --- | --- |
| Shaping accuracy | Measured throughput within 1 % of the configured rate | [test report §2](docs/test-report.md#2-functional-verification) |
| Rule-based ABR | BBA (10 s reservoir) has no stall in all six scenarios; throughput-based ABR stalls 5 times after a bandwidth drop | [test report §3](docs/test-report.md#3-abr-comparison-under-different-bandwidths) |
| Q-learning ABR | On 142 held-out real 3G traces, 29.6 % of sessions stall vs. 52.8 % (throughput) and 61.3 % (BBA); best mean QoE in the real system | [intelligent-abr.md](docs/intelligent-abr.md) |
| Encryption | Identical ABR decisions in all 18 encrypted sessions; 1.5 ms to encrypt a 5 MB segment | [encryption.md](docs/encryption.md) |
| Sliding window | A 10-minute stream plays without a stall while every connection is reset after 10 s; the segment transport fails at the first reset | [sliding-window.md](docs/sliding-window.md) |

## Documents

- [Design document](docs/design.md): architecture, segment protocol, server and client internals, ABR algorithms, and metrics
- [User manual](docs/user-manual.md): setup, usage, live demos, experiments, Wireshark, and troubleshooting
- [Test report](docs/test-report.md): rebuffering and PSNR under different bandwidths
- [Intelligent ABR](docs/intelligent-abr.md): Q-learning ABR, simulator, training and evaluation (extension E-01)
- [Encryption](docs/encryption.md): AES-256-GCM handshake, record format, tests and cost (extension E-02)
- [Sliding window](docs/sliding-window.md): chunked transport, selective repeat, window/RTT and fault evaluation (extension E-03)
- [Poster](poster/streamwise-poster-v2.pdf) (A0) and its section-by-section guide ([中文](docs/poster-guide.zh.md))
- [Requirement checklist](docs/requirements.md) ([中文](docs/requirements.zh.md))
- [Assignment](docs/assignment.md) ([中文](docs/assignment.zh.md))

## Repository Layout

```
src/streamwise/
  common/       protocol, encryption, manifest, segment naming, SQLite writer
  media/        segmentation and PSNR measurement (streamwise-media)
  server/       TCP server, catalog, bandwidth shaping, transmission log (streamwise-server)
  client/       session, playback model, player, cache, sliding window, session log (streamwise-client)
  abr/          ABR interface, rule-based algorithms, Q-learning agent
  live/         control API + live shaper, single/four-client launcher, browser dashboard (streamwise-live)
  analysis/     session metrics and QoE
  sim/          trace-driven simulator, Q-learning training and evaluation (streamwise-sim)
  experiments/  scenario runner, traces, report, encryption and window benchmarks (streamwise-experiment)
experiments/    experiment configurations
models/         trained Q-learning model
traces/         bandwidth traces
scripts/        scripted static demos, packet capture, 3G trace download, Q-learning sweep
tools/wireshark Wireshark dissector
tests/          unit, end-to-end, encryption, sliding-window, and FFmpeg pipeline tests
docs/           documentation
```

Source videos, segments, downloads, logs, measured 3G traces, pre-shared keys, and experiment results are git-ignored. They can all be regenerated with the commands in the user manual.

## Media Credit

Big Buck Bunny © 2008 Blender Foundation, www.bigbuckbunny.org, licensed under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).
