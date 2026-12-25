# StreamWise 海报讲解文档与答辩问答（当前版）

> 对应文件：`poster/streamwise-poster.pdf`、源码 `poster/streamwise-poster.tex`、预览 `poster/streamwise-poster-preview.png`。
> 当前版式：A0 横版（118.9 × 84.1 cm）、经典学术会议三栏 Poster；顶部为全宽标题带与 **System architecture** 总览，下面三栏共 **8 个编号模块**：
> - 左栏：**01** Media ladder、**02** Segment protocol format & wire check、**03** Runtime & playback model
> - 中栏：**04** Rule-based ABR algorithms、**05** Bandwidth: PSNR & rebuffering
> - 右栏：**06** Learned ABR: Q-learning (E-01)、**07** Extensions: security & resilience (E-02 / E-03)、**08** Conclusions & limits
> - 底部通栏：**Methods** 与 **Implementation**。
>
> 当前版海报全部流程图与数据图表均为矢量 TikZ 绘制；字体保持 TeX Gyre Pagella（正文）、TeX Gyre Heros（标题/图表/表格）、Latin Modern Mono（代码）；配色为灰蓝底、深海军蓝标题带、青绿强调色，算法统一色：蓝=throughput，橙=BBA-0，灰=fixed 720p，绿=Q-learning。

---

## 一、讲解总览：先给听众一条主线

### 1. 一句话主旨

标题带下方的 tagline 是整张海报的钩子：

> *One invariant ties the stack together: quality may change between 5 s segments, but decoding, pacing and stall accounting must not.*

中文即：

> **质量可以在 5 秒分片之间变化，但“能正确解码、按实时节奏播放、按同一套规则记录卡顿”这三件事不能变。**

所有模块都围绕这条不变量展开：

1. **离线媒体**把 6 档画质对齐到同一张 5 秒 / 150 帧网格上，使任意切换仍是合法 MPEG-TS 流；
2. **协议与服务器**用统一 16 字节自定义 TCP 信封传输 manifest 与分片，支持多客户端并发、trace 限速和 SQLite 日志；
3. **客户端**由独立 `PlaybackModel` 充当权威播放时钟，把下载、缓存、播放解耦；ABR 只回答“下一片选哪档”；
4. **扩展**（Q-learning、AES-256-GCM 加密、滑动窗口 chunk 传输）都插在同一个内核/接口上，因此可公平对比，且离线训练的策略原样运行在真实客户端。

### 2. 三条叙事线与推荐讲解顺序

- **底座（左栏 01–03）**：媒体对齐 → 16 字节信封与真实抓包验证 → 权威播放时钟。
- **决策与核心实验（中栏 04–05）**：规则 ABR 流程图 → 恒定带宽的 PSNR/卡顿率、恒定带宽 QoE 表、掉带宽与波动 trace 完整对比表。
- **智能与扩展（右栏 06–08）**：Q-learning 方法/留出集结果/真实系统 → 加密与滑动窗口扩展 → 结论、QoE 公式与局限。

| 时长 | 建议路线 | 目标 |
| --- | --- | --- |
| 60–90 秒电梯陈述 | 顶部架构（15 s）→ 05（25 s）→ 06（25 s）→ 08（15 s） | 先说“自适应 ABR 在所有恒定 1–8 Mbps 链路零卡顿”，再给 Q-learning 的“曾卡顿会话比例减半”，最后落到共享内核 |
| 3 分钟标准讲解 | 顶部（20 s）→ 01–03（40 s）→ 04–05（65 s）→ 06–08（55 s） | 每块一句话结论 + 一个关键数字；不逐字念正文 |
| 6–8 分钟深度讲解 | 按下面第二至第五节逐块展开 | 能解释每张图/表怎么读、每个参数为何这么选、实验边界在哪 |

**表达原则**：先结论、再机制、最后数据；不要按“功能清单”念，始终围绕“共享内核 + 可插拔策略”。

---

## 二、顶部：System architecture 总览图

全宽架构图从左到右分四个面板：**OFFLINE · ENCODE**、**SERVER · SERVE**、**CLIENT × N · DECIDE · PLAY**、**LEARN + REPORT**。

| 面板 | 图中节点 | 讲解要点 |
| --- | --- | --- |
| OFFLINE · ENCODE | Source video → FFmpeg ladder → `media/` | 源视频 1080p · 30 fps · 180 s；FFmpeg 编成 6 档 × 36 个 5 s 分片；固定 150 帧 GOP、每片首帧 IDR；产物含 `manifest.json` 与 `quality.json`（逐片 PSNR） |
| SERVER · SERVE | Catalog、Token bucket、Connection handler、SQLite transmission log | Catalog 启动时核对 manifest 中每片存在且大小精确一致；Token bucket 回放带宽 trace；每连接一个 asyncio task、按请求顺序回复；发送日志记录字节/速率/状态/时间 |
| CLIENT × N · DECIDE · PLAY | ABR、Downloader、Cache、Feeder、ffplay、PlaybackModel、SQLite session log | Downloader 与 ABR 交换 state/level；下载 segment 或 chunk 窗口写入每会话缓存；Feeder 按序把字节喂给 `ffplay` stdin；PlaybackModel 统管 5 s 起播、缓冲与精确卡顿时钟；会话日志逐片记录 |
| LEARN + REPORT | SQLite logs → Simulator / Report；Simulator → Q-table | 离线闭环：日志回放验证仿真器并训练 Q-learning 策略；日志加 `quality.json` 生成 QoE/PSNR 报告。离线训练不进入实时播放关键路径 |

两条关键跨组连接：

- `media/` → Server Catalog：离线媒体是服务的输入；
- **Server Connection handler ↔ Client Downloader 的 TCP 连接**（粗青色双向箭头，标注 TCP）：线上跑 StreamWise 协议，可选 AES-GCM 加密。

底部一行总结是整张海报的设计哲学：

> *Shared core: cache, player, transport and logs do not depend on the bitrate rule; each extension changes one component.*

讲图时强调：**离线/在线分离**、**不变量落在媒体对齐和 PlaybackModel 两处**、**可替换边界清晰**（ABR 接口、segment/window 传输、加密记录层、chunk 消息都复用同一信封）。底部 **Methods / Implementation** 栏列出 FESTIVE / BBA-0 / MPC / Pensieve / Norway HSDPA 方法与 Python 3.12、FFmpeg、asyncio、SQLite、cryptography、NumPy、matplotlib、Wireshark Lua、63 项 pytest + CI。

---

## 三、左栏逐块讲解

### 01 Media ladder: one frame grid, six qualities（媒体准备）

#### 海报内容

- 导语：6 档共享精确的 5 s / 150 帧 GOP 边界，因此任意档位序列可拼成一个合法 MPEG-TS 流。
- 表格列出 6 档的标称码率、实测带宽、每片平均 PSNR：

| Level | 分辨率 | 标称码率 | 实测带宽（含音频+TS） | 平均每片 PSNR |
| --- | --- | --- | --- | --- |
| 0 | 426×240 | 400 kbps | 0.60 Mbps | 35.06 dB |
| 1 | 640×360 | 800 kbps | 0.99 Mbps | 37.66 dB |
| 2 | 854×480 | 1.2 Mbps | 1.38 Mbps | 39.74 dB |
| 3 | 1280×720 | 2.5 Mbps | 2.65 Mbps | 43.41 dB |
| 4 | 1920×1080 | 5.0 Mbps | 5.04 Mbps | 49.19 dB |
| 5 | 1920×1080 | 8.0 Mbps | 7.97 Mbps | 51.55 dB |

- 底部说明框（Why it switches cleanly）：固定 150 帧 GOP（`-g 150 -sc_threshold 0`）、按帧号切分、每片首帧 IDR、TS discontinuity 标志；`ffprobe` 逐片检查；manifest 记录精确字节数，计入 128 kbps AAC 音频与 TS 封装开销（400 kbps 标称 → 600 kbps 实测）；240p 档保证 1 Mbps 链路仍有可持续档位。

#### 展开讲解

- 源视频 Big Buck Bunny 1080p/30 fps，取 0:30–3:30 共 180 s，切成 36 片 × 6 档。
- **无缝切档四要素**：每档 GOP 长度 150 帧（正好 5 s）、每片首帧强制 IDR、所有档位时间戳连续且每片首包设置 TS discontinuity、按帧号切分（`-segment_frames`）避免 MPEG-TS 时间戳偏移导致第一刀切歪；`tests/test_media.py` 验证混合档位拼接可零错误解码。
- **实测带宽 vs 标称码率**：网络承载的是视频+128 kbps AAC+TS 封装后的全部字节；最低档标称 400 kbps 实测 600 kbps（+50%），所以 ABR 必须比较 manifest 中的实测带宽。
- **240p 档的由来**：早期最低档 360p 实测 0.99 Mbps，1 Mbps 链路没有可持续档位，所有算法反复卡顿；补充 240p 后 1 Mbps 场景才可正常服务。

---

### 02 Segment protocol format & wire check（分片协议格式与抓包验证）

#### 海报内容

