# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M16 沙箱镜像工具链扩容）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M11、M14、M15）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M16）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。
> M15 各节（r3.96–r3.100）已随 M16 开启入档，见 `progress-history.md`。

- **2026-12-18 r3.101**：**M16（沙箱镜像工具链扩容）插入计划**并即刻实施 T16.1。定案进 `plan.md` §9 M16 节：对 T6.3 "宁缺勿滥"基线的显式决策翻转（数据/文档/图片处理是主工作量），范围=审过的清单：apt 扩容（HTTP 客户端、归档补全、文档/媒体转换、CJK 字体、opencv 运行库）+ `yq` 用 mikefarah Go 版 + Python 30+ 包钉版；**刻意继续不装**（nc/dnsutils/iproute2 与 ADR-017 门形冲突、编译工具链、功能重叠项）连同逐条理由写进 `docs/sandbox.md` §2 的"刻意不装"表；mirror ARG 默认值烘焙进 Dockerfile（裸 `docker build` 即完整），`build.py` 注入语义随之改口（未传=Dockerfile 默认，显式空串=强制上游）。
- **2026-12-18 r3.102**：**T16.1 ✅**。落点：`sandbox/image/Dockerfile`（apt 段重写、yq 钉版层、pip 改 `-r`）、新 `sandbox/image/requirements.txt`、`app/sandbox/build.py`（语义+诊断文案）、`scripts/sandbox_build.py`（帮助文本）、`config/settings.yaml`（注释）、`docs/sandbox.md`（§2 重写三张表、§3/§4 口径）、新 `tests/unit/test_sandbox_image_contract.py`（漂移守卫）、`tests/docker/test_sandbox_image.py`（探针矩阵扩容）。hermetic 门全绿；T16.2（真机构建+docker 套件）进行中。见 §2 T16.1 行。
- **2026-12-18 r3.103**：**T16.2 验证中的机制增补：`BUILD_PROXY`**（用户定案）。构建验证确立一条 §12 同族事实：**部署到 GitHub release CDN 的可达性不可假设**，而 yq 下载层此前没有代理通道。加**仅构建期 curl** 的代理 ARG（缺省空=直连）：值走 CLI/`settings.local.yaml`（部署事实+可能含凭据，**不进跟踪文件**，note 打印时抹凭据段）；传了代理则构建命令自动带 `--network host`——默认 bridge 构建网络里 `127.0.0.1` 是构建容器自己，宿主回环代理够不着（运行期隔离不受影响，仍 `network_mode` 定死）。yq 层 curl 同时加 `--retry/--speed-limit/-C -`（公共 CDN 间歇 stall/reset 是通用形态，非某网络特有）。失败翻译表补 yq/sha256 指纹——首轮失败输出即被新指纹正确指名。落点：Dockerfile、build.py（+6 单测）、schema 字段、sandbox_build.py/Makefile、sandbox.md §3、settings 注释。

- **2026-12-18 r3.104**：**T16.2 ✅ —— M16 收官**。真机构建成功（3.13GB 镜像，apt/yq/pip 三层全过，代理路径端到端验证）；`make test-docker` 全绿。见 §2 T16.2 行。

- **2026-12-20 r3.105**：**计划外条目 —— 时间形态改址**（用户直接指令）。定案进 `plan.md` §6/§7：系统提示词彻底不读时钟（`_environment_text` 删 "Today is…" 行，`ContextBuilder` 的 `clock` 构造参数随之取消）；当前时间改由服务端在**每条持久化 user 行**（`submit` 正文与 `/steer` 便签）的 text 尾部附一行 `[Current time: YYYY-MM-DD HH:MM (UTC±HH:MM) Weekday]`（新导出 `app/agent/context.py::format_time_suffix`：服务器本地墙钟、分钟精度、固定英文星期名、零偏移写 `(UTC)`），写入即在行里 ⇒ 首次发送与所有重放逐字节相同，live==replay 守卫天然覆盖；长度校验仍针对用户原文。前端（`web/src/lib/time.ts` 镜像正则）把它从气泡文本剥掉、改为**气泡上方整栏居中**的时间戳：≤分钟精度、无星期、当天 `today HH:MM`、本年省年（月不省，`MM-DD HH:MM`），与上一条 user 行间隔 ≤5 分钟则不显示；无后缀的旧行回退 `created_at`（浏览器时钟）。侧栏标题派生同步剥离。落点见 §2 同名记录。