- 导语：16 字节大端信封承载所有请求与响应；TCP 提供有序，头部提供框架、完整性与扩展位。
- **16 字节头字段条带**：
  - `magic` 2 B（`"SW"`）
  - `version` 1 B
  - `type` 1 B（bit 7 置位表示加密 payload）
  - `request_id` 4 B
  - `payload_length` 4 B
  - `payload_crc32` 4 B
  - 说明行：big-endian；type bit 7 = encrypted payload；CRC-32 over payload/ciphertext；request payload ≤ 4 KiB，response ≤ 256 MiB，chunk payload ≤ 1 MiB。
  - 列出消息类型：`HELLO · WELCOME · GET_MANIFEST · MANIFEST · GET_SEGMENT · SEGMENT · GET_CHUNK · CHUNK · ERROR · BYE`。
- **时序图**：CLIENT / SERVER 两条生命线：
  - `HELLO` → `WELCOME`（可选 X25519 key offer / answer）
  - `GET_MANIFEST` → `MANIFEST`（ladder · segments · exact sizes）
  - 循环框 `for seq = 0…35`：等待缓冲、ABR 选档；`GET_SEGMENT` → `SEGMENT`；paced by token bucket，server logs bytes/rate/timing。
- **底部 Wire-level evidence 说明框**：Wireshark + Lua 在 8→1 Mbps 掉带宽抓包中解出 41 条消息；TCP payload 跟随 trace，下一次请求从 `8000k` 切到 `5000k`，与 ABR 日志一致；严格文件名语法 + manifest 查表阻止路径穿越；畸形帧只关闭该连接（63 tests + CI）。

#### 展开讲解

**消息类型与方向**

| 类型 | 值 | 方向 | 负载 |
| --- | --- | --- | --- |
| `HELLO` | 1 | C→S | JSON 客户端名，可选 `encryption`（X25519 提议） |
| `WELCOME` | 2 | S→C | JSON session_id/服务器/视频列表，可选 `encryption` 应答 |
| `GET_MANIFEST` | 3 | C→S | UTF-8 视频名 |
| `MANIFEST` | 4 | S→C | manifest JSON |
| `GET_SEGMENT` | 5 | C→S | UTF-8 分片名，如 `bbb-720p-2500k-7.ts` |
| `SEGMENT` | 6 | S→C | 原始 MPEG-TS 字节 |
| `ERROR` | 7 | S→C | JSON `{code, message}` |
| `BYE` | 8 | C→S | 空 |
| `GET_CHUNK` | 9 | C→S | `!QI` 偏移 8 B + 长度 4 B + UTF-8 分片名 |
| `CHUNK` | 10 | S→C | 请求字节（≤1 MiB） |

**错误码**：`400` 格式错误（回错误后关闭该连接）、`403` 加密认证失败、`404` 未知视频/分片、`409` 非预期消息类型、`416` 非法 chunk 范围、`426` 服务端要求加密、`500` 内部错误。

**健壮性与安全**

- 错误 magic、版本/类型、超长 length、CRC 不匹配、截断消息都会抛 `ProtocolError`；服务端回 `ERROR 400` 并只关闭该连接。
- 分片名用严格正则解析并查 manifest，不把客户端字符串拼到路径上，`../` 无法匹配。
- 超时：连接后 10 s 内必须 `HELLO`，之后至少每 120 s 一个请求；客户端 30 s 收不到任何字节则中止（有进展的慢下载不会超时）。
- 启动时服务器校验 manifest 中所有分片的存在性与精确大小。
- 请求可流水线（服务端每连接 reader 队列最多 256 个请求），但严格按请求顺序回复。

> 与需求文档 P-01 草图的差异说明：需求给的是“例如”的示意（带 1 字节 flags）；当前实现为等价的 16 字节定长头：用 `type` bit 7 携带加密标志，并按 P-02 加入 4 字节 CRC-32，没有单独 flags 字节。

---

### 03 Runtime & playback model（运行时与播放模型）

#### 海报内容

- 导语：链路决定下载节奏，独立 `PlaybackModel` 决定播放时钟与精确卡顿边界。
- 示意图：横轴墙钟时间 0–25 s，纵轴媒体时间 0–20 s：
  - 青色阶梯“arrived media”：在 t=2、5、9、18 s 各到达一个 5 s 分片；
  - 深蓝“played media”：t=2 攒够 5 s 开始播放，正常实时播放；t=17 播放头到 15 s 时下一片未到，水平冻结到 t=18（橙色高亮标 stall），之后继续到 20 s；
  - t=6 处双向箭头标出 buffer：已到 10 s、已播 4 s、缓冲 6 s；
  - 图注：两曲线竖直差 = buffer；stall 从播放头耗尽到缺失片到达；启动阶段不计入 stall。
- Runtime 说明框：服务端每连接一个 asyncio task、token bucket 限速、后台线程写 SQLite；客户端 downloader 等待缓冲空间（≤30 s 门限），`ffplay` 从 stdin 读连续 TS 流；每会话缓存在 playback 与 feeder 都释放后删除；卡顿率 = `T_stall/(T_play + T_stall)`；headless 模式使用同一时钟。

#### 展开讲解

- **服务端**：`asyncio.start_server` 每连接一个 task，单线程并发；响应按 ≤16 KiB 块写出，每块前申请 token；bucket 按分段常数 trace 精确积分，默认容量 32 KiB、初始突发；写块 ≤ 桶容量一半避免睡过头丢令牌；日志写入后台线程；慢客户端只阻塞自己的 task。作用域：
  - `connection`（实验默认）：每连接独立桶，trace 从连接建立起算；
  - `client`：按客户端名共享桶（多连接接入链路，窗口实验用）；
  - `global`：所有客户端共享桶（实时 demo 模拟共享瓶颈，FIFO 锁公平分流）。
- **客户端三任务**（同一 `asyncio.TaskGroup` 共享 `PlaybackModel`）：
  1. Downloader：等待 `buffer + 下一片时长 ≤ 30 s`（即请求门限 25 s）→ ABR 选档 → 下载/校验大小/写 `download/<session-id>/` → 通知模型与 feeder；
  2. PlaybackModel：启动等攒够 5 s 媒体（是媒体时长，不是固定 5 s 墙钟，所以实验表中启动延迟可小于 5 s）；实时推进；缺片则进入 STALL；片截止时间链式衔接不漂移；
  3. Feeder：顺序写 `ffplay` stdin；播放器队列满时自然阻塞；窗口关闭则记警告并继续 headless。
- **缓存**：每会话独立目录、临时名后 rename、播放模型与 feeder 都释放后删片；退出（含 Ctrl-C）清理自己目录。
- **指标定义**：启动延迟 = 首个分片请求到播放开始；stall 时间/次数不含启动阶段；卡顿率 = `stall_time / (played_media_time + stall_time)`；平均码率按播放分片时长加权；切换次数及平均跳变；会话 PSNR = 播放分片的平均每片 PSNR；QoE 见 08 节公式。

---

## 四、中栏逐块讲解

### 04 Rule-based ABR algorithms（规则型 ABR 流程图）

#### 海报内容

- 导语：所有策略实现 `choose(AbrState) → level`，比较 manifest 实测带宽（含音频+TS），而不是标称编码码率。
- 左流程图 **Throughput-based**（副标题：rate history · harmonic mean of last 5 × 0.9）：
  `next segment` → `past downloads?`（no → level 0）→ `estimate = harmonic mean of last 5 throughputs` → `budget = 0.9 × estimate` → `highest level with measured bandwidth ≤ budget（level 0 if none）` → `GET_SEGMENT`。
- 右流程图 **BBA-0**（副标题：buffer only · reservoir 10 s, cushion 14 s）：
  `next segment (buffer B, prev p)` → `B ≤ 10 s?`（yes → lowest level）→ 否 `B ≥ 24 s?`（yes → highest level）→ 否 `f(B) linear between R_min and R_max over 10–24 s` → `f(B) crosses rate(p±1)?`（yes → step up/down to neighbour；no → keep previous level p）。
- 图注：两条规则读同一 ABR 状态、返回一个 level；fixed 720p（2.65 Mbps 实测）忽略状态作为非自适应基线。
- 底部参数说明框：BBA reservoir 10 s = 两片；上阈值 10+14=24 s 低于 25 s 下载门限，所以最高档仍可达；滞回仅在 `f(B)` 越过相邻档位码率时切换；Q-learning（E-01）共享该接口与状态。

#### 展开讲解