- **2026-12-20 r3.106**：**计划外条目 —— MCP 连接空闲零流量（T11.2 契约改判）**（用户直接指令）。定案进 `plan.md` §9 T11.2 行与 `docs/mcp.md` 生命周期段：park 期间的**周期 ping 删除**（`MCPClients` 不再有 `heartbeat_s`，`ClientLike` 不再有 `send_ping`，SDK 的 `ping` 静默 filter 随之删）。理由两条都可移植：`ping` verb 在 2026-07-28 修订里已移除（只在 `mode="legacy"` 下发得出），而固定间隔探测对计费远端 MCP server 就是与需求无关的出站请求（旧缺省 15s ⇒ 空闲一台 ~5.8k 请求/天）。存活改为**按需发现**：新 `MCPClients._drop_session`（call 抛异常 ⇒ 撤 `entry.client`、撤 `entry.tools`、标 `degraded`、写 `last_error`、bump epoch、set `entry.fault` 唤醒 owner task；身份守卫=只故障于当前 `entry.client`）+ `_own` 的 park 改为等 `stop|fault` 两个事件、故障后走 base 退避。**不重放**那次调用（`tools/call` 不幂等）。代价写进合同：空闲期死掉的会话第一次调用失败、半开传输最长挂到 `connect_timeout_s`。**`mode="legacy"` 与 ADR-007 生命周期不动**（迁 auto/discover 是另一片，见 §2 记录的"不做"栏）。落点见 §2 同名记录。

- **2026-12-20 r3.107**：**计划外条目 —— `${env:}` 名单改由 `.env.example` 派生（测试门转绿）**（用户定案：名单同源、值按规则替换）。病因：`fb845e9` 给 `config/mcp.yaml` 加了一台启用的 streamable_http server 并引用 `${env:ALI_KEY}`，而 hermetic 测试门刻意不读 `.env`、改在 4 处硬写 environ 映射 ⇒ 全量 `make test` 红 113 ERROR + 25 FAILED（逐条核对：失败原因只有那一条 `ALI_KEY is not set`；HEAD worktree 基线同样红，与 r3.106 无关）。定案进 `docs/plan.md` §11：新 `service/tests/unit/hermetic_env.py` 用生产解析器 `app.core.env.read_dotenv` 取 `.env.example` 的未注释键集，值按三条规则给（凭据形状名→固定 fake；空值→非空占位，因空 `${env:}` 是 loader 拒绝；其余保留原值）；改接 `http_app.py`、`test_main_app.py`×5、`test_shipped_config.py`、`test_config_check.py`。两条守卫：`test_shipped_config.test_every_shipped_env_reference_has_a_hermetic_value`（生产函数 `loader.env_references_in` 扫 `config/*.yaml`，引用集 ⊆ 派生集）、`test_repo_hygiene.test_env_template_values_are_placeholders`（模板值必须 `<占位符>`/空——"保留原值"的安全前提）。`.env.example` 头部改写为两类 env（`env.py` 白名单 vs config 引用名）并把"others"节名改成凭据节。见 §2 同名记录。

- **当前状态（2026-12-18，M16 收官）**：**84 / 98 TODO 完成**。M16 两片全部落地（T16.1 扩容+合同、T16.2 真机验证 ✅）。下一项由用户圈定（按原序 **M12 T12.1**，hooks 执行面），开 M12 时按维护规则 3 把本文件 M16 各节移入 `progress-history.md`；T10.4b（`todo_write`）仍暂缓。跨里程碑欠账仍在册（自 M15 沿袭）：② 信任区界线；③ T12.5 的 `enabled_tool_names` 扩展与文案改口（还要并「已连 MCP 工具」）；④ T13.2 接住「加载次数/正文每轮付费」的账。手动验收项留用户：M15 的 fetch 全链（在册免卡 / 未列弹卡+session 记住 / denied 批不动）、M11 的真实 MCP server 核对。

## 2. 已完成 TODO 的实现与验证记录（M16）

### r3.107 计划外：`${env:}` 名单改由 `.env.example` 派生 —— 测试门由红转绿

- **任务要求**（用户定案）：修掉"新增一个 `${env:NAME}` 就要到处补测试 env"的结构性病因；名单从 `.env.example` 加载，值按规则给（**不**维护人工 fake 键表——"增删时一般不会注意到单元测试还要对应改"）。
- **实现**：新 `service/tests/unit/hermetic_env.py`：`read_dotenv(.env.example)`（**生产解析器**，注释/`export`/键名形状同一张嘴）取未注释键集 → `hermetic_value(name, raw)` 三条规则：① 凭据形状名（末段 ∈ CREDENTIAL_SUFFIXES，或整名裸后缀如 `PGPASSWORD`）→ `FAKE_SECRET`；② **空值** → `FAKE_BLANK`（空 `${env:}` 展开是 loader **拒绝**而非"未设"，模板笔误不该以无关 config 错误现身）；③ 其余保留模板原值。接入 4 个文件共 8 处硬写点（`http_app.py:boot`、`test_main_app.py`×5、`test_shipped_config.py:TEST_ENVIRON`、`test_config_check.py`）。
- **两条守卫（新增即实测过会红）**：`test_shipped_config.test_every_shipped_env_reference_has_a_hermetic_value` 用生产函数 `app.config.loader.env_references_in` + `parse_yaml_document` 扫 `config/*.yaml`，断言引用集 ⊆ 派生集——实测把 `ALI_KEY` 从模板注释掉后它回显 `config references ['ALI_KEY'] that .env.example does not name`；`test_repo_hygiene.test_env_template_values_are_placeholders` 断言模板每个未注释值是 `<占位符>` 或空——它是规则③的安全前提（否则有人把真 key 写进跟踪模板，就会被"保留原值"读进测试进程；原先这条只写在 `NOT_IGNORED_PATHS` 的注释里，是意图不是事实）。
- **`.env.example` 头部改口**：明确**两类 env** —— (1) `app/core/env.py` 白名单（`test_env.py` 钉）、(2) config `${env:NAME}` 引用的名字（不经 `EnvSettings`；`OPENAI_API_KEY` 两类都是，`ALI_KEY` 只属后者），并把原"--- others ---"节改成"config-referenced credentials"节 + 写明"值留占位符"的理由。
- **刻意不动**：`test_config_trust.py`（故意只给一把 key 的信任用例）、`test_ops_scripts.py`（CLI 的最小环境正是该用例的论点）、`test_sandbox_docker.py`（凭据脱敏用例，值本身是断言对象）。
- **验证**：全量 `pytest -m 'not live and not docker'` **3250 例全绿，exit 0**（修复前基线：113 ERROR + 25 FAILED，逐条核对失败原因均为同一条 `config/mcp.yaml:servers[0].headers.Authorization environment variable ALI_KEY is not set`）；`make lint` 全绿（ruff check/format、pyright 0 errors、config-check 0 error、gen-ts 无漂移）。


### r3.106 计划外：MCP 空闲零流量 —— ping 摘除、存活按需发现