- **公共接口**：`AbrAlgorithm.choose(AbrState) -> level`，状态含分片序号、manifest、buffer、上一档、历史吞吐/下载时间等；spec 字符串如 `throughput:window=5,safety=0.9`、`buffer:reservoir_s=10,cushion_s=14`、`fixed:3`、`qlearning`，注册表 `REGISTRY`，新算法不改客户端。
- **Throughput-based**：调和平均 `est = n / Σ(1/T_i)` 被低样本拉低，抗短时吞吐尖峰；预算 `0.9 × est` 留 10% 余量；选满足 `measured_bandwidth ≤ budget` 的最高档，否则 level 0。稳态很稳（恒定带宽最多首片后切一次），但历史窗口对骤降响应慢。
- **BBA-0**：只用 buffer `B` 与上一档 `p`；`r=10 s`、`c=14 s`，上阈值 24 s；中间区间 `f(B)=R_min+(R_max−R_min)(B−r)/c`；滞回：只有 `f(B)` 越过 `p+1`（升档）或 `p−1`（降档）的档位阈值才动，否则保持 `p`。
  - 参数选择：默认 30 s buffer 上限、5 s 分片，请求门限 25 s；reservoir 两片（10 s）能吸收一次慢下载；`10+14=24 < 25` 保证最高档可达。`bba_sensitivity.toml` 隔离 reservoir 影响：5/15 配置在 1 Mbps 有 12 次卡顿（5.46%）、drop 有 7 次（8.48%）；15/9 不卡但最低档停留更久、PSNR 全面更低；10/14 在三个受限场景均零卡顿且 QoE 最高。更早第一轮评估无 240p 档且 reservoir 5 s 时 BBA 在 1 Mbps 卡 22 次，促成两处修改。
  - 代价：恒定带宽下若链路速率落在两档之间，BBA 会在相邻档振荡（11–20 次切换），切换惩罚抵消部分质量收益。

---

### 05 Bandwidth: PSNR & rebuffering（带宽：PSNR 与卡顿率）

这一块是海报的数据中心，包含两张图 + 三张表 + 机制说明。

#### 海报内容

- 导语：在恒定 1–8 Mbps 所有链路上，两种自适应规则都零卡顿完成；fixed 720p 在低于 2.65 Mbps 时会冻结，在 8 Mbps 时又浪费 5–6 dB 画质。
- 图例：蓝=throughput，橙=BBA-0，灰=fixed 720p。
- **左图 PSNR vs. link rate**：横轴恒定链路速率 1/2/4/8 Mbps，纵轴 PSNR dB；自适应曲线单调上升，端点标注 throughput 35.1→48.9 dB、BBA 37.2→49.9 dB；fixed 水平 43.4 dB。
- **右图 Fixed 720p rebuffering**：柱状图显示 1 Mbps 61.8%、2 Mbps 24.4%、4/8 Mbps 0%；注释说明 throughput 与 BBA-0 在每个速率都是 0%。图注概括恒定链路 sweep。
- **表 1：QoE per segment (average bitrate, Mbps) on constant links**

| Link | throughput | BBA-0 | fixed 720p |
| --- | --- | --- | --- |
| 1 Mbps | −0.156 (0.40) | **−0.112** (0.74) | −64.714 (2.50; 61.8% rebuf.) |
| 2 Mbps | **0.877** (1.18) | 0.819 (1.69) | −11.662 (2.50; 24.4% rebuf.) |
| 4 Mbps | 2.244 (2.44) | **2.577** (3.40) | 1.883 (2.50) |
| 8 Mbps | 4.674 (4.87) | **6.613** (6.89) | 2.191 (2.50) |

- **表 2：Drop 8→1 Mbps at 60 s**

| Algorithm | Avg Mbps | PSNR | Rebuf. | Stalls | QoE/seg |
| --- | --- | --- | --- | --- | --- |
| throughput | 2.69 | 42.55 | 8.46% | 5 | −1.335 |
| BBA-0 | 3.10 | 42.50 | 0.00% | 0 | 2.438 |
| fixed 720p | 2.50 | 43.41 | 44.66% | 17 | −30.092 |

- **表 3：Fluctuating trace**

| Algorithm | Avg Mbps | PSNR | Rebuf. | Stalls | QoE/seg |
| --- | --- | --- | --- | --- | --- |
| throughput | 2.57 | 43.56 | 0.00% | 0 | 2.041 |
| BBA-0 | 3.61 | 45.56 | 0.00% | 0 | 2.530 |
| fixed 720p | 2.50 | 43.41 | 0.00% | 0 | 1.795 |

- **机制说明框（Why the drop hurts throughput）**：调和平均对旧 8 Mbps 样本保留五个下载周期，使客户端在 seq 17–21 连续卡顿（共 16.6 s）；BBA 消耗约 25 s 缓冲后稳定在 240p。BBA 在恒定链路 0–20 次切换带来平滑度代价（2 Mbps QoE 0.819 vs. 0.877）。

#### 展开讲解

- **实验设置**：`experiments/default.toml` 6 场景 × 3 算法；场景为恒定 1/2/4/8 Mbps、drop（前 60 s 8 Mbps 后 1 Mbps）、fluctuating（种子随机游走，生成 0.4–12 Mbps，会话观察 1.5–9.3 Mbps，均值 3.5 Mbps）；算法 throughput(window=5,safety=0.9)、buffer(BBA-0, 10/14)、fixed:3（720p，2.65 Mbps 实测）；每客户端独立 shaping（connection 作用域）。
- **恒定链路图表解读**：
  - 左图读：自适应曲线随带宽升、固定线水平；1 Mbps 时 adaptive 被迫低码率但 0 卡顿；8 Mbps 时 fixed 比自适应低 5.5–6.5 dB。
  - 右图读：fixed 720p 需要 2.65 Mbps，低于此值出现高卡顿柱；自适应全为 0%。
  - 表 1 读：每格为每片 QoE（括号内平均码率）；粗体为每行最佳。QoE 可为负（尤其 fixed 在低带宽因 1 s 卡顿按 8 Mbit/s 惩罚）；BBA 在 1/4/8 Mbps QoE 最高，但 2 Mbps 因振荡切换（16 次 vs throughput 1 次）略低于 throughput。
  - 吞吐型保守：1 Mbps 时 360p 需 0.99 Mbps，0.9×估计装不下，只能 240p；4 Mbps 时 1080p/5000k 需 5.04 Mbps 装不下，只能 720p。
  - BBA 会用缓冲换质量：4 Mbps 交替 720p/1080p，PSNR 比吞吐高约 2.1 dB 且不卡；恒定带宽切换 11–20 次。
- **Drop 场景机制**：60.3 s 时 throughput 仍在请求 1080p/5000k 的 seq 17，下载耗时 25.5 s，25 s 缓冲几乎吸干仍卡 0.5 s；之后最近 5 个样本仍有 4 个旧 8 Mbps 值，估计缓慢下降，seq 18–21 依次 720p/480p/480p/360p，每片下载 >5 s，分别卡 10.8/2.1/2.6/0.6 s，直到 seq 22 降到 240p 才恢复。BBA 之前已攒约 25 s 缓冲，先维持高画质，跌破 10 s reservoir 后直降 240p，并在 240p/480p 间把缓冲维持 9–12 s，零卡顿。Fixed 720p 每片约需 13 s，是 5 s 播放时长的 2.65 倍，持续冻屏 17 次。
- **Fluctuating 场景**：三算法均不卡；BBA 平均码率 3.61 Mbps/45.56 dB 最高（9–26 s 缓冲扛低谷）；throughput 2.57/43.56、6 次切换；fixed 碰巧能放下但 QoE 最低。
- **可复现性**：BBA 10/14 在两个独立实验重跑 5 个共享场景指标逐项一致；per-connection token bucket 确定性使单次运行有代表性；TOML 支持 `repeats`。shaping 均值与配置误差 <1%（小超出源于 32 KiB 初始突发）。

---

## 五、右栏逐块讲解

### 06 Learned ABR: Q-learning (E-01)（智能 ABR）

#### 海报内容

- 导语：表格 Q-agent 在经校验的仿真器离线训练，再原样运行于真实客户端；未见过状态回退到 BBA。
- **流程图**：`State s`（previous level · buffer / harmonic throughput · trend）→ `Q-table 3,234 × 6`（argmax over tried actions）→ `Action level 0…5`；下方琥珀虚线回路 `QoE reward r · next state s'`。
- **训练/验证行**：1000 条合成 + 102 条 HSDPA 训练 trace，400k episodes，γ=0.90，验证集选最佳快照（seed 1）；60 场真实会话回放验证：17/18、13/15、22/27 的码率与切换数完全一致，`|ΔQoE/seg|` 中位数 ≤0.0006；未见状态回退 BBA（测试中 0% 决策）。
- **左卡片柱状图**：Sessions that ever stall (%)，142 条留出 HSDPA 3G traces：throughput 52.8、BBA-0 61.3、Q-learning 29.6；注有 142 held-out HSDPA 3G traces。
- **右卡片 Held-out results 表**：

| 指标 | Thr. | BBA | Q |
| --- | --- | --- | --- |
| HSDPA QoE/seg | −0.62 | −1.32 | **−0.51** |
| HSDPA rebuf. | 1.77% | 3.32% | **1.44%** |
| Synthetic QoE | 0.97 | 1.07 | **1.25** |
| Real-sys QoE | 0.57 | 0.30 | **0.83** |
| Worst decile | −3.39 | −5.33 | **−2.80** |

- 表格下方注：142 条 HSDPA trace 上 Q-learning 将会卡顿会话比例减半；200 条合成 trace + 9 个真实系统场景确认平均 QoE 增益。
- 底部说明框（What was learned）：**shorter left tail, not a higher median**；Q-learning 在困难 trace 上避免昂贵卡顿、在典型 trace 保持接近；142 条留出 3G trace 上半数曾卡顿会话（29.6% vs 52.8%/61.3%）；4 组配对比较中 2 组 95% CI 高于 0，最差十分位 QoE 优于两基线。