- **任务要求**（用户直接指令）：rostered 远端 MCP server 不该在空闲期被连续调用；ping 既已是 2026-07-28 移除的 legacy verb，就按新标准的思路替换而非沿用。
- **实现**：`app/mcp/clients.py` —— `_Entry` 加 `fault: asyncio.Event`；`_park(entry)` 不再持 client、改为并发等 `stop`/`fault` 两个 `Event`（loser 在 `finally` 里取消并 gather 收干净，不留悬挂 task）；`call_tool` 的 `except` 走新 `_drop_session`（撤 client+撤 tools+标 degraded+`last_error`+epoch bump+`fault.set()`，然后**照旧上抛**）；`_own` 在**发布 `entry.client` 之前**消费 `fault`（故障只可能关于已发布的会话，clear 晚了就会让新会话一停上去就结束），并在 tail 处以 base 退避重连（一次死会话 ≠ server 拒绝握手，但重连再失败仍照常翻倍）；删 `heartbeat_s` 形参、`ClientLike.send_ping`、`ping is removed` 的 `filterwarnings` 与 `warnings`/`MCPDeprecationWarning` import。
- **两条边界写进合同而非暗示**：① **不重放**——`tools/call` 不幂等且会话死亡时无法断定请求是否已达 server，故失败上抛由桥报给模型（桥的既有契约不变）；② 目录随会话撤回——`bridge.build_mcp_specs` 只看 `manager.tools(name)`，其文档原话"未连接者不贡献工具"自此才真正成立（旧行为是保留陈旧目录、调用时才回"not connected"）。
- **验证**：`tests/unit/test_mcp_clients.py` 12 例绿（原 ping-death 例改写成三例：`test_idle_session_emits_no_traffic`（fake 计协议 verb 调用数，睡 0.5s 后仍为 connect 期那 1 次——"没有后台流量"只能这样钉）、`test_call_failure_drops_session_and_reconnects`（异常上抛/即时 DEGRADED/目录撤回/epoch 前进/finding 一条/base 退避重建/`attempts` 仍是握手计数器=0）、`test_stale_client_failure_does_not_fault_the_live_session`）；真 SDK 的 `test_stdio_child_killed_reconnects` 改为**调用驱动**口径（先证明活着能答、SIGKILL、下一次调用抛且即时 DEGRADED、新 pid 回 CONNECTED、再调用又通）。`make test` 全量：本文件与 MCP 相关面全绿；残留 ERROR/FAILED 是 `config/mcp.yaml` 的 `${env:ALI_KEY}` 在测试环境未注入所致（r3.106 之前即如此，未在本片顺手改；**由 r3.107 修掉**）。
- **本片不做**：`httpx2` logger 静音（用户明示不改）；`heartbeat_s` 不进 `mcp.yaml`（无周期探测即无旋钮语义）；`mode="auto"`/discover 迁移与 `ttlMs` 缓存、`Client.listen()` 另片评审（`_probe.py` 的 discover 探针不吃 `read_timeout_seconds`，动它要连带解决超时预算，与 ADR-007 生命周期口径一起改）。


### r3.105 计划外：时间形态改址 —— prompt 去时钟、user 行带后缀、前端改显示

- **任务要求**：系统提示词去掉当前时间；每条用户消息末尾附加含星期的当前时间；前端显示剥离该后缀并改为气泡上方居中时间戳（分钟精度、无星期、today/当月/本年递减省略、与上条用户消息 ≤5 分钟不显示）。
- **实现**：后端 `context.py`（删时间行、`_assemble`/`_environment_text` 去 `now`、`ContextBuilder` 去 `clock`、新增 `format_time_suffix`）+ `assembly.py`（`submit`/`steer` 两处写行附后缀；校验次序不变、针对原文）+ `build_context` 的 `clock` 形参取消。前端 `time.ts`（`stripTimeSuffix`/`stampFromIso`/`formatChatTime`/`CHAT_TIME_GAP_MS`）+ `transcript.ts`（`PlainItem.stamp/timeLabel`、列表尾 `stampUserTimes` 一遍、`buildTranscript` 注入 `now`）+ `titles.ts` 剥离 + `MessageRow.tsx` 居中时间行。测试镜像正则住 `tests/unit/http_app.py`（`strip_time_suffix`，`anywhere=` 供清点数段前的行中位置）。
- **验证**：service `uv run pytest` 全量绿（新用例：`test_prompt_carries_no_wall_clock`、`test_time_suffix_spells_the_wire_format_exactly`、`test_user_rows_land_with_exactly_one_wall_clock_suffix`；受影响断言 ~18 处改走剥离 helper）；web `vitest` 346 例绿（新增 strip/format/间隔/回退/steer/标题/markup 用例）、`tsc --noEmit`/`eslint`/`prettier --check` 绿。文档同步：plan §6 message 行时间契约、§7 两端点行、architecture §6.4 三处。