#### 展开讲解

- **为什么需要仿真器**：真实会话 ~3 min，训练需 40 万 episode；`streamwise.sim.env` 复刻真实规则（等待 `buffer+d_k ≤ 30 s`、同一 `AbrState`、token bucket 下载时间、32 KiB 初始突发、5 s 媒体起播、抽干即卡顿），每片约 12 µs，整场 <0.5 ms。
- **仿真器验证**：3 个真实实验 60 个会话（含实测 3G 与 Q 自身）回放；主评估 17/18、BBA 敏感性 13/15、Q 对比 22/27 码率与切换数完全一致；`|ΔQoE/seg|` 中位数 0.0005/0.0004/0.0006，最大 0.011/0.137/0.484（差异来自毫秒计时噪声在决策阈值上的刀锋效应，如 4.0 Mbit/s 吞吐分箱边界）。
- **状态/动作/奖励**：
  - 状态：上一档（6 档 + 首个 none = 7）、buffer（11 bin，0–25 s，2.5 s 步长）、吞吐估计（最近 3 次下载调和平均，13 个对数 bin 0.5–10 Mbps + 无测量 = 14）、趋势（最近下载 ÷ 估计：<0.75 下降、稳定、>1.25 上升 = 3）→ 7×11×14×3 = 3,234 状态；
  - 动作：6 档；Q 表 3,234×6；
  - 奖励：`r_k = q(R_k) − μ·stall_k − μ_s·startup_k − |q(R_k)−q(R_{k−1})|`，q 用 Mbit/s，μ=μ_s=8；整场奖励求和严格等于会话 QoE（单测验证）。
  - 学习：标准一步 Q-learning；`α = max(0.005,(1+n)^−0.6)`；ε 从 1.0 线性衰减到 0.02（占 400k episode 前 80%）；每 episode 从 trace 随机位置起；γ=0.90。
  - 趋势特征让 agent 在链路骤降一片后就转保守，对准吞吐型需要 5 片的弱点。
- **训练/防过拟合**：合成 trace 三类（均值回归随机游走 60%、阶跃 30%、常数 10%，0.3–14 Mbps）训练 1000/验证 100/测试 200；HSDPA 实测 trace 训练 102/验证 25/测试 142（测试集中位均值带宽仅 1.15 Mbps）。超参扫描（γ=0.90 最优，验证 QoE/片 −0.414 vs 基线 −0.869/−0.931）、域平衡采样、三种子各训并每 20k episode 在验证集打分保留最佳快照，最终选 seed 1；未选中的两个 seed 在 HSDPA 测试集 −0.441/−0.444、合成 1.261/1.198，仍都超两基线。
- **留出集完整数字**：
  - 142 HSDPA：QoE/片 −0.514（CI ±0.304）vs −0.620（±0.320）vs −1.320（±0.446）；平均码率 0.81/0.77/1.07 Mbps；PSNR 37.03/37.14/38.20 dB；卡顿率 1.44/1.77/3.32%；每场卡顿 1.24/1.68/2.75；曾卡顿会话 29.6/52.8/61.3%；切换 6.3/4.3/13.6。
  - 合成 200 条：QoE/片 1.246 vs 0.972 vs 1.065；曾卡顿 21.0/37.5/44.5%；卡顿率 1.02/1.77/2.39%。
  - 配对比较：HSDPA Q vs throughput +0.106（−0.011…+0.223），胜/平/负 48/7/87；Q vs BBA **+0.807（+0.564…+1.049）**，86/3/53；合成 Q vs throughput **+0.275（+0.062…+0.487）**，89/6/105；Q vs BBA +0.181（−0.024…+0.386），76/1/123。最差十分位（Worst decile）Q −2.80 vs throughput −3.39 vs BBA −5.33。
- **真实系统 9 个场景**（6 标准场景 + 3 条 HSDPA trace）：平均 QoE/片 Q-learning **0.833** vs throughput 0.570 vs BBA 0.300。drop 场景 Q 只卡 1 次（throughput 5 次）；tram_3 只卡 1 次（BBA 10 次）；吞吐型在 drop 有明确崩盘场景，BBA 在 tram trace 有明确崩盘，Q-learning 没有明显崩盘场景。
- **正确解读**：收益来自避免昂贵卡顿，不是每条 trace 都选更高画质；典型 trace 中位增益接近 0 甚至略负，但坏 trace 被拉回，均值 QoE 与左尾分布改善。海报当前用“柱状图 + 结果表（含 Worst decile）”呈现这一结论，完整 CDF 图保存在 `docs/figures/qlearning-cdf.png` 与 `docs/intelligent-abr.md`。

---

### 07 Extensions: security & resilience (E-02 / E-03)（安全与韧性扩展）

海报将两个扩展并排为左右两半卡片。

#### A. E-02 End-to-end AES-256-GCM

**海报内容**

- 记录格式条带：`header 16 B` | `AES-GCM ciphertext` | `tag 16 B`；说明：type bit 7；96-bit nonce = direction + counter；header fields = AAD；CRC-32 over ciphertext。
- 正文：X25519 ephemeral in `HELLO`/`WELCOME` → HKDF-SHA256 per-direction keys；optional PSK + key confirmation；之后每条消息 AES-256-GCM；模式 off / optional / required；测试拒绝篡改、重放与反射。
- 结果框：**18/18** 加密会话做出相同 ABR 决策；max |ΔQoE/seg| 0.005；最大 5 MB 分片加密 1.5 ms；+16 B/消息。

**展开讲解**

- **威胁模型/目标**：窃听者读不到分片/manifest/请求名 → 握手后所有消息 AES-256-GCM；改负载或头部被发现 → GCM tag + 头部作 AAD；重放/乱序/反射被发现 → 每方向独立密钥 + 隐式消息计数器进 nonce；长期密钥泄露后历史会话仍安全 → 每连接临时 X25519（前向安全）；可选 PSK 混入派生 + key confirmation 抵抗主动 MITM。
- **握手/密钥派生**：
  - 客户端 `HELLO` 带 `encryption`：`{kex, cipher, Pc, Nc}`；服务端 `WELCOME` 回 `{Ps, Ns, F}`；
  - `shared = X25519(own_priv, peer_pub)`；
  - `salt = SHA-256(HELLO payload || Ps || Ns)`；
  - `k_c2s || k_s2c || k_confirm = HKDF-SHA256(ikm = shared || PSK, salt, "StreamWise v1 keys", 96 B)`；
  - `F = HMAC-SHA256(k_confirm, SHA-256(HELLO payload) || canonical JSON of WELCOME without F)`；客户端发送加密消息前先验证 F；PSK 错或握手篡改立即失败 `key confirmation failed`；服务端在第一条加密请求认证失败时回明文 `ERROR 403` 并关闭连接。全部使用 `cryptography`/OpenSSL 标准原语。
  - **Transcript binding**：salt 覆盖完整 HELLO 及双方公钥/nonce；F 覆盖 WELCOME 全部字段，改视频列表、剥离加密提议都会破坏密钥或 F。
- **记录层**：
  - 96-bit nonce = 4 字节方向标签 + 64 位消息计数器；TCP 有序与顺序回复保证双方计数器同步，无需在线路发送计数器；
  - AAD 为头部中除 CRC 外的 12 字节字段（magic、version、含加密位的 type、request_id、payload_length），改 request_id 或消息类型都会认证失败；
  - CRC-32 对密文计算，Lua dissector 无密钥也能校验；≥256 KiB 负载放工作线程加解密，不阻塞事件循环/shaping 计时；
  - 握手后明文消息（除拒绝错误密钥的明文 ERROR）视为协议错误。
- **模式**：服务端 `off | optional（默认）| required`；required 时明文客户端收 `ERROR 426`；off 时要求加密的客户端失败 `server did not accept encryption`；`--encrypt`（匿名加密）或 `--psk-file`（含认证）。`sessions` 表记录 `none`、`AES-256-GCM`、`AES-256-GCM+PSK`。
- **验证与开销**：
  - 20 个 tests 覆盖双向正确性、每连接新密钥、密文/tag 翻位、改头、重放/乱序/反射、错 PSK、改 WELCOME、畸形 offer、TCP 中继捕获不到明文、required 拒绝明文 426、明文请求注入等；
  - CPU：最大 1080p/8000k 分片约 4.98 MB，加密 1.54 ms、解密 0.91 ms；最小 240p 为 0.17/0.06 ms；完整握手 139 µs、+372 B；
  - 带宽：每消息 +16 B tag，36 片整场约 +1.6 KB（对比 13–180 MB 视频）；tag 占分片 0.0003%–0.0043%；
  - 无 shaping loopback：明文 500 MB/s（4.0 Gbit/s）→加密 425 MB/s（3.4 Gbit/s，−15%），仍是最高档码率约 400 倍；
  - QoE：`experiments/encryption.toml` 重跑默认评估 18 对会话，18/18 的平均码率、卡顿次数、总卡顿时间、切换次数完全相同；QoE/片最大差 0.005；启动平均 +1.6 ms。
- **局限**：密文长度 = 明文 +16 B，可做流量分析推知档位；无 PSK 时匿名密钥交换不抗主动 MITM；握手客户端名/视频列表仍明文；生产部署更适合 TLS+证书。

#### B. E-03 Sliding-window chunks

**海报内容**

- 窗口状态图：`window [base, base+W): W = 16 chunks × 64 KiB`；颜色图例：绿色 delivered（窗口前已交付）、琥珀 base（窗口起点）、橙色 held（乱序暂存）、蓝色 in flight（在途）、浅灰 free（未请求）。
- 正文：`GET_CHUNK`/`CHUNK`；pipelined；selective repeat 只重传因连接失败丢失的 chunk；后台重连；有界内存 `W × chunk = 1 MiB`；乱序 chunk 存放在有界重组缓存并按序释放。
- 结果框：20 Mbps / 100 ms RTT 下 W=8 把 goodput 从 4.2 提升到 17.1 Mbps（模型误差 within 0.9）；10 分钟流每 10 s 重置：窗口播完 **120/120** 分片、0 卡顿、经历 57–114 次重连；分段传输在第一次重置即失败（5/120）。
- 底部图注：两个扩展都不改流式循环：相同 5 s 分片、播放时钟、ABR 状态与日志；加密只加 16 字节 tag，窗口以 chunk 重试替代整片重试。

**展开讲解**

- **动机**：TCP 窗口只在单连接内有效；分段传输有三个局限：① 连接重置/NAT 超时/切换会终结会话，在途整片丢失；② 重试单位是整片（5 MB 下到 90% 失败也要重头下）；③ 单连接不能分散到多路径。应用层窗口将单位降为 chunk、chunk 可走任意连接、接收端按序重组。
- **协议**：`GET_CHUNK`（9）负载 `!QI` 8 B offset +4 B length+UTF-8 文件名；`CHUNK`（10）≤1 MiB；每连接 reader 队列最多 256 个请求，严格按序回复，超过由 TCP 流控反压；非法范围 `ERROR 416` 且连接保持可用；与加密兼容；服务端逐 chunk 记录含 `chunk_offset`。
- **接收窗口**：窗口 `[base, base+W)`，base 为首个未按序交付块；仅窗口内可请求；重传优先；请求发往在途请求最少的连接；乱序块入重组缓存，base 到达后连续段交付并滑动窗口；在途+暂存 ≤ W，乱序内存 ≤ W×chunk =1 MiB，与流长无关；按（文件名, 偏移）寻址不会序号回绕。
- **选择性重传与重连**：连接错误/超时/坏帧/解密失败时仅该 chunk 回重传队列，后台关闭重建该连接，其他连接继续；退避 0.1 s 起步倍增到 5 s，单连接连续 8 次失败才放弃，所有连接放弃才会话失败；404/416 应用错误不重试。ABR 仍每片一个吞吐样本（首请求到末 chunk 完成），接口不变。
- **吞吐模型**：`T = RTT + S/C + (n−1)·max(0, (RTT+L/C)/W − L/C)`；BDP 所需的窗口 ≈ BDP 的 chunk 数 +1：20 Mbps、100 ms RTT 下 BDP=250 kB ≈ 4 个 64 KiB chunk+1，所以 W=8 已足够；默认 W=16 覆盖约 400 ms RTT。即使满窗口，100 ms 下也只有 17.1 而非 20 Mbps，因为每片边界付一个 RTT（ABR 等最后吞吐样本才选下一片）。模型与实测误差 ≤0.9 Mbit/s；W=1 停等在 100 ms 只有 4.2 Mbps。
- **故障实验**：`bbblong` 前 10 分钟 120 片，4 Mbps BBA，服务器 `--reset-after-s` 定时重置连接；不加故障 segment/window 均完成 120 片 0 卡顿；每 30 s 重置 segment 首重置即失败（8 片，丢 17%），window 1/2 连接均完成 120 片 0 卡顿，19/38 次重连，丢 0.25%/0.49%；每 10 s 重置 segment 首重置即失败（5 片，丢 32%），window 1/2 连接完成 120 片 0 卡顿，57/114 次重连，丢 0.76%/1.30%；平均码率约 3645–3708 kbps，QoE/片约 3.0。选择性重传便宜：一次重置只丢在途约 39 KB（未发完 chunk + socket 缓冲）；重连只需 TCP 握手 + HELLO/WELCOME + 退避，ABR 保 12–20 s 缓冲，播放不接近枯竭。
- **单/多连接**：同一接入链路（`client` 作用域）下第二条连接不增加总带宽，且每条连接独立重置使总重置/丢失翻倍，所以 2 连接重连 114 vs 57；多连接收益要在不同路径（Wi-Fi+蜂窝），当前连接池都连同一服务器地址，路径选择是未做的 E-04。
- **测试**：`tests/test_window.py` 15 个测试覆盖 chunk 编码、流水线有序、并发共享一个 RTT、乱序重组/去重、1–64 窗口/1–3 连接字节一致、在途≤W、峰值重组<W、应用错误传播、0.15 s 重置恢复、20 ms RTT 下 W=8 比停等快 3 倍、`client` shaping 总速率不翻倍、加密+窗口会话过重置、模型极限。

---

### 08 Conclusions & limits（结论与局限）

#### 海报内容

- 导语：One shared core makes every system comparable.
- 结论段：两自适应规则在 1–8 Mbps 避免卡顿，fixed 720p 在 1 Mbps 冻结高达 62% 观看时间、8 Mbps 浪费 5–6 dB；BBA 用已存缓冲吸收骤降；Q-learning 通过更短的左尾将留出 3G trace 上会卡顿会话比例减半；真实系统中 9 个场景平均 QoE/片 Q-learning 最高（0.833 vs 0.570 与 0.300）；加密与窗口传输在不改流式循环的前提下增加安全性与容错。
- QoE 公式框：
  `QoE = Σ q(R_k) − 8 T_stall − 8 T_startup − Σ |q(R_k) − q(R_{k−1})|`
  注：q(R) 单位 Mbit/s；1 秒卡顿代价等于 1 秒最高画质收益。
- Limits：带宽与 RTT 在发送端仿真（无真实丢包）；Q 表绑定单一码率阶梯；滑动窗口位于 TCP 之上、每片边界多付一个 RTT；没有 PSK 时加密不认证（不抗主动 MITM）。

#### 展开讲解

- **QoE 逐项**：
  - `Σ q(R_k)`：每片质量收益，按实际选档码率（Mbit/s）计；
  - `−8 T_stall`：卡顿惩罚，μ=8 等于最高档码率，卡 1 秒 ≈ 少放 1 秒最高画质；低带宽场景常出现负 QoE 就是启动/卡顿惩罚按秒乘 8 所致；
  - `−8 T_startup`：启动等待惩罚（μ_s=8）；
  - `−Σ|q(R_k)−q(R_{k−1})|`：切换/振荡惩罚，防止相邻档抖动（BBA 在 2 Mbps 虽 PSNR 更高但 QoE 略低的原因）。
  - 报告按 QoE/片展示便于不同长度比较；单元测试保证 Q-learning 每片奖励求和等于会话 QoE。
- **共享核心总结**：5 s 对齐媒体网格与 16 字节信封是稳定底座；`PlaybackModel` 是所有指标的唯一裁判；ABR、加密记录层、窗口传输都是可插拔边界。扩展每次只替换一个组件，对比公平。
- **局限与未来工作**：
  1. 应用层发送端仿真：token bucket + `--delay-ms` RTT；loopback 无真实丢包，TCP 自身丢包恢复未受考验；可用 `tc netem` 或真实跨机网络/真实 RTT 丢包重跑核心实验；
  2. Q 模型与 `bbb` 阶梯绑定，换内容需重训；硬分箱边界敏感（4.0 Mbit/s 案例），DQN 等函数逼近可平滑，仿真/评估工具已支持；跨片预取可隐藏每片一个 RTT；
  3. 窗口在 TCP 之上而非替代 TCP 恢复；多连接未做真实多路径选路（E-04）；
  4. 加密无 PKI，流量分析侧信道，无 PSK 不抗 MITM；部署级应用 TLS+证书；客户端名/视频列表握手明文；
  5. 真实系统样本小（9 场景等），统计结论主要基于 342 条留出仿真 trace，仿真器经 60 场真实会话验证；
  6. 其他未做扩展：E-04 动态路径优化（25 分）、E-05 自选开放题（未提案）。已完成 E-01（25）+ E-02（10）+ E-03（15）=50 分，bonus 上限 25，后两项是部分失分保险。

---

## 六、关键数字与参数速查表（答辩前速记）

### 1. 媒体与默认参数