### M16 T16.2：真机验证 —— 构建绿、全套 docker 门禁绿

- **任务要求**：§9 T16.2 行——`make sandbox-build` 与 `make test-docker` 实测绿。
- **构建**：`make sandbox-build BUILD_PROXY=<部署侧代理>` 成功（镜像 3.13GB，代理值是部署事实不入册）。验证驱动的三处机制修正：① 默认源路径确认（Dockerfile 烘焙的 mirror 默认生效，apt 层首轮即过）；② yq 下载层补 `BUILD_PROXY` 构建期 curl 代理 + 自动 `--network host`（见 r3.103），curl 加 `--retry/--speed-limit/-C -`；③ `describe_build_failure` 补 "No matching distribution" 指纹（**可用性**失败——索引可达但不提供某钉版——旧指纹会漏判成通用失败），相应钉版调整至索引可解析的自洽集（终态见 requirements.txt）。
- **探针**：`test_sandbox_image.py` 42 例全绿——新 CLI 版本探针、pip 分组 import 冒烟、yq mikefarah 方言指纹、zip/Excel 中文往返/parquet+duckdb/reportlab 写→pymupdf 读/matplotlib Agg+CJK 像素断言 五条功能回路、`--network none` 真阻断、坏 mirror 构建指名源。三条功能探针首跑失败**全是测试代码 API 误用**（calamine `get_sheet_by_index`、duckdb relation 无 `fetchone()`、matplotlib `FontProperties(fname=)` + `pymupdf` 替 `fitz` 弃用别名），修正后绿——镜像侧一次没错。
- **e2e 回归**：`test_tools_sandbox_e2e.py`、`test_tools_net_e2e.py` 全绿。
- **docker 套件代理口**：`built_image` fixture 读 `SANDBOX_BUILD_PROXY` env（未设=普通构建，CI/GitHub 可达机不受影响），设了就给该次 build 加 `--network host --build-arg BUILD_PROXY=…` 复用 yq 层缓存——本套件在代理机上跑得起来，且失败提示指名这个 env。
- **验证**：`make test`/`make lint` 全绿；`make sandbox-build`（带代理）成功；`make test-docker` 全绿。

### M16 T16.1：镜像扩容 + 合同同步 —— 三处真相一个守卫

- **任务要求**：§9 T16.1 行——Dockerfile apt 扩容、requirements.txt 新建（全钉版）、yq Go 版、注入语义改口、docs/sandbox.md 合同重写、漂移守卫、docker 探针扩容。