| 项目 | 值 |
| --- | --- |
| 源视频 | Big Buck Bunny 1080p 30 fps，0:30–3:30 共 180 s（36 片 × 5 s） |
| 码率阶梯（标称 / 实测 / PSNR） | 240p 400k / 0.60M / 35.06；360p 800k / 0.99M / 37.66；480p 1.2M / 1.38M / 39.74；720p 2.5M / 2.65M / 43.41；1080p 5.0M / 5.04M / 49.19；1080p 8.0M / 7.97M / 51.55 |
| 分片/GOP | 5 s = 150 帧，固定 GOP，每片首帧 IDR，帧号切分，TS discontinuity，连续时间戳 |
| 客户端 | buffer 上限 30 s；下载门限 25 s；起播缓冲 5 s 媒体 |
| Throughput ABR | 最近 5 个吞吐调和平均 × 0.9 安全系数 |
| BBA-0 | reservoir 10 s，cushion 14 s（上阈值 24 s），相邻档滞回 |
| Fixed 基线 | `fixed:3` = 720p，实测 2.65 Mbps，PSNR 43.41 dB |
| Q-learning | 4 特征 × 3,234 状态 × 6 动作；γ=0.90；α 下限 0.005；ε 1→0.02（前 80%）；400k episodes；seed 1；未见状态回退 BBA |
| 协议 | 16 B 头：2+1+1+4+4+4；请求 ≤4 KiB、响应 ≤256 MiB；chunk ≤1 MiB；CRC-32 |
| Token bucket | 写块 ≤16 KiB；桶 32 KiB；作用域 connection / client / global |
| 加密 | X25519 + HKDF-SHA256 + AES-256-GCM；96-bit nonce = 方向+counter；16 B tag；AAD=头部 12 B 字段；PSK 可选；模式 off/optional/required |
| 窗口 | 默认 W=16、chunk 64 KiB；乱序缓存上界 W×chunk=1 MiB；退避 0.1 s→5 s；连续 8 次失败放弃单连接 |
| 测试/工具 | 63 pytest；20 crypto tests；15 window tests；GitHub Actions + ruff；Wireshark Lua |

### 2. 关键结果

| 结果 | 数字 |
| --- | --- |
| 恒 1–8 Mbps 卡顿 | throughput 与 BBA 全 0%；fixed 720p 61.8%（1M）、24.4%（2M）、0%（4/8M） |
| 恒 1–8 Mbps PSNR | throughput 35.06→48.93 dB；BBA 37.24→49.94 dB；fixed 恒 43.41 dB |
| 恒 1–8 Mbps 平均码率 | throughput 0.40/1.18/2.44/4.87；BBA 0.74/1.69/3.40/6.89；fixed 恒 2.50 Mbps |
| 恒 1–8 Mbps QoE/片 | throughput −0.156/0.877/2.244/4.674；BBA −0.112/0.819/2.577/6.613；fixed −64.714/−11.662/1.883/2.191 |
| Drop 8→1（t=60s） | 卡顿次数 throughput 5 / BBA 0 / fixed 17；卡顿率 8.46/0/44.66%；PSNR 42.55/42.50/43.41；QoE −1.335/2.438/−30.092；真实系统 Q-learning 卡 1 次 |
| Fluctuating | 三算法 0 卡顿；throughput 2.57 Mbps/43.56 dB/QoE 2.041；BBA 3.61/45.56/2.530；fixed 2.50/43.41/1.795 |
| Q-learning HSDPA 留出 142 条 | QoE/片 −0.514（−0.620 / −1.320）；曾卡顿会话 29.6% vs 52.8/61.3%；卡顿率 1.44 vs 1.77/3.32%；Worst decile −2.80 vs −3.39 / −5.33 |
| Q-learning 合成留出 200 条 | QoE/片 1.246 vs 0.972 / 1.065；曾卡顿会话 21.0% vs 37.5/44.5% |
| Q-learning 真实系统 9 场景均值 | QoE/片 0.833 vs throughput 0.570 vs BBA 0.300 |
| 仿真器验证 | 60 场重放：17/18、13/15、22/27 码率与切换数一致；中位 \|ΔQoE/片\| ≤0.0006；最大 0.011/0.137/0.484 |
| 加密 | 18/18 加密会话 ABR 决策相同；QoE/片最大差 0.005；启动平均 +1.6 ms；最大片加密 1.54 ms/解密 0.91 ms；每消息 +16 B；整场约 +1.6 KB；无 shaping 4.0→3.4 Gbit/s（−15%）；握手 139 µs、+372 B |
| 窗口 RTT sweep（20 Mbps，100 ms） | W=1 4.2、W=2 8.2、W=4 15.3、W=8/16/32 17.1 Mbit/s（整片单请求 17.1）；模型误差 ≤0.9 Mbit/s；W=16 覆盖约 400 ms RTT |
| 10 分钟重置实验（每 10 s） | segment 首重置失败（播 5 片，丢 32% 字节）；window 1/2 连接均播完 120 片、0 卡顿，57/114 次重连，丢 0.76%/1.30% 字节 |
| 其他 | 63 tests；shaping 均值误差 <1%；抓包 41 条消息、18 对 GET_SEGMENT/SEGMENT |

### 3. 复现/演示命令

```bash
scripts/demo.sh                                  # 3 clients, shared 30→4→30 Mbps link
pytest && ruff check src tests
streamwise-experiment run experiments/default.toml --out results/default
streamwise-experiment report results/default
streamwise-sim evaluate --abr throughput --abr buffer --abr qlearning --reference qlearning
streamwise-sim validate results/default
streamwise-experiment run experiments/encryption.toml --out results/encryption
streamwise-experiment crypto-bench
streamwise-experiment window-bench
scripts/capture.sh 9000 logs/session.pcapng
tshark -X lua_script:tools/wireshark/streamwise.lua -r logs/session.pcapng -Y streamwise
```

---

## 七、可能被提问的问题与参考答案

> 回答策略：先一句话结论，再补关键机制/数字；不会的诚实说边界，并说明为什么这样设计/后续怎么做。

### A. 选题与总体

**Q1. 用一句话介绍 StreamWise。**
A：基于自定义 TCP 协议的分段流媒体传输系统：6 档码率、5 秒对齐的分片，服务端按带宽 trace 限速发送并记日志；客户端用权威 `PlaybackModel` 播放，通过可插拔的吞吐/BBA/Q-learning ABR 在波动下选档；扩展还有端到端 AES-GCM 加密和抗连接重置的滑动窗口传输。核心不变量是“质量可随分片变，但解码、播放节奏与卡顿记账不变”。

**Q2. 必做和扩展各完成了什么？扩展分值怎么算？**
A：必做全完成：FFmpeg 多码率 5 s TS 分片与 manifest、并发 TCP 服务器与 SQLite 日志、客户端动态请求/ffplay/缓存清理、吞吐与 BBA 规则 ABR、带宽对比（卡顿率/PSNR/QoE）、Wireshark 抓包与设计/测试/手册。扩展 E-01 智能 Q-learning ABR（25 分）、E-02 AES 加密（10 分）、E-03 滑动窗口（15 分），合计 50 分；bonus 上限 25，后两项是部分失分保险；E-04 动态路径优化和 E-05 自选开放题未做（E-05 提案截止已过）。

**Q3. 为什么选 Python 而不是 C？性能够吗？**
A：作业允许 Python/C，Python 最快打通 FFmpeg、asyncio、SQLite、cryptography 与分析绘图；性能瓶颈是码率不是 Python：单线程 asyncio 并发服务 3+ 客户端无压力，实验并发 15–18 客户端进程全部完成；最大 4.98 MB 分片加密仅 1.5 ms；Q-learning 仿真器每片约 12 µs，40 万 episode 约 6 分钟。若做极限包处理或内核研究 C 更合适，但本课程目标下 Python 工程/复现收益更大。

### B. 媒体、协议与系统

**Q4. 为什么 5 秒分片、6 档码率？为什么能无缝切档？**
A：5 s 是作业建议，也是起播（一片即 5 s 缓冲）与 ABR 响应延迟的折中；180 s=36 片。6 档从 240p/400k 到 1080p/8000k 覆盖实测 0.60–7.97 Mbps，含 240p 是为让 1 Mbps 有可持续档位，含两档 1080p 是给高带宽留质量上限。无缝切换依赖固定 GOP=150 帧、每片首帧 IDR、时间戳连续且首包 TS discontinuity、按帧号切分并由 ffprobe 校验；测试混拼不同档位零错误解码。

**Q5. 为什么不直接用 HTTP 分段（HLS/DASH），而自己写协议？**
A：课程目标本身是设计并实现自定义 TCP 分段协议、消息格式、交互时序并用 Wireshark 分析；自定义 16 字节信封支持 request_id 流水线、长度边界、CRC、type bit7 加密扩展，Lua dissector 清晰展示字段。HTTP/DASH 更成熟，但会把协议设计考点藏进现成库；我们的 manifest/分片思路与 DASH 相通。

**Q6. 需求头部草图有 flags 字节，海报头是 16 字节无 flags，符合要求吗？**
A：需求 P-01 是“例如”示意；实现采用等价固定 16 字节头：magic 2B、version 1B、type 1B、request_id 4B、payload_length 4B、payload_crc32 4B；加密标志在 type bit7（0x80），没有单独 flags；按 P-02 加入 CRC-32；`design.md`、`protocol.py` 与测试逐字节一致。

**Q7. TCP 已有校验和，为什么还要 CRC-32？加密后 CRC 还有用吗？**
A：TCP 保证字节流传输，应用层还需消息边界、请求关联和端到端完整性；CRC-32 便宜，能在解析大负载前发现传输/内存错误，也让抓包工具可见。加密后 CRC 对密文计算，仍可测传输损坏，Lua dissector 无密钥也能核对；密码学认证由 16 B GCM tag 完成（同时认证密文和 AAD 头部字段）。

**Q8. 为什么支持请求流水线但服务端严格按序回复？慢客户端会阻塞别人吗？**
A：流水线让一次 RTT 预发多请求（滑窗尤其依赖），reader task 每连接最多排队 256 请求并由 TCP 流控反压；严格按序回复让响应消费和重组简单可靠，request_id 可回显校验；加密的隐式消息计数器也依赖连接内有序（响应有序）。服务端每连接独立 asyncio task，慢或坏客户端只阻塞自己，测试用垃圾输入、在途断连、空闲连接验证不影响并发客户端。

**Q9. 文件名会不会路径穿越？畸形输入怎么处理？**
A：服务端用严格正则解析 `{video}-{height}p-{kbps}k-{seq}.ts`，再从 manifest 查真实路径和大小；`../` 不匹配，按错误返回；启动时校验每个 manifest 分片存在且大小精确；坏 magic/CRC/超长/截断回 `ERROR 400` 并只关闭该连接；测试注入路径穿越、坏帧、不可能长度、突然断连、三客户端并发。

**Q10. PlaybackModel 为什么必要？“5 s 启动”为什么实验启动延迟有的才 2.5 s？卡顿率怎么算？**
A：直接依赖 ffplay 或任务唤醒会有 GUI/调度抖动，`PlaybackModel` 按真实时间推进媒体时间，精确记录播放头耗尽与到达时刻，截止时间链式衔接不漂移，headless 也用同一时钟。5 s 启动指攒够 5 s 媒体时长，不是等 5 s 墙钟；1 Mbps 下首片约 2.5 s 下完所以启动延迟可小于 5 s（fixed 720p 首片大，11.1 s）。启动不计入 stall；卡顿率 = `T_stall/(T_play+T_stall)`；启动延迟从首个分片请求到播放开始。

**Q11. 缓存怎么清理？多客户端会不会互相删文件？**
A：每会话独立 `download/<session-id>/`，先写临时名再 rename；分片等播放模型和 feeder 都释放后删除；退出（正常/失败/Ctrl-C）等待在途写后只删自己目录，`download/` 空了才移除；测试断言每场结束 `download/` 不存在，三客户端并发互不干扰。

**Q12. 海报上的抓包证据具体说明了什么？**
A：`streamwise.lua` 让 Wireshark 3.x/4.x 解码协议；loopback 掉带宽抓包解出 41 条消息（握手、manifest、18 对 GET_SEGMENT/SEGMENT、BYE），按 1 s 分箱 TCP payload 在 60 s 附近从 ~8 Mbps 降到 ~1 Mbps，与 `traces/drop.txt` 一致；客户端约 54.65 s 请求 1080p/8000k-16，69.29 s 请求 1080p/5000k-17，与 ABR 日志一致；证明线路上真实按协议交互、限速有效。

### C. ABR 与实验

**Q13. 吞吐型与 BBA-0 各优缺点？为什么恒 2 Mbps BBA PSNR 更高（40.83 vs 39.66）但 QoE 略低（0.819 vs 0.877）？**
A：吞吐型用最近 5 次调和平均×0.9，稳态保守稳定（恒带宽最多首片后切一次），但历史窗口有记忆，遇骤降响应慢；BBA 只看缓冲，用已存余量换高档，链路速率落在两档间会滞回振荡。恒 2 Mbps 时 BBA 在 480p/720p 间振荡 16 次（吞吐型 1 次），切换惩罚抵消质量增益，所以 QoE 略低。海报 05 节表 1 展示这一权衡：BBA 在 1/4/8 Mbps 的 QoE 最高，2 Mbps throughput 0.877 略胜 0.819，但 PSNR BBA 更高。

**Q14. 8→1 Mbps 突降时吞吐型为什么连续卡 5 次？BBA 为什么 0 次？**
A：60.3 s 吞吐型仍请求掉带宽前的 1080p/5000k seq 17，下载耗时 25.5 s，几乎吸干 25 s 缓冲仍卡 0.5 s；之后最近 5 个吞吐样本仍有 4 个旧 8 Mbps 值，调和平均缓慢下降，seq 18–21 依次 720p/480p/480p/360p，每个下载都长于 5 s 播放时长，又卡 10.8/2.1/2.6/0.6 s，直到 seq 22 降到 240p 恢复。BBA 掉带宽前已攒约 25 s 缓冲，先维持高画质消耗，跌破 10 s reservoir 后直降 240p，并在 240p/480p 间把缓冲维持 9–12 s，因此 0 卡顿。Q-learning 有趋势特征（最近下载 ÷ 估计 <0.75 判下降），真实 drop 场景只卡 1 次。

**Q15. 固定 720p PSNR 始终 43.41 dB，比 1 Mbps 自适应还高，为什么说它差？PSNR 和 QoE 什么关系？**
A：PSNR 只衡量解码帧相对源画质保真度，不惩罚卡顿/启动。固定 720p 需 2.65 Mbps 实测，在 1/2 Mbps 卡顿率 61.81%/24.43%（卡 35/30 次），体验差；4/8 Mbps 又不卡但浪费带宽、PSNR 比自适应低 5.5–6.5 dB。QoE 把每片质量收益、卡顿时间、启动时间、切换跳变线性组合，μ=8 使 1 s 卡顿代价=最高档 1 s 质量，才能体现“宁降质不卡顿”。

**Q16. PSNR 具体怎么算？240p 和 1080p 源分辨率不同怎么比？**
A：每档连续分片解码 → bicubic 上采样到 1920×1080，源同段用 Lanczos 重采样到 1920×1080，逐帧算 MSE；按 5 s 分片聚合平均 MSE 再算每片 PSNR，存 `quality.json`（同时记录 mean-of-MSE 与 mean-segment-PSNR 两种聚合，报告写明用哪种）；会话 PSNR 是实际播放片段的每片 PSNR 平均。统一到显示分辨率比较反映 1080p 屏幕实际感知画质。

**Q17. 实验每配置只跑一次可信吗？带宽怎么模拟？有什么局限？**
A：服务端应用层 token bucket 精确积分分段常数 trace（connection 作用域每连接独立，时钟从连接起算），实测均值与配置误差 <1%（小超出源于 32 KiB 初始突发），loopback 无额外丢包/抖动；BBA 10/14 在两个独立实验重跑 5 个共有场景指标逐项一致。局限：发送端应用层限速，RTT 只是 `--delay-ms` 逐请求延迟，不能替代内核级 TCP 丢包/拥塞行为（可用 `tc netem` 扩展）；单视频内容复杂度固定。

**Q18. 海报 05 节的几张表分别补充了什么信息？**
A：表 1 给出恒定 1/2/4/8 Mbps 下每片 QoE（括号为平均码率），把“质量 vs 平滑度/卡顿”的综合权衡量化，尤其说明 2 Mbps throughput QoE 略优于 BBA（切换代价）、4/8 Mbps BBA QoE 更高（利用缓冲换质量）；表 2/表 3 给出 drop 与 fluctuating 两个非恒定场景的完整指标（平均码率、PSNR、卡顿率、卡顿次数、QoE），补足曲线只展示恒定链路的空白；说明框解释吞吐型滞后机制与 BBA 振荡代价。

**Q19. Fluctuating 场景结论？**
A：会话内 1.5–9.3 Mbps 波动，三算法均 0 卡顿；BBA 平均码率 3.61 Mbps/45.56 dB/QoE 2.530 最高（9–26 s 缓冲扛低谷）；throughput 2.57/43.56/QoE 2.041（6 次切换，多 720p）；fixed 碰巧适配但 QoE 最低 1.795。

### D. Q-learning

**Q20. Q-learning 到底学到什么？为什么能赢规则基线？**
A：风险感知策略：4 个离散特征（上一档、buffer、最近 3 次吞吐调和平均、最近一次吞吐 ÷ 估计的趋势）在 6 档中选动作，奖励为每片 QoE（卡顿/启动惩罚重、切换有罚）。趋势特征让它在链路刚下降一片就保守，不必等 5 个样本；不盲目追高码率，留出 3G trace 上把“曾卡顿会话比例”从 52.8%/61.3% 降到 29.6%，QoE/片 −0.514 最好（−0.620/−1.320），左尾明显改善。不是每条 trace 都赢，而是避免基线崩盘场景。

**Q21. 状态为什么是 3,234？为什么表格 Q-learning 不用 DQN？换视频怎么办？**
A：7（6 档+首个 none）×11（buffer 0–25 s，2.5 s 步长）×14（13 个对数吞吐分箱 + 无测量）×3（趋势下降/稳定/上升）=3,234，×6 动作。作业推荐表格 Q-learning，样本效率高、可解释、易调试、训练可控，奖励和会话 QoE 一致可单测；局限是硬分箱边界敏感（4.0 Mbps 边界造成真实/仿真最大差异 0.484）。DQN 可作后续，仿真/评估工具已支持；Q 模型与 `bbb` 阶梯绑定，换 manifest 会拒绝运行，需重训（固定种子可复现）。