- **范围决定**（用户审定后落地，理由留在会话；此处只记结论与去处）：
  - **收**：curl/wget、xz-utils、zip/unzip、file、tree、less、patch、procps、sqlite3、poppler-utils、pandoc、ffmpeg、fonts-noto-cjk、libglib2.0-0t64；pip 侧数据（numpy/pandas/scipy/pyarrow/duckdb）、Excel（openpyxl/xlsxwriter/python-calamine）、图像（Pillow/opencv-headless/scikit-image/imageio）、文档（python-docx/python-pptx/PyMuPDF/pypdf/reportlab）、Web（requests/httpx/bs4/lxml/trafilatura）、格式（orjson/PyYAML/jsonschema）、可视化（matplotlib/plotly/tabulate）、工具（rich/tqdm/dateutil）、开发（pytest）。
  - **不收**（连同理由写进 `docs/sandbox.md` §2"刻意不装"表）：netcat-openbsd/dnsutils/iproute2（放宽网络档下构成绕过 ADR-017 `http_fetch` 门形的裸 socket 出网通道）、build-essential/cmake/pkg-config（清单内全部包有 cp313 wheel，运行期无网装不了需要现场编译的东西）、gawk（mawk 够用）、node/npm、xlrd（calamine 覆盖 .xls）、pdfplumber（与 PyMuPDF 重叠）、polars（与 pandas+duckdb 重叠）、aiohttp（httpx 覆盖异步）、pydantic（服务层建模，沙箱校验用 jsonschema）、ipython（exec 路径非交互）、chardet（requests 已带 charset-normalizer）、kaleido（plotly 产物走 HTML 路线）。
  - **yq 方言**：apt 源的 `yq` 是 kislyuk jq-wrapper（Debian trixie 3.4.3），与"常用"的 mikefarah Go 版语法不兼容 ⇒ Dockerfile 构建期下载 Go 二进制：`v4.55.1` 钉版 + amd64/arm64 双 SHA-256。哈希取自官方 release 多哈希账本（`checksums` 资产的 SHA-256 列，按 `checksums_hashes_order` 定位），amd64 二进制经本机下载实测比对一致；`YQ_DOWNLOAD_BASE` 供不可达 GitHub 的部署换源（不经 settings 注入，理由见 `docs/sandbox.md` §3）。
  - **版本钉版口径**：全部钉版在默认索引可解析且有 py3.13 可装 wheel（cp313/abi3/py3-none 任一，构建实测）；requests/httpx 维持 T6.3 原钉版不动（无关漂移不进本片）。
  - **注入语义**（把 mirror 默认值烘焙进 Dockerfile 后，`build.py` 旧语义失真，本片改口）：未传 ⇒ 不传 build-arg ⇒ 落 Dockerfile 烘焙默认（现为参考部署的公共镜像站，不再是上游）；`--apt-mirror ""`/`--pip-index-url ""` ⇒ **显式传空 build-arg** 走 Dockerfile 空值分支 ⇒ 上游源（make 变量测不出空串，要直接跑脚本）；`BASE_IMAGE` 空串无意义（`FROM` 不能为空），视同未传。失败诊断的空串建议按源类型条件化（base_image 不给）。
- **守卫**：新 `tests/unit/test_sandbox_image_contract.py`（hermetic，`make test` 内）——Dockerfile apt 段逐包、requirements.txt 逐钉版、yq 钉版号，三者在 `docs/sandbox.md` §2 必须逐字在位（apt 名要求反引号包裹，杜绝 "less"⊂"regardless" 类子串假阳性）。首跑即抓出两处文档缺漏（`ca-certificates`、`ripgrep` 未入表）——守卫先于人证有效。
- **docker 探针矩阵**（`test_sandbox_image.py`，T16.2 验证）：CLI 版本探针扩到新 apt 面；pip 按 6 组 import 冒烟（`import cv2` 即验 libglib 接线）；功能回路 5 条——zip 往返、Excel 中文往返（openpyxl 写→calamine 读）、parquet+duckdb 聚合、reportlab 写→PyMuPDF 读、matplotlib Agg 渲染 CJK 并**断言像素有墨**（缺字体出方框不抛错，只有像素断言抓得住）；yq 方言用版本横幅里的 mikefarah URL 做指纹。构建 fixture 超时 600s→3600s（镜像量级变了）。
- **文档同步**：`docs/sandbox.md` §2 重写为 CLI 表 + Python 表 + "刻意不装"表三块（合同=镜像里有什么+为什么没有别的）；§3 优先级列表第 1/4 条按新语义改写并补 yq 换源口径；§4 补守卫与探针矩阵一句；`settings.yaml` 注释、`sandbox_build.py` 帮助文本、Dockerfile 头注释同口径。
- **验证**：hermetic `make test` 全绿；`make lint` 全绿（ruff check/format、pyright、config-check 0 error + 既有 2 warning、gen-ts 无漂移）；合同守卫 3 例绿；build 单测 15 例绿（含新增空串覆盖/未传回退/BASE_IMAGE 空串三例）。真机部分归 T16.2。
- **交下去的账**：
  - ① pandas 钉在 3.x（与 2.x 有行为差：CoW、字符串 dtype），agent 生成脚本按 3.x 语义；要保守改 2.3.x 是单行变更。
  - ② PyMuPDF 是 AGPL-3.0：内部使用无碍，镜像若对外分发需先复核（requirements.txt 与 §2 均已注记）。