**Q22. 怎么证明仿真器可信、没有过拟合？提升统计显著吗？**
A：先把 3 个真实实验 60 个会话重放进仿真器，码率/切换数 17/18、13/15、22/27 完全一致，`|ΔQoE/片|` 中位 0.0004–0.0006，最大差异来自阈值刀锋决策。防过拟合：训练/验证/测试严格划分（HSDPA 102/25/142，合成 1000/100/200）；超参、域平衡、seed、快照选择只看验证集，测试集一次评估。统计上 4 组配对中 2 组 95% CI 不含 0（HSDPA vs BBA +0.807；Synthetic vs throughput +0.275），另两组为正但 CI 跨 0；三种子都赢两基线，最差十分位都明显好于基线，所以结论是“平均 QoE 与风险左尾更优且跨种子稳健”，不是每条 trace 都更好。

**Q23. 真实系统 9 个场景结果如何？为什么 05 节没有 Q-learning？**
A：05 节是必做规则 ABR（throughput/BBA/fixed）的主评估 sweep；Q-learning 作为 E-01 单独在 06 节评估，真实系统跑 6 标准场景 + 3 条 HSDPA trace 共 9 场景，平均 QoE/片 Q 0.833 最高（throughput 0.570、BBA 0.300），且无明显崩盘：drop 只卡 1 次（throughput 5）、tram_3 只卡 1 次（BBA 10）。9 场景样本不足以单独支撑统计推断，统计结论基于 342 条留出仿真 trace，经 60 场真实重放验证一致性；真实实验作为机制在真实进程/计时下成立的工程验证。

**Q24. 海报 06 节柱状图与表格里的“Worst decile”是什么？和“左尾更短”什么关系？**
A：Worst decile 是一条 session 中最差 10% 分片的平均 QoE；在 142 条留出 HSDPA trace 上 Q-learning −2.80，明显好于 throughput −3.39 和 BBA −5.33。它和柱状图“曾卡顿会话比例 29.6% vs 52.8%/61.3%”一起支撑“shorter left tail, not a higher median”：典型 trace 中各算法中位表现接近（甚至 Q 略低质量以求稳），但坏 trace/坏分片被拉回，因为避免卡顿的收益远大于略降档损失。完整 CDF 在 `docs/figures/qlearning-cdf.png`，海报用更易远读的柱状图+结果表替代展示。

### E. 扩展与工程

**Q25. 加密为什么选 X25519 + HKDF + AES-256-GCM？握手明文？重放/篡改怎么防？**
A：X25519 临时密钥提供每连接新密钥/前向安全；HKDF-SHA256 派生双向独立密钥及确认密钥（PSK 可选混入）；AES-256-GCM 是 AEAD，机密度+完整性一次完成且快（最大片 1.5 ms）。HELLO/WELCOME 必须明文协商参数/交换公钥 nonce；transcript binding（salt 覆盖 HELLO/公钥/nonce，F 的 HMAC 覆盖 WELCOME）与 key confirmation 防握手篡改与主动 MITM；无 PSK 时匿名密钥交换不抗 MITM（已列局限）。重放/乱序/反射靠每方向独立密钥 + 96-bit nonce（方向+counter，TCP 有序保证同步），计数器不同 tag 校验失败；头部 12 B 字段作 AAD，改 request_id/type 也失败。20 个测试覆盖篡改/重放/错 PSK/明文中继等。

**Q26. 加密开销与 QoE 影响？为什么不直接用 TLS？**
A：最大 4.98 MB 分片加密 1.54 ms/解密 0.91 ms，占 5 s 播放 0.03%；每消息 +16 B tag，36 片整场约 +1.6 KB；握手 139 µs/+372 B；无 shaping loopback 4.0→3.4 Gbit/s（−15%），仍是最高档码率约 400 倍，瓶颈是链路带宽。QoE：18/18 加密会话与明文对照 ABR 决策完全相同，QoE/片最大差 0.005，启动平均 +1.6 ms。不用 TLS 是本课程自定义协议 E-02 扩展要把握手/记录层完整实现并验证；生产部署优先 TLS+证书；也诚实列出流量分析（密文长度泄露档位）与无 PKI（无 PSK 无认证）局限。

**Q27. TCP 已有滑动窗口，为什么还要应用层窗口？选择性重传怎么工作？**
A：TCP 窗口只在单连接内；分段传输三局限：重置/NAT 超时/切换终结会话并在途整片丢失、重试单位整片、单连接无法分散多路径。应用层窗口把单位降为 64 KiB chunk：窗口 `[base, base+W)` 限制在途+暂存 ≤W（默认 W=16，乱序内存 ≤1 MiB，与流长无关），按（文件名, 偏移）寻址不回绕；某连接故障仅把在途 chunk 放回选择性重传队列，后台 0.1→5 s 退避重连（单连接连续 8 次失败放弃，所有连接失败才会话失败），其他连接继续；404/416 不重试。不是替代 TCP 丢包重传，而是补充跨连接/跨重置故障域。10 分钟每 10 s 重置，窗口播完 120 片 0 卡顿（1/2 连接 57/114 次重连，丢字节 0.76%/1.30%），分段首重置即失败（丢 17%–32%）。

**Q28. 窗口 W 怎么选？为什么 2 条连接在故障实验没更快反而重连更多？**
A：模型 `T = RTT + S/C + (n−1)·max(0, (RTT+L/C)/W − L/C)`；窗口要覆盖 BDP：20 Mbps/100 ms 下 BDP=250 kB≈4 个 64 KiB chunk，W=8 饱和 goodput 17.1 Mbps，更大无收益；默认 W=16 覆盖约 400 ms RTT。即使满窗口单连接每片仍付一个 RTT（ABR 等最后吞吐样本才决定下一片），所以 17.1 而非 20；W=1 停等只有 4.2 Mbps；模型误差 ≤0.9 Mbps。2 条连接没更快是因为 `client` shaping 作用域让同客户端名共享一个 token bucket（同接入链路固定总带宽），而每连接独立重置计时器，总重置/在途丢失翻倍（重连 114 vs 57）；多连接收益在不同路径才有，当前连接池同服务器地址，路径选择属未做 E-04。

**Q29. 现场 Demo 怎么展示 3 客户端和突降带宽？**
A：`scripts/demo.sh` 用 `--shaping-scope global` 服务器（trace `demo_shared.txt`：30→50 s 骤降 4→110 s 恢复 30 Mbps）和三客户端窗口：client1 吞吐型有声、client2 BBA、client3 `fixed:3` 固定 720p 静音；掉带宽时两自适应客户端逐级降档继续播放，固定 720p 开始卡顿，终端逐片日志显示 level/throughput/buffer/UP/DOWN。对应必做演示 D-01/D-02；`traces/drop_recover.txt` 可作 8→1 掉带宽变更演示。

**Q30. 系统最大局限和如果再做一周会做什么？**
A：最大局限是网络仿真保真度：应用层 token bucket + `--delay-ms` RTT、loopback 无真实丢包抖动，TCP 自身恢复未受真实考验；其次 Q 模型绑定单视频阶梯且硬分箱边界敏感；窗口在 TCP 之上、每片付 RTT 边界、多连接无真实多路径选路；加密无 PKI/有流量分析侧信道。再做一周：优先用 `tc netem` 或真实跨机加真实 RTT/丢包重跑核心实验；做跨片预取隐藏片边界 RTT；补 DQN/平滑状态表示并接现有评估工具；有精力补 E-04 多地址连接与选路。

---

## 八、答辩表达小贴士

1. **先结论后展开**：每块导语可当开场句（例如 05“both adaptive rules finish with zero stalls”、06“a shorter left tail, not a higher median”、08“one shared core”），听众容易跟上。
2. **数字带口径**：PSNR 是 dB；卡顿率是 `stall/(play+stall)`；“曾卡顿会话比例”是会话百分比不是卡顿秒数；QoE/片是线性值（μ=8 Mbit/s）；Worst decile 是最差 10% 分片的平均 QoE；窗口 17.1–17.2 Mbps 是 20 Mbps/100 ms RTT 下 goodput（不同运行/取整有 0.1 差异）。
3. **诚实比全胜加分**：Q-learning 不是每条 trace 都赢（中位增益≈0，两组 CI 跨 0），但均值、最差十分位、曾卡顿会话比例跨种子稳健更好；单次真实实验靠确定性 shaping 与重复场景验证；应用层仿真、单视频模型、无 PKI 主动说明。
4. **区分规则/扩展/数据**：必做规则 ABR=throughput/BBA-0（+fixed 基线）；扩展 E-01 Q-learning、E-02 AES-GCM、E-03 滑动窗口；机制不是魔法：Q 收益来自趋势特征 + 卡顿高惩罚 QoE 奖励 + 离线仿真大量训练 + 验证集选模。
5. **现场被问到没做过的数据**：可指向 `results/` 重跑（`streamwise-experiment report`、`streamwise-sim evaluate`、`crypto-bench`、`window-bench`），或说明结论仅适用于当前 180 s BBB/当前阶梯/应用层仿真范围，不夸大泛化性。
