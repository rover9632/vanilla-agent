# vanilla-agent 架构

> **本文与 `plan.md` 的分工（drift 规则）**：`docs/plan.md` 是决策记录与进度的唯一事实来源（ADR、里程碑、TODO 状态）；本文是**系统稳定描述** —— 架构形态、契约、协议、不变量、配置面。冲突时：决策依据以 plan 的 ADR/§13 为准，字段级实现细节以代码与生成的 schema 为准，本文只允许总结、不允许引入新决策；契约/协议变更必须先改 plan，再同步本文。配置字段的权威清单在 plan §5 与 `app/config/schema.py`（T1.1），本文只述角色与合并规则。
>
> 提取自 plan r3.6（§3 / §4 / §5 / §6 / §7 / §8）；各条决策的理由见 plan §2 与 §13。

---

## 1. 定位与形态

一个 **framework-free** 的轻量 AI agent 服务：不引入 LangChain / LlamaIndex 等任何 agent 框架，直接在 provider SDK（OpenAI 兼容 Chat Completions，ADR-001）之上实现多轮 tool-use 主循环，以小 FastAPI 服务的形态暴露。

三条形态约束（ADR-014 / ADR-015 / §8.4）：

- **单进程 asyncio**：run 监督在进程内；重启靠 `event_log` + `interrupt` 恢复；启动检测 `--workers>1` 即拒绝。
- **config-as-code**：装配面（tools/skills/agents/MCP/plugins/permissions/hooks）全部是随项目版本管理的仓库文件；服务端不存在配置写入路径，没有 HTTP reload 端点，没有 admin 角色。一句话原则：**"agent 能做什么"进 git，"agent 做了什么"进 SQLite。**
- **service 跑宿主机**：service 经 `docker` CLI 驱动沙箱容器；`docker-compose.yml` 只装 web。**不挂载 `/var/run/docker.sock`**（socket == 宿主 root，service 被攻陷即可起特权容器读走全部用户数据）。

v1 明确不做（防范围漂移，完整清单见 plan §1.2）：水平扩展、向量记忆/RAG、web search、IDE/CLI/移动端、k8s、gVisor/Firecracker 级强隔离、plan-mode worktree 隔离、per-user 能力定制、管理控制台。

## 2. 总览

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

## 3. 主循环不变量

每条都有对应测试（plan §10）；这是全系统行为的骨架约束。

1. **单一 writer**：run 的消息与事件只能由该 run 的 task 产生；subagent 事件带 `source_run_id` 汇入父 thread 流。（**T10.3 把这条的机制定死为"读侧加宽"**：子的每一行仍由子写、`run_id` 仍是子、`seq` 仍是子自己的序列，`source_run_id` 写**派生它的那个 run**；`?run_id=父` 的流因此看到子流是一个谓词（`joins_stream`）加一个独立的生命周期谓词（`owns_stream`，子的终态不得关闭父的流），而不是将行复制进父的 seq 序列——后者会让一条 run 出现两个 writer。父为委托另写两帧 `subagent.*`，那是父自己的行，符合本条。）（**T10.2 把这条推到一个新形状**：一条 thread 第一次同时有两条 run 在写。规则本身不变——子 run 的行仍只由子 run 的 task 写，父的 `task` 调用不代笔子的任何一行；变的是"这条 thread 的历史"有了两种读法：**行是记录**（`GET /threads/{id}/messages` 返回全部行，含子的对话），**历史是 per-run 的**（`MessageRepo.list(root_runs_only=True)` 只把用户自己开的 run 的行喂给下一个 run）。不做后一半，一次 fan-out 就把子代理的内心戏永久重送进主上下文，父模型会读到它从未说过的话。子 run 也不挪 `thread.last_run_id`、不当作 `/steer` 的目标：那个指针与那条队列的语义都是"用户正在进行的这一轮"。）（**T8.6 把这条的读法写清**：约束的是 run **产出**的内容 —— assistant/tool 行、usage、状态、事件；**user 行属于用户的动作，不属于 run**，所以 `POST /messages` 写开场行、`POST /steer` 写引导行都不违反它，两者都带 `run_id` 只作归属。这条不是让步而是原设计：`submit` 从来就在 loop 之外写那条 user 行。约束真正的对象是"两个 writer 交替写一条 run 的历史"，而引导之所以不构成它，是因为**只有一个读者**（该 run 的 task 在自己的 turn 边界按游标取），且它取的行早已入库。）
2. **事件单调递增 seq**：`event_log.id`（全局 rowid，SSE cursor）+ `(run_id, seq)`（run 内有序，重放用）。
3. **可取消**：`cancel_requested` 检查点在每个 await 边界；模型流与 `docker exec` 都要响应 `CancelledError`。
4. **中断不丢状态**：`awaiting_input` 的 run 只依赖 DB 行，进程重启后仍可被 resolve 并继续。（**T8.2 起成立**：答案落在 `interrupt` 行、调用停在 `tool_call` 行，重启后 resolve 读回这两行、`RunAssembler.resume` 重建 task 并真重放那条已批准的调用；"future 只是本进程的记忆"因此不是安慰话而是被测的行为。**T8.4 把最难的一格补上**：`plan_approval` 的答案不只是放行一次调用，它改变**此后**每道裁决；进程死了效果就没了，所以续跑的通道不是"重放批准"而是"按行重建效果"（`latest_for_tool_call` → 校验行上候选集 → 以当前代次重新落 `ThreadModeStore`，并补审计）。**T8.3 把这条推到一个更难的情形**：`ask_user` 停驻时调用行已是 `running`（等人的那段就是它的执行），所以续跑的认领判据不能是行状态，而是**工具自己声明 `self_bounded`**——`bash` 跑到一半死了不会被重放（无该声明），而一个 30 分钟前被答完的问题仍能回到模型里；配套的 `reassert_running` 是 `running→running` 的 CAS 且不改 `started_at`，于是"行的状态决定要不要执行"这条纪律仍然成立。）
5. **输出不可信**：tool 结果、`http_fetch`、MCP 返回一律标注 untrusted 并做注入加固。唯一例外是**装配期就被评审过的指令本身**（T9.3 的 `skill_load` 正文与附属文件），它由渲染层的一份具名清单豁免（`INSTRUCTION_RESULT_TOOLS`），而不是由工具自己声明——见 §6.4。豁免只免掉包裹，不免掉 tag 中和。
6. **配置快照不可变且被 run 引用**：run 全程使用启动时的 `ConfigSnapshot`；reload 只影响新 run。不存在"运行中发现配置不一致"的分支。
7. **服务端零配置写入**：不存在写 `config/` 的代码路径；进程对 `config/` 只读挂载或属主非服务账号。

## 4. 配置面与装配

### 4.1 文件与角色

| 路径 | 角色 |
|---|---|
| `config/settings.yaml` | provider（`base_url`/`api_key`/`model_name` + 通用参数）、limits（`max_turns`、预算、`global_hourly_tokens`）、sandbox 限额与网络档、registration 开关、permissions 模式可用集合 `allowed_modes` |
| `config/tools.yaml` | 内置工具 enabled、timeout、`max_result_bytes`、参数上限、`http_fetch` 免卡/硬拒名单与 `unlisted`（ADR-017）、bash 硬超时 |
| `config/permissions.yaml` | `default_mode` + `policy`（硬约束，如 disallow bypass）+ mode preset 覆写 + `rules[]`（pattern 语法与 deny>ask>allow 裁决由 `app/permissions/rules.py` 装载期校验，作者视角见 `config/README.md`） |
| `config/hooks.yaml` | event → matcher → command/python、timeout、`on_timeout` |
| `config/mcp.yaml` | MCP server 清单（stdio / streamable HTTP）、`requires_approval`、`enabled`、connect 超时 |
| `config/plugins.yaml` | 插件 name/path/`enabled`/`trusted`（enable 与 trust 分离） |
| `config/skills/<slug>/SKILL.md` | frontmatter（name/description/when_to_use/allowed_tools/model/version）+ 正文；附属文件同目录（**能被 `skill_load` 读、不在容器视野里**）。**目录名 = slug = frontmatter 的 `name`**，正文 ≤16 KiB、整文件读界 64 KiB（`app/skills/frontmatter.py`，T9.1）；作者视角（怎么写、评审清单、常见错）在 `docs/skills.md`（T9.5），出厂三个示例即其对照物 |
| `config/agents/<name>.md` | subagent 定义（tools/exclude_tools/model/max_turns/permission_mode/timeout_s）+ 系统提示正文；自 T10.1 起是**快照字段** `agents: AgentIndex`（语法 `app/subagents/defs.py`、装配 `app/subagents/index.py`），引用完整性在装配期判（见 §6 的 refs 条）。T10.2 起这些定义真的会被用：`task` 工具派生子 run，正文经 `persona=` 成为子的 system prompt，`timeout_s`/`max_turns` 成为子的预算，`tools`/`exclude_tools` 在**父面之内**收窄子的工具面（省略 = 继承并减去 `task`） |
| `config/plugins/<name>/` | manifest `.vanilla-plugin/plugin.json` 声明贡献的 skills/agents/mcp/hooks/tools/pythonEntryPoints |
| `config/*.local.yaml` | 本地部署覆盖（可含明文 secret），不入库，仅 `CONFIG_ALLOW_LOCAL=1` 生效 |

### 4.2 加载与合并规则

- `${env:VAR}` 展开：secret/path 一律经环境变量引用；配置文件不得含明文密钥（`make config-check` 扫描，含未跟踪的 `*.local.yaml`）。禁止 `${file:}`。
- 路径全部相对 `REPO_ROOT` 解析，禁止越出 `config/`。
- 校验是**收集式**的：全部问题一次报全（`ConfigIssue`），不在第一条 fail-fast；`error` 非空拒绝启动（除非 dev 开关）。
- 合并优先级：`settings.yaml` 默认 < 插件贡献 < `*.local.yaml` 覆盖（门控）。permission 规则取**所有来源并集，deny 永远赢**（T7.1 起是引擎事实：`deny > ask > allow` 按效果裁决，特异性与来源序不参与）；插件不得声明 `bypass`、不得覆写 `permissions.yaml` 的 policy 段。同名冲突（skill slug / tool name / mcp server / hook matcher）一律 error，不允许静默覆盖。
- 部署面 env（`OPENAI_API_KEY`、`DATA_DIR`、`CONFIG_DIR`、`REPO_ROOT`、`SANDBOX_IMAGE`、dev 开关等）收口在 `app/core/env.py` 白名单；**能力参数一律不从 env 读**（ADR-015 / plan T0.2）。

### 4.3 快照与 reload

`ConfigSnapshot`：单调 `version` + `sources[]`（每个来源**文档** sha256）+ 合并后视图 + `skills`（`SkillIndex`，T9.2）+ issues。`ConfigStore.swap()` 先构建并校验新快照、全绿才**原子替换**；失败保留旧快照。run 记录 `config_version` 以便复现。

T9.2 之后装配是**带 I/O 的**（这是有意的契约改写，不是漏洞）：`assemble_snapshot` 自己扫资源树（`config/skills` + 每个 **enabled** 插件的 `skills/`），所以"这份快照有哪些技能"没有可以被忘记的调用点；`load_config` 因此把整个装配放进 `to_thread`，reload 仍不阻塞那一个事件循环（ADR-014）。三条边界：① **`sources[]` 仍然只装六份文档 + 生效的 local 覆盖**——它服务 `source_for()` 的"哪份文档赢了"，把资源文件混进去只会让那个反查多命中；资源自己的哈希住 `SkillIndex`（每条一个 `content_sha256`，**整文件**字节，故改注释也算变）。② **坏 SKILL.md 与坏 YAML 同一扇门**：error 级 finding ⇒ 拒启动、reload 保留旧快照且不消耗版本号；代价是"一个拼写错误现在能让服务起不来"，而替代方案（跳过那条）会静默缩小能力面。T9.4 把同一扇门扩到**技能声明的成员资格**（`allowed_tools` vs 启用工具集、`model` vs `allowed_models`，判据在 `app/config/refs.py` 而非快照层，好让 audit 与 boot 共用一份措辞），并且 `validate` 产生的 **warning 自此随快照走**（`snapshot.issues`）——`swap` 会对每个候选再跑一次 `validate`，所以 `ConfigIssue` 模块成了 `dedupe` 的唯一作者，一次错误在 reload 报告里只占一行。③ 索引**持有正文**，所以 `skill_load`（T9.3）读的是 run 出生那代的字节——中途改文件改不了在跑的 run（不变量#6），请求路径上也没有文件系统。

reload 触发方式：**`kill -HUP <pid>` 或重启**。没有 HTTP reload 端点（开放注册下任意登录用户可触发全局快照替换 = churn/DoS 面）。运维出口：`python -m app.config check|dump|report`、`scripts/*.py`；变更配置 = 改文件 + 代码评审 + reload。

## 5. 数据模型边界

SQLite（WAL + `busy_timeout` + 单写者 executor，ADR-003），手写迁移、stdlib `sqlite3`，15 张表（0002 起）。**只存运行时事实**（users/sessions/workspace/thread/message/message_part/run/event_log/tool_call/interrupt/artifact/attachment/usage/compaction/audit_log）；不存在任何配置类表、不存在 at-rest 加密主密钥。表级列清单见 plan §6。

关键语义：
- `event_log.id` = 全局游标（SSE `Last-Event-ID`）；`(run_id, seq)` 提供 run 内重放。
- `interrupt`：中断的**事实**入库（含跨重启可 resolve；T8.1 首写者，终态一律 CAS、开机回收读 `pending`）；中断的**效果**不入库 —— 进程内内存表只有两张，且刻意同一种姿态：`session` 授权（`SessionGrantStore`，key = user+thread+pattern+快照代次，T7.4）与 **thread mode 覆盖**（`ThreadModeStore`，key = user+thread+快照代次，T8.4）。两者都随重启/reload 失效、都不写库、都靠"代次进 key"省掉 TTL 计时器与 SIGHUP 钩子，因此"运行时改授权/改档"永远不会变成隐式配置。它们的**痕迹**在 `audit_log`（`session_grant` / `thread_mode`），因为一个只在内存里生效的事实否则根本无人可查。
- `tool_call.rule_source` 记 `file:line` 只作审计证据，不指回可写规则行。
- `attachment`（M14/ADR-016，0002 起）：上传附件生命周期 staged→consumed/discarded，终态写一律 CAS（`consume` 是**单事务批量**——半消费在形状上不可表示）。字节的持有者是用户 workspace（`attachments/<thread>/<id>/<消毒名>`，容器内 `/work` 可见 ⇒ 文件工具天然可用），表只记事实；`sha256` 是上传时的审计值，**不作去重键**（去重属内容寻址的 `artifact` store，两表互不引用——附件 part 的 `artifact_id` 恒空）。消息侧的 `message_part`（type=`image`/`file`，payload 五键见 plan §6）是**引用**不是副本。回收两趟（`app/workspace/attachments.py`）：行驱动 TTL 过期（先标记 discarded 再删字节，删失败下一趟按状态重试）+ 目录驱动对账（无行孤儿 = 崩溃窗口与用户删除级联，按 mtime 老化回收；**新鲜孤儿豁免**护住"先文件后行"的进行中上传）。**consumed 永不删**——字节是 workspace 内容、行是渲染清单的原料。附件对模型的可达性分两档：开局轮按能力门（`provider.image_models`）与每回合上限进图片模态 + 清点段（含已注入项的名字/路径/去向），历史回合与降级项一律 `<file path=…/>` 文本行（`render_history` 单一渲染器，决定在装配层、措辞在渲染层）。

## 6. 事件与流式协议

### 6.1 Event 信封

所有对外流式（SSE、subagent 转发、trace inspector、调试）共用同一模型（ADR-002 事件溯源）：

```python
class Event(BaseModel):
    v: Literal[1]
    seq: int                # run 内单调
    cursor: int             # event_log.id = SSE Last-Event-ID
    ts: datetime
    thread_id: UUID
    run_id: UUID
    source_run_id: UUID | None   # T10.3：子写的每一帧指向**派生它的那个 run**（＝它汇入哪条流）；
                                 #   子自己的身份就是 run_id，故不是"指向子"。父写的 subagent.* 两帧为 null
    type: EventType
    payload: dict           # 全部过 secret redactor（§8.6）
```

### 6.2 EventType

值为点分小写，即 SSE 的 `event:` 字段；**发布后不改名**（前端 reducer 按 value 匹配，TS 类型由后端 schema 生成）。必须写成 `MEMBER = "value"` 的 StrEnum（代码生成的 schema 依赖 value）。

| 组 | 值 |
|---|---|
| run | `run.started` `run.status` `run.finished` `run.failed` `run.cancelled` |
| 消息 | `message.started` `text.delta` `thinking.delta` `message.completed` `message.steered` |
| 工具 | `tool_call.started` `tool_call.args_delta` `tool_call.completed` `tool_call.failed` |
| 权限/中断 | `permission.requested` `permission.resolved` `interrupt.raised` `interrupt.resolved` |
| hook | `hook.started` `hook.finished` `hook.blocked` |
| subagent | `subagent.started` `subagent.finished`（**T10.3 起真的有生产者**：两帧都由**父的 recorder** 写，载荷 `SubagentStartedPayload`/`SubagentFinishedPayload` 已进 `gen_typescript` 的 WIRE；子自己的帧不复制行，靠 `source_run_id` 汇入父的流） |
| 其他 | `context.compacted` `usage` `error` `heartbeat` |

没有 `CONFIG_CHANGED` 一类事件 —— 配置变更走 SIGHUP，快照版本可从 `run.config_version` 与运维 CLI 对账。

**"发布后不改名"不等于"不能再加值"**，而加值是有条件的三件套（守卫用例的注释就是这条规则）：新的前端 reducer 用例、本节这一行、plan §4 的清单。T8.6 的 `message.steered` 是自 T4.4 冻结以来的**第一个新值**（27 个），理由不是"想要个事件"而是"这件事只有 loop 知道"：引导行在 `POST /steer` 返回时就已入库、也在历史里，但**模型究竟有没有读到它**只能在 turn 边界发生，客户端无从推断 —— 而它正是"长 run 中追加指令被采纳"这句验收的唯一可观测点。载荷 `MessageSteeredPayload{turn, message_ids, chars}` **一次注入一帧**（不是一行一帧）：一个人趁工具在跑时补了两条澄清，那是**一件事**，两条帧会让客户端去猜"这两条是不是同一次采纳"。`chars` 是有界的长度而非内容 —— 内容归行（§6.2 与 T6.8 的 `preview`/`chars` 同一条纪律：事件不为第三份全文付 `event_log` 的钱）。空 `message_ids` 是线违约，reducer 计入 `ignored` 而**不**当作"已采纳"。

**工具事件的载荷是类型化的（T6.8）**：`tool_call.*` 四个事件的 payload 由 `app/agent/events.py` 里的 pydantic 模型构造（`ToolCallStartedPayload` / `ToolArgsDeltaPayload` / `ToolCallOutcomePayload`），经 `scripts/gen_typescript.py` 的 WIRE 注册生成前端类型 —— 生产侧与客户端是同一份定义，改字段必然出现在 `make gen-ts` 的 diff 里。三条要点：

- **`completed` 与 `failed` 共用一个载荷模型**，字段 `status` 取 `tool_call.status` 的四个终态（守卫用例钉成相等）。词汇表里没有也不会有 `tool_call.denied`：事件值发布后不改（§6.2 开头），所以"被规则拦下"靠 `tool_call.failed` + `status: "denied"` 表达。**按事件类型折叠会把"被拒"渲染成"坏了"**，这正是这个字段存在的理由。
- **`code` 是具名失败码**（`app.tools.base.ToolFailure`，21 个值，每个都在 `test_tools_base.py` 里钉住了产出方），给审计与 UI 徽章用；`content`/`preview` 才是给模型读的句子。T13.7 的审计演练要求"不解析文本就能回答哪一步被什么拦住"，靠的是这个字段。
- **`preview` 是有上限的结果头部**（`TOOL_RESULT_PREVIEW_CHARS`），`chars` 是整个结果的长度。完整内容仍然只在 `message_part` 与（溢出时的）artifact 里 —— 事件带 preview 是为了让直播中的卡片能显示结果，不是为了第三份全文。

### 6.3 SSE 机制

- `GET /threads/{id}/stream?run_id=`：`event:` / `id: <cursor>` / `data: <Event JSON>`；连接时按 `Last-Event-ID`（或 `?after=`）先重放缺口再进入 live fan-out（每 thread 一个 EventHub，多订阅者）。
- 15s `: ping` 心跳；`Cache-Control: no-cache, no-transform`（禁 transform：中间层一压缩就一缓冲，流式静默失效）、`X-Accel-Buffering: no`。
- **断开 ≠ 取消**：客户端断线不中止 run；取消必须显式走 `POST /runs/{id}/cancel`（幂等）。慢客户端的丢弃策略不得反压阻塞 run。
- **一条 run 的流带着它派生的 run**（T10.3）：`?run_id=父` 的过滤是 `run_id==bound or source_run_id==bound`，所以子流与父流复用同一条重放/fan-out 路径（不是第二个 reader、不是第二次游标序列）；`seq` 仍是各 run 自己的，客户端按 `(run_id, seq)` 去重（§6.1 信封那条纪律正因于此才够用）。终止判据只看 `run_id==bound` 的帧：子在 `task` 调用内部完成不会关掉父的流，父的 `run.finished` 才是最后一帧（子的收尾帧若落在其后则不保证送达——父已放弃等它）。thread 级流（不带 `run_id`）行为不变。**这个终止判据两端都得实现**：服务端 `sse.py` 的 `owns_stream` 只认 bound run 的终帧，客户端 `sse.ts` 的 `applyMessage` 同样只让 `event.run_id===bound` 的终帧停 reader（T10.4a 修掉的是后者——它原先对**任意** run 的 `run.*` 终帧都收流，于是子的 `run.finished`（先于父到达）会把父的流提前掐断，父的 `tool_call.completed`/最终回答/`run.finished` 全丢，task 卡永远停在 running、stop 按钮不退）。同一处还把"failed/cancelled 的终帧后还跟着一帧 `error`（§7）"镜像到客户端：reader 停在那帧 `error` 而非终帧本身，否则失败原因上不了线。
- `POST messages` 立即返回 202 + `run_id`（`client_msg_id` 幂等）：run 生命周期与流解耦，这是 HITL 长等待与断线重挂的前提。
- 前端按 `(run_id, seq)` 去重（cursor 重放语义的对称要求）。

### 6.4 模块边界契约（plan §4 摘要；规范性代码形态在 plan，实现落地后以代码为准）

- **ModelClient**（`app/agent/model.py`，T4.1 已落地）：`stream = await client.stream(req)` → `AsyncIterator[ModelEvent]`；**一次调用 = 一个 assistant turn**（一次 provider 请求，非整段对话）。`ModelEvent` = TextDelta | ReasoningDelta | ToolCallDelta(index 分片) | UsageDelta | Stop(reason)。
  - **终止契约（由 fold 强制，非口头约定）**：若干内容 delta（+ 任意 `UsageDelta`，语义是**本次请求的绝对总量**、非增量），末尾**恰好一个且位于末位**的 `Stop`；否则 `ModelStreamError`。取消 = `asyncio.CancelledError` 落在 await 边界，**永不伪装成 Stop**（不变量#3）。
  - **装配归接缝**：`fold_model_events/stream` → `ModelTurn{text, reasoning, tool_calls, usage, stop}`，parallel tool call 的 `arguments` 分片在此拼回 —— 故 **T4.2 只做 chunk→delta 翻译、不持累积状态**。工具参数全程是 JSON **文本**（坏 JSON 是 loop 要分类的失败，不是传输层的）；`ModelTurn.is_empty` 的空轮由 loop 决策，`to_assistant_message()` 拒绝把它写进历史。
  - **请求 DTO provider-neutral**：`ModelRequest{model, messages, tools, temperature?, top_p?, max_tokens?}`，可选 scalar 的 `None` = **不发这个参数**（部分模型发了就 400）；`ModelTool` 只带 name/description/input_schema —— registry 的 `kind/read_only/timeout_s/args_model` 不上行（把"模型受什么约束"描述给模型看本身是攻击面）。历史完整性（未答/多余的 tool result）**可查不拒构造**：被取消的 run 的历史就是这个形状，loop 要能拿到它去修。
  - 实现（T4.1/T4.2 均已落地）：`ScriptedModelClient` —— 脚本第 n 轮答第 n 次调用；三种结局（正常末位 `Stop` / `fail_after` 中途断，含"未产事件即断"与生成到一半断 / `hang_after` 卡住等外部取消）；脚本耗尽是异常而非"模型说完了"；`delay_s` 走可注入时钟 ⇒ loop/SSE/权限/HITL 完全离线可测。`OpenAIModelClient`（`app/agent/openai_client.py`）—— `AsyncOpenAI(base_url=...)` + `create(stream=True)`，chunk 逐条翻译成 seam 事件、`finish_reason` 记到最后才发 `Stop`（provider 把 usage 发在 finish 之后）；没见到 `finish_reason` 就结束 ⇒ `ProviderError`（截断不是完成）。上游文本**永不**进 message/details/日志（`str(APIStatusError)` 会回显我们的 prompt，§8.5）：只带固定文案 + status 数字 + 异常类名，原异常进 `__cause__`。重试归 SDK（`cfg.retries`；400 不重试）；`timeout_s` 是每阶段上限而非总时长（run 级 wall-clock 属 §8.10）。`None` scalar 译成 `omit` 而非 JSON `null`，空 `tools` 译成"不发该字段"；废弃的 `function_call` 协议报错而非忽略。
- **ContextBuilder**（`app/agent/context.py`，T4.3 已落地）：`ContextBuilder(snapshot, tools=…, skills=…, persona=…, thread=…, environment=…)` **一个 run 构造一次并持有该 run 的快照**（r3.105 起**不读时钟**——构造参数里的 `clock` 随之取消）（不变量#6：中途 SIGHUP 改不了下一个 turn 被展示的内容）；`build(history) → BuiltContext{request, params, sections, 三段估算, tool-call 完整性, notes}`。
  - **取料边界**：system prompt = persona + 环境 + 权限模式 + tool catalog 摘要 + skills 索引 + agents 索引（T10.2）+ untrusted 声明七段，**分段可寻址**（环境段无时刻：当前时间不住 prompt，住在每条 user 行的尾部后缀，写侧见下）（膨胀归因因此能回答"skills 索引涨了 900 token"）。tools 由 T6.1 投影成 `ModelTool` 后传入、skills 由 `SkillIndex` 传入（T9.2 已把它做成快照字段，接进 assembler 随 T9.3；**且本次请求的 catalog 里真有 `skill_load` 才出索引段** —— 对模型承诺一个它没有的工具比不承诺更糟；T10.2 的 agents 索引段同一条判据（catalog 里没有 `task` 就丢弃并留 note），因为子集收窄正是那一步会让某个 run 没有这个名字）、persona 是**代码常量**（voice ≠ capability：改它走代码评审；`agents/<name>.md` 的正文自 T10.1 起是快照字段，由 T10.2 的派生路径经 `persona=` 注入覆盖——覆盖的是注入点，不是常量身份）。本模块**零 I/O**（AST 守卫钉住：不 import `platform`/`os`/`app.db`/`app.tools`/`app.sandbox`）⇒ 同一快照渲染逐字节一致，测试不需要真机，宿主事实也不会进 prompt（§8 隐私）。
  - **生效 mode ≠ 列值（T8.4）**：`thread.permission_mode` 仍是"建会话时的意图"，运行时没有任何代码写它；plan 审批的切换住 `ThreadModeStore`，读取一律过 `resolve_thread_mode`（夹紧：不在 `allowed_modes` 或为 `bypass` ⇒ 回落行值）。引擎与系统提示词读同一个解析结果，所以"prompt 描述一档、引擎执行另一档"不可能出现；`GET /threads/{id}` 的 `effective_permission_mode` 是这条内存事实唯一的对外读面。
  - **拒 vs 滤**：`thread.model` ∉ `allowed_models`、或 `permission_mode` 不在 `allowed_modes`（含 `bypass`、也含被移除的 `plan`）⇒ `ContextError(code=…)` **拒**：绝不换个模型悄悄跑，也绝不把 plan 线程降级成可写的 default（没有改 thread 模式的 API，fail-closed 是双方唯一的信号）；被关掉的 tool/skill ⇒ 从 catalog **消失**并记 `notes`（只会让 run 变弱，不需要同意）。builtin 名过 `tools.yaml` 的 `enabled`，`mcp__<server>__<tool>` 名过该 server 的 `enabled`，其它命名空间归贡献者判（本模块不知道插件语法）。
  - **渲染契约**（写侧是 T5.2/T6.8，读侧在此）：`thinking` 不回灌（display state 非 model state）；一行可展开成多条模型消息（两个 tool result = 两条 `tool` 消息，顺序不变）；`tool_result` 在**渲染时**经 `render_result` 决定是否套 `<untrusted source=… status=…?>`（§8.5；写侧不变、旧行也随之覆盖）——默认一律包裹，只有 `INSTRUCTION_RESULT_TOOLS`（T9.3：`skill_load`）例外，且两条路径都仍做 tag 中和 —— 否则数据能自己关掉隔离区；catalog 与 skills 索引里**别人写的文本**（MCP `tools/list` 的 description、插件 skill frontmatter 的 when_to_use）同样走"取首行 + 截断 + 中和 tag"，且只能出现在 `- name: ` 之后（永不行首 ⇒ 伪造不出 `## 段标题`）；空白 id 等同缺字段（strip 后判空，否则发出一个无法应答的 call）、缺字段/自相矛盾的行按 code 丢弃而非炸掉 run，丢弃造成的未答调用经 `check_tool_call_integrity` 显形，**修不修由 loop（T4.4）判**（只有它知道这个洞来自取消、中断还是我们的 bug）。
  - **估算与落库**：`chars/4` + 每消息固定开销（system 段与历史同规则，段估算含自己的 `## 标题`）⇒ 单调且加消息必增（system/history/tools 三段分列），只用于水位与"变大了没"；**预算仍按 provider usage**（CJK 会系统性低估，校准在 T13.1）。`BuiltContext.params_summary()` 就是 §6 `run.params_json` 要写的内容（含 `config_version`，与 §3 不变量#6 配对使旧 run 可解释）；`ModelRequest.summary()` 不含任何 prompt/工具内容（§8.6）。
- **agent loop**（`app/agent/loop.py`，T4.4 已落地）：`await run_turns(deps, identity=..., history=[...]) -> LoopResult`。纯函数 + 全量依赖注入（三个 repo、T4.3 的 ContextBuilder、T4.1 的 ModelClient、EventSink、可空的 tool runner、可空的 cancel 探针、可注入时钟）⇒ 同一套代码在 `ScriptedModelClient` 下完全离线可测，没有任何东西需要 monkeypatch。
  - **run 状态机（定稿）**：`pending → running → {completed | failed | cancelled}`，另有 `awaiting_input`（T8 使用）；**没有 `cancelling` 状态** —— 取消是 `run.cancel_requested` 位，`status='running' AND cancel_requested=1` 表达的正是"已请求取消、正在收尾"，且比合并成单一状态多保留"从哪个状态进入收尾"。终态是吸收态**且由 repo 强制**：同态重入是 no-op，从终态改向任何其他状态（包括回到 `running`）抛 `ConflictError` —— 否则"run 行是一条记录"不成立（崩溃兜底会把已完成的 run 洗成 failed，一个 bug 能把它复活）。监督者若要兜底，先读状态或捕获这个冲突。可写集合的权威是 `app/db/runs.py` 的两个 frozenset，与 DDL 的 CHECK 相等由迁移守卫用例钉住。
  - **取消的两张脸**：`/cancel` 只置位、不碰 task（§7），loop 在每个 turn 边界轮询；T4.5 的 `task.cancel()` 则让 `CancelledError` 从模型流里抛出 —— 两种都收敛为 `cancelled`，且**被取消的那一轮绝不落 assistant 行**（不变量#3：取消永不伪装成 `Stop`）。第二种情形下终态写盘走 `asyncio.shield`：再来的第二次 cancel 会打断这个 await，但写本身仍完成，行不会"因为被取消两次而永远 running"。loop 在取消路径**返回而非重抛**：取消是意图不是崩溃，重抛会让监督者的 crash 分支把它误记为 `failed`。
  - **错误分类 → `run.error_code`**（§6 的 TEXT 列；T13.5 完成登记表，这里是种子集）：`provider_error` / `model_stream_error` / `empty_response` / `response_truncated` / `content_filtered` / `max_turns_exceeded` / `wall_clock_exceeded` / ContextError 自带的码 / `internal_error`。三条口径：① 截断与审查**不是成功**（文本照写、状态记 failed，否则"`completed` 但答案说到一半"没人能发现）；② 空轮直接失败不重发（T4.2 的 SDK 已重试过传输错误，重发同一请求大概率还是空、且真金白银）；③ 我们自己的 bug 先落 `internal_error` 再**重新抛出** —— 把 bug 洗成"模型的一种结局"是排障成本的倍增。上游文本一个字都不进 payload/details（§8.5：provider 消息会回显我们的 prompt）。
  - **终态之后一切皆 best-effort**：`set_status` 是权威写，先落；随后 `run.params_json` 的审计快照（请求形状 + 解析参数 + 三段估算 + notes + 结局）与终态事件都走"失败只记日志、不再抛出"。原因是一次真实缺陷：订阅者在 `run.finished` 上抛错，会落进调用方的 `except Exception` 把一个已经 `completed` 的 run 改记成 `failed/internal_error`，并在同一条流上发出两个互相矛盾的终态事件。`message.started` 之后也必然有收尾：失败/取消路径补发 `message.completed{status:"aborted"}`（无 `message_id`，因为没有行），否则前端留一个永不闭合的气泡、流上看到的内容与刷新后的不一致。
  - **写侧唯一**（不变量#1）：assistant 行（`text`/`thinking`/`tool_call` parts）、每个 tool result 一行 `role='tool'`、`usage` 台账行 + run 行计数、`turn_count`、状态、事件 —— 全部由 loop 写；用户行归端点（它持 `client_msg_id` 幂等），端点写行时并在文本尾附时间后缀行（`format_time_suffix`，服务器本地墙钟+偏移+星期；长度校验针对用户原文，前端剥除后显示为气泡上方时间戳——见 plan §6 的时间契约）。`thinking` 入库但不回灌（display state ≠ model state，与 T4.3 的渲染规则成对）。tool result 的包裹决定在 loop 与 render 两侧走同一个 `render_result` ⇒ **在世轮次与重放历史逐字节相同**（有守卫用例）；豁免是这一个函数里的一个分支，所以两侧不可能一边包一边不包。
  - **接缝的形状**：`EventSink.emit(EventType, payload)` —— `seq`/`cursor` 与 redaction 归 sink（不变量#2 是 `event_log` 的事实，loop 不自造序号）；`ToolRunner.run_calls(calls) -> [ToolOutcome]` —— M4 未接线时每个 call 得到一条诚实的拒绝结果而不是沉默（未答调用会让这个线程之后的每个请求都无效），dispatcher 漏答也补，历史修复 `repair_history()` 则处理上一次 run 留下的洞（补答 + 删孤儿答，并把动过什么记进 `notes` ⇒ `run.params_json`）。轮次预算来自**行本身**：`max_turns` 是创建时授予的额度（§6 列存在的原因），起点是行上的 `turn_count`（T8.2 的续跑正是靠这条：恢复的是同一条 run 行，已花的轮次不许重新领一遍）；与快照不一致时以行为准并记 note，不拒运行。`run_turns(..., resume=ResumePoint(calls=…))` 是 T8.2 加的入口：先派发挂起的调用再问模型，答案插在**开它的那条 assistant 之后**（与 `repair_history` 同一条 provider 配对规则），且这些 id 以 `pre_answered` 从补答集合里排除——否则同一 call id 会有两条 tool 消息，之后每个请求都被 provider 拒。`stop=length` 在回答 tool_calls **之前**判（参数被截断=调用从未完成，继续只会多烧几轮）；runner 返回的多余/重复结果一律丢弃（留下就是 stray tool 消息 ⇒ 该线程之后每个请求都 400），缺失的补一条诚实拒绝。历史修复把补的答案插在**开它的那条 assistant 消息之后**而不是队尾 —— 取消后又有 steer 落进来时队尾插入会造出 provider 直接拒收的历史，"修复"反而让线程永久不可恢复。
  - **第三个边界接缝：`LoopDeps.steers`（T8.6）**。turn 边界的次序是 **cancel → wall clock → steers → build**：前两个回答"这个 run 还许不许再花一次请求"，答案是否时**不读引导队列**（既不花那次读，也不让一帧声称发生过一次没发生的采纳）。注入只做两件事——把 `SteerMessage.content` 作为 user 消息 append 到 `context`、发一帧 `message.steered`；**不写行**（行是端点写的，见 §7 的 `/steer`），且必须排在上一轮的 tool 结果之后，因为 user 行插在"开调用的 assistant"与"答调用的 tool"之间就是 provider 拒收的形状。缺省 `None` = "这个 run 不收引导"，是**部署姿态不是漏接线**：无帧、无 note、边界不读。队列读失败**不吞成"没有引导"**（用户被告知行已入库；悄悄无视比让 run 具名失败贵得多），它照 loop 的既有分类落 `internal_error` 并让行终态。
  - **续跑时"谁报告了引导"必须换个作者（`ResumePoint.adopted_steers`）**：崩溃前落的引导行由 `render_history` 带进重建的 context，而 watermark 因此压在它上面 —— 队列**永远不会**报告它。若不补一句，面板会对一条模型已经收到的消息永远显示"排队中"，即本片自己造出一个假句子。所以 `resume` 交出它刚渲染的那些行（`_adopted_steers`：本 run 的、有标签的、渲染非空的），loop 在**第一个边界**发同一支 `message.steered` 帧并落同一条 note —— 是**报告**而非投递（content 已在 `context` 里，不再 append，用例钉住"同一条文本只出现在一次请求里"）。空 `message_ids` 不发帧：没有行可指就不该有"已采纳"的说法。
  - **`repair_history` 的第 0 遍 `regroup_tool_answers`（T8.6）**：行序是"写入时刻"的事实，而工具执行期间落库的引导行**天然**排在它打断的那条 assistant 之后、该轮 tool 行之前 ⇒ 重放会产出 `[assistant, user, tool]`。这一遍把每轮的 tool 答案提到开它的 assistant 之后、把 user 行留在答案之后（**逐 turn 的窗口，扫到下一条 assistant 就停**：把答案拖过另一个 turn 会伪造一个从未存在的配对），并记一条独立 note `regrouped_tool_answers:N` —— 与 `repaired_unanswered_calls:N` 分开，因为"顺序错"和"行缺失"是两种事故。不修的话症状是：**用过一次 `/steer` 的线程在重启之后永久不可 resume**，即本片自己的验收（不变量#4）被自己破掉。修完之后"在世轮次与重放历史逐字节相同"这条守卫对被引导的历史同样成立（有用例逐条比对 content 与 role）。
- **run supervisor**（`app/agent/runner.py`，T4.5 已落地）：`RunManager` 是 loop 那个过程的**持有者** —— registry、取消、崩溃兜底、开机对账四件事，每件都对应一个具名的失败。调用方交给它一个 `RunSpec{identity, deps: LoopDeps, history}`（谁建 run 行谁装配，快照因此在 `ContextBuilder` 构造时就被抓住 ⇒ 本层不读配置）；`start()` 返回 `RunHandle`，`wait()` 能拿到终态记录。
  - **单写者在此落实**（不变量#1）：一条 run 行在本进程只允许一个 live task；`start()` 的 registry 槽位在**第一个 await 之前**同步占住，所以并发 start 不可能都通过；已终态的行拒跑（`ConflictError`），行不存在的拒跑（`NotFoundError`）。`live_count(user_id=…)` 是 T13.4 并发门禁唯一能信的数字 —— DB 里一个 `running` 行不是"有 task 在跑"的证据（那正是不变量#4 描述的缺口）。
  - **续跑是同一规则的延续，不是豁免**（T8.2 `RunAssembler.resume`）：重建 task 前依次确认「行是 `awaiting_input`」「本进程没有它的 task」「线程仍 open」「当前代次解析出**同一 model**」，全过才 `start()`；四条检查跑在 **submit 同一把 per-thread 锁**里并重读行，所以"resolve 与一条新消息同时决定这条 thread 没有活 run"不可能双双通过。model 不一致时不静默跳过也不带病驱动，而是以 `not_resumable` 落一条终态 + `run.failed` 事件（有专测钉住）；`config_version` 是唯一允许不一致的字段（见 §9 的代次说明）。resolve 端点若发现答案落到了没有人等的行上，就调一次 resume——重放同一个 interrupt 因此也是"答完就崩"的人工恢复路径。
  - **cancel = 耐久位 + 进程内 token + 立即 `task.cancel()`**：`run.cancel_requested` 先写（§7 的事实；没有 task 的悬挂 `pending` 行也要留下请求过的证据），再翻 token（loop 的 `CancelCheck` 接缝，零成本），然后打断 task —— 因为 provider 流是**一个 await**，不返回边界就永远轮询不到位。`interrupt=False` 是协作模式，此时 `CancelOutcome.interrupted` 如实报告"没打断"。token 与调用方给的探针**组合而非替换**（探针缺省时回到"读 `run.cancel_requested`"），所以绕过 manager 直接写位的调用方（运维脚本、T8 的先置位再排程）在下个边界照样被看到。`RunHandle.wait()` 用 `asyncio.wait` 而非 `gather`/`wait_for`：后者会在读者超时/被取消时去取消被等的 run，而 §7 的"断开 ≠ 取消"对在进程内的读者同样成立。
  - **行是记录，异常是证据**：兜底**先读行**，已终态就一个字都不改、一个事件都不发（吸收态由 `RunRepo` 强制）；`RunReport.status/error_code` 取自**行的值**而非报告者的判断，`terminal_by` 才说明是谁落的笔（`loop` / `supervisor_cancel` / `supervisor_crash` / `supervisor_sweep` / `recorded_elsewhere`）。写不进（DB 已死）⇒ 记日志（带 traceback）+ `status=None` + 交给下次开机回收，**不重抛**：endpoint 返回 202 且刻意不 await run task，逃到 asyncio 手里的异常只会变成无人认领的噪音。`CancelledError` 是唯一继续传播的，`drain()` 靠它区分被打断的 run。终态事件只在**本层真的写了行**时才发（同一条流上第二个 `run.failed` 是矛盾不是确认），载荷只带异常**类名**（§8.6：异常文本可能回显 prompt）。
  - **开机回收（T8.1 收窄后）**：M4 把 `pending`/`running`/`awaiting_input` 一律落 `failed` + `error_code='process_restarted'`（说的是**可观察的死因**，不是"模型失败了"；T13.5 收口登记表）；interrupt 表落地后 `reclaim_active` 改为返回 `(reclaimed, kept)` —— **有 pending interrupt 的 `awaiting_input` 行保留**（不变量#4 许诺的可恢复态：耐久行 + 耐久问句），其余照旧，keep 判定是同一事务里的 `EXISTS` 谓词（住在 SQL，不接 repo 的构造也会 keep；接上才有 sweep，所以真 boot seam 有专测钉住 sweeper 接线）。`reclaim_dangling` 在回收前先调 `InterruptRepo.expire_overdue` 把超时已过的 pending 落 `expired`——保留必须有界，这是"永远 awaiting_input 比 failed 更坏"的另一半答案；boot 过期的 interrupt 只记日志不发事件（刚重启没有活订阅者，重连客户端重读 `GET /interrupts`）。回收本体仍是**一条事务的 compare-and-set**（`UPDATE … WHERE status IN RUN_ACTIVE` 与 `SELECT` 同谓词，被抢先终态的行既不改也不返回），按 id 排除本进程正在监督的 run。`reclaim_active` 与 `expire_overdue` 是全仓没有 principal 的库写（先例 `AuditRepo.record(principal=None)`：开机时无法知道上一个进程留下的是谁的 run），因此有守卫用例按**路径**豁免定义者、扫其余 `app/**` 钉死它们不可从 HTTP 到达；终态事件按各行**自己的 user** 作为 principal 追加。**调用点在 `app/main.py` 的 lifespan**（开始服务之前）—— 一个没人调的对账器等于没有对账。
  - **两个刻意不做的**：**不猜气泡**（它没有 loop 的 turn 状态视野，而"读事件尾巴反推有没有开着的 message"是把 T5.1 的顺序事实放错层；规则归 reducer：**终态 run 事件若没有配对的 `message.completed`，那个气泡按 `aborted` 收尾**）；**不做超时监督**（`wall_clock_s` 在 turn 边界判、每请求上限在 T4.2 的 SDK 手里；用定时器 cancel 会把一次超时记成 `cancelled`，那是用户表示"我做了这件事"的词）。配额/预算门禁属 T13.4（在 run 行存在**之前**判），终态事件走注入的 `RunEventBus`（run-addressable，与 loop 的 `EventSink` 不同形），实现是 `agent/sse.py` 的 `EventHub`（T5.1 已落地并顶掉了只落库的 `EventLogBus`，协议未动 ⇒ runner 的发布点零改动）：既写 `event_log` 又唤醒在线订阅者，且当该 run 的 recorder 还在时**经它落库**，于是 supervisor 写的终态一定排在这条 run 自己攒下的 delta 之后（顺序事实归产出序列的那一层，不归报丧的那一层）。`drain()` 只提供**机制**（宽限期 → 打断 → 等孤儿兜底写落定 → 报告 `unrecorded`），关闭策略属 T13.5。
- **SteerQueue**（`app/agent/steering.py`，T8.6 已落地）：`app.agent.loop.SteerSource` 的生产实现 —— `take()` 返回 `seq > watermark` 的 user 行（升序、每边界至多 `STEERS_PER_BOUNDARY`=8）并**推进**游标。三个设计点都住在这个模块里：① **游标是内存事实不是列** —— "这个 task 读到第几行"只有 loop 知道，持久化它需要一个新列，换来的只是把 `message.steered` 换个地方再写一遍；② **watermark 的种法是跨重启正确性的全部** —— 新 run 种在开局行的 seq（否则 run 把自己的开场白当引导重注入），续跑 run 种在刚渲染进 context 的最大行 seq（崩溃前的引导已经在历史里，从 0 起会二注入，模型读成"用户重复了一遍"）；③ **注入文本走 `render_history` 同一个渲染器**，所以"活 run 注入的字节"与"日后从行重放的字节"必然相同。`kind:'steer'` 的 payload 标签不是筛选条件（`role='user' + run_id + seq>watermark` 已经唯一），它是给读者的身份 —— 因此 §6.2 的行序事实与 UI 的"这是引导"共用同一份行，无第二处真相。界：`MAX_STEER_CHARS`=4000（引导是一句校正，开一回合的 `MAX_CONTENT_CHARS`=100k 仍是那条路，被拒时 `use_instead` 指名它）、`MAX_QUEUED_STEERS`=8（"排队中"读作 `seq` 高于该 run 最新 assistant/tool 行的行数 —— 会**略微多算**一个边界，方向是安全的：过早地让用户等一下，胜过放宽一个能让 run 自己撑爆上下文的界）。
- **ToolSpec**（frozen）：name（全局唯一；mcp/plugin 带命名空间前缀）/description/input_schema（发给模型的 JSON Schema）/args_model/namespace ∈ {builtin, mcp, plugin}/kind/read_only/destructive/concurrency_safe（可并行）/timeout_s（`tools.yaml` 只能收紧、不能突破硬上限）/max_result_bytes/permission_target(args) → 权限模式串/handler → `ToolResult{ok, content, artifact_id?, metadata}`。
- **HookOutcome**：action ∈ {continue, block, modify, inject} + stop + updated_input/additional_context；合并规则 block 优先、modify 串行；无 hook 时零开销。
- **Sandbox protocol**：`ensure(ws) / exec(argv, cwd, env, timeout_s) / release(ws)`；实现 DockerSandbox（生产）/ LocalSandbox（仅 dev，显式 env 开关）/ FakeSandbox（测试断言 argv/env/timeout）。
- **PermissionResult**：decision(allow|ask|deny) + rule + `rule_source(file:line)` + mode + reason + `suggested_grant(once|session)` + `grant_pattern`（T7.4：这次 ask 该被记住成哪条 pattern；命中即降级依据）。**无 `suggested_rule_yaml`**（原 T7.5 按 §13-D6 取消）。**受众**：`reason` 经 `GateDecision` 进 tool result content（模型可读），其中的规则 `note` 与 pattern 是**故意**给的（解释“拦的是什么、记住的是什么”）；不该给的是**配置身份**——`file:line`/`#index` 标签与文件名，**T7.6 已从 `reason` 去掉**（钉测覆盖全部句式），指针仍住 `tool_call.rule_source` 列与 CLI。用户侧既无 `always`，也没有指向配置的任何替代方案。
- **Interrupt**：type ∈ {permission, question, plan_approval, elicitation}；prompt 为前端渲染所需结构化内容；timeout_at + status(pending|resolved|expired|cancelled)。
- **MCP 命名**：工具注册为 `mcp__<server>__<tool>`；只用官方 SDK 的 client 面，不自建 MCP server；elicitation 映射为 interrupt，sampling 明确 unsupported（返回清晰错误而非静默）。
- **SkillDoc / SKILL.md 语法层**（`app/skills/frontmatter.py`，T9.1 已落地）：**字段形状**仍归 `app/config/schema.py::SkillFrontmatter`（T1.1），本模块只回答"需要文件或目录树才答得出"的四件事，因此 config-check、`GET /capabilities` 与 T9.2 的 `SkillIndex` 共用同一判据而不是各写一份：① **栅栏** `---\n<yaml>\n---\n<body>`，YAML 走 `app.config.loader.parse_yaml_document` 这一个作者（frontmatter 也是 config ⇒ 重复键不再由 PyYAML 静默 last-wins；报的行号按**文件**计而非按块计，靠一个换行的填充）；正文只剥掉栅栏自身的新行，缩进与内部空行是 Markdown 内容（围栏代码块、列表），改写等于篡改别人的规程。② **目录名就是地址**：先判目录名是否是合法 slug（用 schema 的 `SlugStr`，**不另立正则**），再判 `name` 是否等于它——顺序决定报错指不指得到人，`My_Skill/` 是目录写错而不是"名字不匹配"。③ **两个界各管一件事**：`MAX_RESOURCE_FILE_BYTES`=64 KiB 是**读界**（以 `read(N+1)` 实现：大小在 `stat` 与 `read` 之间会变，而 fifo 根本没有大小；界住的是 boot 扫描会不会被一个巨型文件拖死），`MAX_SKILL_BODY_BYTES`=16 KiB 是**正文界**（正文是 T9.3 `skill_load` 的返回内容，16 KiB 保证在出厂 `max_result_bytes`=64 KiB 下永不被截断，还给 `<untrusted>` 包法与附属清单留 ≥4× 余量）。④ **一 slug 一文档跨根判定**（T9.2 会一次传 `config/skills` + 各启用插件的 `skills/`），冲突时报**第二个声明者**并指名第一个；`scan_skills` 返回按 slug 排序的列表——索引是系统提示词的一段（见本节 ContextBuilder 条），顺序若来自 `glob` 则同一份配置两次启动会渲染出不同字节。**不在本层的**：`allowed_tools` ∈ 启用工具、`model` ∈ `allowed_models` 需要装配后的快照，归 `app/config/refs.py`（T9.4 把同一判据放到 boot 路径的 `ConfigSnapshot.validate`，见下一条）。**失败的规则不产出行**：slug 是一行的键，半张 skill 在 `dump` 与 `/capabilities` 里没有诚实位置。
- **SkillIndex / 装配接缝**（`app/skills/index.py`，T9.2 已落地）：§4 那句 `skills: SkillIndex  # slug → 元数据 + 正文路径 + 内容 hash` 的实现，但**不含任何文件规则**（那些归上一条）——它只决定扫哪些根（`config/skills` + 每个 **enabled** 插件的 `skills/`，`trusted` 与此无关）、给每条结果贴 `origin`（`operator` / `plugin:<name>`，复用 merge 的 label 词表）、冻成按 slug 有序的元组（`__post_init__` 拒绝未排序/重复：顺序 = prompt 字节，唯一 = `skill_load` 的地址）。三处刻意的设计：① **扫描在 `assemble_snapshot` 里**，`load_config` 因此把整个装配丢进 `to_thread`（契约从"assembly is pure"改成"所有文件读都在工作线程"）——四个调用点与十余个测试构造点共用一条路，"忘了扫"不再是可达状态；② **条目持 `SkillDoc`（含正文）而不是扁平字段**，因为把 frontmatter 的字段抄一份到索引行就会有两个作者，而正文进快照意味着 `skill_load` 读的是 run 出生那代的字节（不变量#6）且请求路径零文件系统；③ **`content_sha256` 是整文件的**（同一次读的字节 ⇒ 改注释也算变；它不是 git blob id，别去 `git` 里 grep）。后果与边界：坏 SKILL.md 与坏 YAML 同一扇门（error ⇒ 拒启动；reload 失败保留旧快照且不消耗版本号），config-check 因此**不再自己扫** `config/skills`（它读即将拒绝启动的那份索引），`/capabilities` 从"每请求重扫磁盘的预览"变成"在世快照的一角"。守卫：`app/api`/`app/agent` 不许 import `app.skills.*`。

- **AgentIndex / 子代理定义的装配接缝**（`app/subagents/{defs,index}.py`，T10.1 已落地）：§4 那句 `agents: AgentIndex` 的实现，形状与上一条刻意完全对称——`defs.py` 只管文件与树（**文件名 = 地址**：先判文件名是不是合法 slug 再判 `name` 是否等于它；栅栏与 64 KiB 读界**复用** `app.skills.frontmatter.read_resource_file`，守卫钉住"`\n---\n` 字面量只许出现在一个文件里"，所以第二份子解析器不存在；正文非空且 ≤**8 KiB**），`index.py` 只管扫哪些根（`config/agents` + 每个 **enabled** 插件的 `agents/`，根去重 ⇒ 声明 `path: config` 的插件不会把自己扫两遍）、贴 `origin`、冻成按 name 有序的元组。**正文界与技能界不同数是有原因的**：技能正文只付一次（`skill_load` 的结果），子代理正文是**子 run 每一轮**的系统 prompt（≈2k token 上界，主 persona 约 1.1 KiB，故约 7×）。`resolve_agent` 是"省略即继承"的唯一作者：`model`←`provider.model_name`、`permission_mode`←`permissions.yaml default_mode`（**不是** `settings.permissions.allowed_modes` —— T7.1 给主循环关掉的那个双写，不许从子代理这侧再开回来；T10.3 已定：线程的 live override 覆盖声明值，声明的是起始姿态不是地板）、`max_turns`/`timeout_s`←`settings.limits`；它**不夹取也不复判**（越界的东西已经在装配期被拒），因此 dump 报声明值、`params_json` 报解析值，两个都是真话。读面全部改接：`/capabilities` 的 agent 行与 `dump`/`report` 都来自 `snapshot.agents`，`app.config.check.scan_agents` 与 capabilities 的 `config_dir`/`repo_root` 参数**一起删除**（那个路由器自此只是 `store.current` 的一次读）。守卫：`app/api`/`app/agent` 不许 import `app.subagents.*`，`app/permissions/**` 不许 import 它、不许读 `.agents` 属性、不许出现 `exclude_tools` 字面量（同 §8.5"声明不授权"，见下一条）。**不做**：`task` 工具与子 run 的派生/预算/事件转发（T10.2/T10.3），子代理附属文件（一个 agent 只有一个文件；要附属资源就写成技能）。

- **`skill_load` / 渐进披露的取回侧**（`app/tools/builtin/skill.py`，T9.3 已落地；工具留在 `app/tools` 的 roster 里，因为声明属于注册表面，`app/skills` 不知道有工具）：`skill_load(slug[, resource])` —— 不给 `resource` 返回**正文 + 附属文件清单**，给了就返回那一个文件。三条纪律：① **正文取自 `ctx.snapshot.skills`，不取自磁盘**（`ToolContext.snapshot` 本就是 run 出生那代 ⇒ 中途改文件 + reload 不会改写一个在跑 run 被告知的事，不变量#6；请求路径上也因此没有文件系统）；② **附属读是 host 侧读**，边界复用 `app.workspace.paths.resolve_within`（唯一的 realpath 包含性检查，absolute/NUL/越界一律拒，符号链接不跟随）——不自己另写一份『inside』语义，否则 workspace 与 skill 两套『在里面』会各自漂移；拒绝文案只回显调用方自己的拼写，绝不吐 host 路径（§8.6）；③ **`read_only` + kind=`read`** ⇒ 属性表直接放行（问题之上不叠审批，同 T8.3 的理由），也因此从 plan 模式内部合法（带着规程做计划正是计划的一部分）；`permission_target` 返回 slug，所以规则能写 `skill_load(pdf-notes)`。信任：结果**不套** `<untrusted>`（`app.agent.context.INSTRUCTION_RESULT_TOOLS`），理由与代价见 §3 不变量 5 与 §8；标签写在内容里（`# skill: <slug> …`）而不是写在被豁免的包裹上。预算：**不设每 run 加载次数上限**——上下文预算已有唯一作者（`max_turns`/`wall_clock_s`，压缩归 T13.2），再加一个只有本片知道的数字就是第二个作者。已知边界（成文而非遗漏）：附属文件**能被读不能在容器里执行**，沙箱只挂载 workspace（§8.4）。

- **`app/config/refs.py` / 声明与授权的分工**（由 `ConfigSnapshot.validate` 调用，T9.4 已落地、T10.1 补上 agents 一半）：技能与子代理 frontmatter 的 `allowed_tools`/`tools`/`exclude_tools`/`model`/`permission_mode`/`max_turns`/`timeout_s` 与 `tools.yaml`/`mcp.yaml`/`provider.allowed_models`/`permissions.yaml`/`settings.limits` 的交叉校验，从"config-check 抱怨"移到"这一代不存在"——§8.5 那句"必须通过 snapshot 校验"自此字面成立。五条口径：① **一个判据、两个读者**：`check_tool_reference` 住在 refs 层，boot 路径（`validate`，两类资源）与 audit 路径（`check.py` 判 permission 规则）共用同一措辞与同一 `path` 拼法（frontmatter 的键名：`allowed_tools`、`tools`、`exclude_tools`、`model`…），因为把 `if ref not in enabled` 抄两份就是漂移的开始；`check.py` 自此既不判技能也不判 agents。两类资源共享 `_tool_declaration_issues`（成员资格 + deny 交叠整套复用），新增第三种声明只需调用它。② **越界 = error**（引用被关掉的工具、模型不在 allowlist、`mcp__<server>` 没注册、模式不在 `allowed_modes` 或被 `policy.disallow_bypass` 拦下、子 run 预算超过 `settings.limits`），与坏 YAML 同一扇门：boot 拒启动、reload 保留旧快照且不消耗版本号；插件贡献的资源同判（出口是 `plugins.yaml` 的 `enabled`，ADR-011），因为"丢掉那一条"会让能力面静默变小（§4）。③ **同一个 frontmatter 里两种严格度是有意的**：白名单（`allowed_tools`/`tools`）是**声明**形——引用的工具必须本代际启用，否则那条声明永远兑现不了；黑名单/护栏（`exclude_tools`、权限规则 pattern）是**护栏**形——只要名字能解析，被关掉的工具被"再排除一次"无害。④ **声明不授权**——`app/permissions/**` 看不见资源：不许 import `app.skills.*`/`app.subagents.*`、不许读 `.skills`/`.agents` 属性、不许出现 `allowed_tools`/`exclude_tools` 字面量（AST 守卫），另有一组行为用例把"把一个更宽的声明喂给引擎"的裁决逐字段比相同；被 `permissions.yaml` **无条件** deny 的声明只报 **warning**（带 principal 的规则不算整工具），因为那是两个已评审文件在打架，而"规则说最后一句"本身是设计不是故障。⑤ 装配期的 cross-file **warning 自此进 `snapshot.issues`**（此前 `validate` 的结果只在拒绝时用一次，warning 会被算完就丢），而 `ConfigStore.swap` 对每个候选还要再跑一次 `validate`，所以 `dedupe` 从 `check.py` 上移到 `app/config/issue.py` 做唯一作者——一次错误只印一行。

- **`task` / 子 run 的派生面**（`app/tools/builtin/task.py` + `app/agent/spawn.py`，T10.2 已落地）：M10 的第三个接缝（前两个是 M8 的 HITL 与 M9 的 skill_load），也是第一个**跨 run** 的。分工一句话：**assembly 是"一条 run 如何诞生"的唯一作者，spawn 是"一次委托意味着什么"的唯一作者** —— 派生不重写建 run 的顺序，而是调用装配层新公开的四个件（`child_context` / `run_tools` / `release_with_run` / `retire_run`+`close_out`），所以子 run 的 gate、workspace、lease、recorder 与父 run 出自同一份配方（两份配方会在"某个调用有没有被记账"这种字段上漂移）。
  - **工具层只声明，运行时只实现**：`TaskChannel` 协议与 `TaskReport` 接缝值住在 `task.py`（同 `QuestionChannel`/`PlanChannel` 的姿态），`SubagentSpawner` 住在 `app/agent/spawn.py`，两者由 `ToolContext.subagents` 相连；`None` = 这个 dispatcher 不是 assembly 建的，回答可读拒绝而不是编造一个没人监督的子 run。守卫因此按**包分工**重画：`app/api`/`app/agent` 仍禁 `app.subagents.defs`（文件与栅栏那一半），放开 `app.subagents.index`（`resolve_agent` 是 `(entry, snapshot)` 的纯函数，T10.1 写它就是为了"派生路径与 dump 不能各说一套"），另有专测钉住 spawn 读索引、不读文件。
  - **子面 ⊆ 父面是结构事实而非检查**：子的 registry 由**父 registry 的 bindings** 过滤后 `ToolRegistry.build` 重建（限额与门控仍只有一个作者），所以一个声明无论写什么都拿不到父没有的东西。三种声明三种答案：`tools` 省略 = 继承**减去 `task`**（默认不嵌套，这才让 depth 上限成为"没人正常会碰到"的界）、`tools: []` = 一个工具都不要、显式列表 = 定义在**申请**自己的面（写了 `task` 才允许再派生一层）；`exclude_tools` 最后减（护栏压过白名单：两个文件打架时窄的那个不会造成伤害）。
  - **三个预算三个作者**：`MAX_SPAWN_DEPTH`=2（按 `run.parent_run_id` **链走行**得层级，不信任自己写过的 params —— 那个值会被子 loop 的终态审计覆写；走读有界，环路读作"太深"）、`MAX_CHILDREN_PER_RUN`=4（每父 run 在飞子数，check 与占位必须在同一 await-free 段里，否则一次并发派生能双双通过）、墙钟 = `min(agent timeout_s, 父 run 的剩余预算)`（子不得比父活得久，否则 `limits.wall_clock_s` 从"一条 run"退化成"一个 agent"）。**刻意不设进程级子 run 总数**：那是配额，配额已有作者（T13.4），本片只把"今天 `RunManager.live_count` 把子 run 也算进去"作为问题交下去。**数字住在代码常量而非 `settings.limits`**（同 `steering` 的两个数、`DEFAULT_INTERRUPT_TIMEOUT_S`），放宽它=改代码走评审。
  - **子只回答，不对话**：历史只有那一段 brief（持久位置是父的 `tool_call.args_json`，因为 prompt 是模型写的不是用户写的，所以它不该占一条 `role='user'` 行）、`steers=None`、**不接 approvals/questions/plans** ⇒ 子的 `ask` 走 M7 的 fail-closed 终局拒绝（**T10.3 已把 approvals 接回，且只 offered `once`；`questions`/`plans` 仍不接**，见下一条）；但子的 gate 与 prompt **仍读同一个 `ThreadModeStore`**——key 是 `(user, thread, 代次)`，共享它是"**同一条会话只有一个生效档**"唯一的保证（会话被切进 `plan` 就不能靠派生绕过地板；T10.3 把这句话收紧到它真正兑现的形状——**父子同判**，而不是"子永不宽于父"：定义可以声明比 thread 行更宽的档，因为声明是评审过的文件，而 thread 的 live override 一旦存在就压过两者）。子在 T10.2 里没有任何写这张表的通道，T10.3 接回 approvals 时也把"可记住"那一档摘掉，所以"子被批时悄悄改写父"仍结构上不可达。
  - **等的形状**：`RunHandle.wait(timeout=…)` 而非 `asyncio.timeout` 套 `gather`（读者放弃不得杀死被等的 run），故 `task` 声明 `self_bounded`、dispatcher 不再套 `tools.yaml` 的每次调用超时——截止是"子自己的 budget"，那个数任何 config 文件都表达不出来（`tools.yaml` 再写一个就成了第三把没人交叉校验的秒表）。超时与取消两条路都 `runner.cancel(child)`：取消到达时把子一起带走是 handler 的自洁而非 T10.3 的转发工作，一个没人读答案的子 run 是纯粹的浪费；超时后再等一次子的终态，为的是把它已写下的最后一段文本带回报告。
  - **回灌与失败码**：子的 final_text 成为父的一条 tool 结果并**照常进 `<untrusted>`**（它不是装配期被评审过的指令，而是一个读过不可信输入的模型的散文——`INSTRUCTION_RESULT_TOOLS` 里加它就是 §8.5 的洞；且该名单要求成员是只读 builtin，`task` 结构上进不去）。`ToolFailure` 只新增 `subagent_budget` 一个码（"被一条限制拦下"≠"工具坏了"，T13.7 的审计要求不解析文本就能区分），其余按既有先例复用：未知名字 = `args_invalid`（`_exec` 的"只有解析后才发现"先例）、超时 = `timeout`（`plan.py` 的复用先例）、其余 = 默认的 `handler_error`。
  - **权限姿态**：`kind=agent` 且非 `read_only` ⇒ `default` 档每次派生都 ask（派生花的是部署的钱与用户的 workspace，与任何副作用同级）；`plan` 档被属性表 deny（`_PLAN_OK_KINDS` 不含 `agent`："计划不委托"）；`acceptEdits` 仍 ask（预批的是编辑，不是代劳）。运维要免审就加一条 `allow task`（或 `task(reader)`，permission target 是定义名，同 `skill_load` 的 slug 语法）——那是 `permissions.yaml` 的决定，不是 `tools.yaml` 的开关。
  - **不做（本片时点）**：子事件转发与 `subagent.started/finished` 两帧（T10.3 已落地，见下一条）、子的权限上抛（同上）、前端父子树（T10.4）。
- **委托的"外面那一半"住在 `app/agent/forward.py`（T10.3）**：spawn 答"子怎么诞生"，forward 答子跑起来之后别人怎么看见它、父欠它多少时间。四条口径：
  - **汇入是读侧一个谓词，不复制行**：子的 recorder 出生即带 `source_run_id=父`（`RunRecorder` 本来就有这个形参），`sse._items` 的过滤由 `run_id==bound` 变成 `joins_stream` = `run_id==bound or source_run_id==bound`；**空串两侧都读作"无"**（一条忘了填的行不能汇入所有流）。生命周期是**另一个**谓词 `owns_stream`（`run_id==bound`）：子在 `task` 调用内部到达自己的终态，父的流不能因此关闭——把两件事合成一个谓词就是这里最容易被改错的地方。收益是 `event_log` 不翻倍、`seq` 各归各、`?run_id=父` 与重放同一条路径（"流上与重放必须一致"不需要第二处维护）；depth-2 时孙只汇入子那条流，根经子的卡片下钻——把根 id 冗余进每一行会是 `run.parent_run_id` 的第二作者。
  - **边界两帧由父写**：`subagent.started/finished`（`SubagentStartedPayload{run_id,agent,call_id,depth,max_turns,deadline_s}` / `SubagentFinishedPayload{run_id,agent,status,code,turns,total_tokens,waited_ms}`）出自**父的 recorder**，因为不变量#1 只允许父的 task 往父的 `seq` 上追加；`status` 只有四个结束态（`refused`/`unavailable` 从未建 run，没有要闭合的边界），且两条路（超时、取消）都必须发 finished——started 已在册，一个不闭合的委托是"trace 停止相信某件事"。写帧 best-effort：写不进去是少一条边界，不是一次失败的工具调用。
  - **人的注意力不算预算**：bound 到期时先问 `human_wait_bound`——子行 `awaiting_input` 且有 pending interrupt 就改等**那一行的 `timeout_at`**（行是权威：deadline 不随 reload 变，`expire_overdue` 保证过期的 pending 一定消失，所以这里算出的延长永不会长过它数的那个问题；`interrupts=None` ⇒ 不可证的延长一律不给）。parked 的那段计进 `TaskReport.waited_ms` → `metadata["waited_ms"]` → `ToolOutcome.waited_ms`，即 M8 给 `ask_user` 建的退款通道（loop 的 `waited_s` 从墙钟里减掉）；只有非 parked 腿推进 `spent`，故子的**工作**时间仍 ≤ `min(timeout_s, 父剩余)`。腿按整段记账（parked 或 work，不拆分）：拆分需要一个计时器，而"少算一次子的工作"远好过"因为人读得慢就杀掉它"。
  - **子的权限请求上抛，但不可记住**：`run_tools(subagent=True)` 自此**接** approvals（`questions`/`plans` 仍不接线——子的通道是它回给父的报告，而 plans 是 `ThreadModeStore.set_mode` 的唯一授权写者，不接它才让"子不能改这条会话的审批姿态"成为结构事实），同时以 `ToolDispatcher.remembered_approvals=False` 调通道 ⇒ `permission_prompt(remember=False)` 让**行上**没有 `grant_pattern`、只 offered `once`。理由与 §13-D6 同一条：session grant 的 key 是 `(user, thread, 代次)`，为一次委托点的"记住"会放宽派生它的父与该会话之后每个 run；在写入处不可表示，`PermissionApprovals.answer` 那条既有拒绝（"no expressible session scope"）才是兜底而不是唯一防线。
  - **取消与重启**：子的 `CancelCheck` 沿 `run.parent_run_id` 链读位（有界、遇环即停），所以父被另一条连接取消、或父的 task 已不在，子仍在自己的下一个边界停下（在飞那一半 T10.2 已做：`_stop`）。重启语义定死为**子树随根回收**：`reclaim_active` 的 keep 谓词加 `parent_run_id IS NULL`（子的 park 没有可续跑的形状——persona、收窄面、brief 都随派生它的 task 消失），`reclaim_dangling` 随后 `InterruptRepo.cancel_pending_for_runs` 把它们落 `cancelled`（`ReclaimReport.cancelled_interrupts` 报出来；终态 run 旁边的 pending 行＝角标数着、对话框能答、没人认领的卡），`RunAssembler.resume` 对非根行回 `reason="subagent"`（它重建的是**用户的** run：thread 行的 model/mode、整代际 registry、代码 persona、过滤掉子行的历史——拿它跑子会在错误的授权下花掉一次真请求，而每一列看起来都正常）。恢复面因此仍只有一个作者，父按 T8.2 的 self_bounded 规则重派一条新子。
  - **会话 mode 的关系（§9 T10.3 要求定死的那半）**：生效档 = **线程的 live override ?? 定义声明值**（`_birth_mode` 的实现即此），子的 gate 与 prompt 读同一张表；所以定义的 `permission_mode` 是**起始姿态，不是地板**——同一次点击对用户 run 解禁就对子解禁，地板仍只有操作者那一份（`allowed_modes`、`policy.disallow_bypass`、plan 对 write/exec 的 deny）。反方向由结构挡住：子没有任何写这张表的通道（见上）。

## 7. HTTP API

前缀 `/api/v1`。**鉴权豁免是显式白名单，而且是 `(方法, 路径)` 二元组**：免 session 的端点只有 `POST /auth/login`、`POST /auth/register`（开放注册，受 per-IP 限速；`registration.open=false` 可关）、`GET /healthz`。白名单由 `app.auth.deps.SessionAuthMiddleware` 在路由之前执行（不是路径前缀规则：前缀会把将来 `/auth/` 下的新端点默认变成免鉴权）；未命中白名单又没有有效 session 的请求一律 401，**装配错只会让登录不可用，不会让数据可访问**。处理顺序：session 解析 → CSRF（T3.4）→ 路由。其余全部要求 session cookie，**包括 `/auth/me`、`POST /auth/logout`、`POST /auth/password`**。

**没有 `/admin/*`**（无 admin 角色，ADR-004）：运维动作全部走 shell（SIGHUP / `python -m app.config` / `scripts/*.py`）；用户侧完整配置面不外泄，只留脱敏视图。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/register` `/auth/login` `/auth/logout` `/auth/password` | 注册开放、无首账号特权；`status` 仅运维 CLI 可改 |
| GET | `/auth/me` | 当前用户 + 能力位（也是 CSRF token 签发点之一） |
| POST | `/threads` | `model`/`permission_mode` 必须 ∈ snapshot 允许集合 |
| GET | `/threads` `/threads/{id}` `/threads/{id}/messages` | 列表（游标分页）/详情/历史 |
| POST | `/threads/{id}/messages` | 202 + `{run_id}`；`client_msg_id` 幂等；`attachments` = 保序 `[{attachment_id}]`（M14/T14.5：校验→建行→消费，拒绝走 400 具名 `details.reason`；幂等重放在消费之前返回，ids 不会被双花） |
| POST | `/threads/{id}/attachments` | multipart 单文件 staged 上传（M14/T14.3）：流式计数超限 413 `payload_too_large` 且不留行不留文件；`media_type` 由 magic bytes 定（png/jpeg/gif/webp 才认 `image/*`，自报只信窄白名单）；落盘路径零用户字符串；201 + `AttachmentView` |
| GET | `/threads/{id}/attachments/{aid}` | 附件字节读回（缩略图/下载）：`Content-Disposition: attachment`、`Cache-Control: private, no-cache`；无 thread/无行/非属主/错配/字节已删一律同一 404 形状 |
| GET | `/threads/{id}/stream?run_id=` | SSE（§6.3） |
| GET | `/runs/{id}` `/runs/{id}/events?after_seq=&limit=` | trace inspector 分页读 |
| POST | `/runs/{id}/cancel` | 置 `cancel_requested`；幂等 |
| POST | `/threads/{id}/steer` | 运行中追加引导，下一 turn 边界注入（**T10.2 起目标恒为根 run**：`active_for(root_only=True)`，子 run 没有引导队列，指过去就会留下一行永远读不到的引导）。**T8.6 落地口径**：body `{content, client_msg_id?}`（**无 `run_id`** —— 客户端指 thread，服务端认当时活跃的 run；无 `attachments`），**202** + `{run_id, thread_id, message_id, seq, run_status, replayed}`；引导 = 一条带 `kind:'steer'` 标签的 user 行，`run_status='awaiting_input'` 时它排在答案之后（§6.4 的注入次序）；拒绝具名 `details.reason`：`no_active_run` / `steer_queue_full` / `duplicate_client_msg_id`，400 走空或超 4000 字 |
| POST | `/threads/{id}/compact` | 强制压缩上下文 |
| GET | `/interrupts?status=pending` | 待办审批角标（T8.2）：`{interrupts:[Interrupt], truncated}`，按 `created_at` 倒序；给 `truncated` 而不给总数——队列在读的过程中被答掉。刻意无 `GET /interrupts/{iid}`（单行读是 SSE 帧之外的第二条得知路径） |
| POST | `/interrupts/{iid}/resolve` | `{response, scope?: once|session}`；resolve 必须带用户身份（T8.2）：`response` 按**行上的 kind** 校验（T8.3 起分发在 `app/hitl/answers.py`：permission⇒`PermissionAnswer`、question⇒`QuestionAnswer`，未落地的 kind 明确 400 指名里程碑；是"行决定处理器"而非"payload 形状决定"）、`scope` 与 `response.scope` 不许互相矛盾、给 question 带 `scope` 是 400、**请求里没有 pattern 字段**；响应 `{interrupt, delivered: waiter|resumed|recorded, resume_reason?, resumed_calls}`——三种是不同事实，端点报告发生了哪个。`SessionGrantStore` 的唯一写入口 |
| GET | `/capabilities` | 用户视角：可调用的 tools/skills/agents（名称+描述+是否需审批）；**不含**来源 hash、MCP 命令行、hook matcher、插件路径 |
| GET | `/mcp/status` | 已脱敏：server 名称、连接状态、工具数、last_error |
| GET | `/usage/summary` | 当前用户用量与预算余量（无 `?user_id=` 变体 —— 没有能看别人数据的角色） |
| GET/POST | `/workspaces/current(/reset|/file?path=)` | 沙箱状态 + host 侧读文件（渲染 diff）；reset 只清容器与临时状态 |

错误响应统一信封（`app/core/errors.py`，T0.3 已落地）：`{"error": {"code", "message", "request_id", "details?"}}`；`code` snake_case 稳定，一个 code 只映射一个 HTTP status（框架校验失败为 `validation_failed`/422，与端点抛出的 `invalid_request`/400 分离）；5xx 只回泛化消息，traceback 仅进日志。

## 8. 安全模型摘要

逐条完整版见 plan §8；此处为不变的安全姿态。

- **认证**：口令 `hashlib.scrypt(N=2**15, r=16, p=1, dklen=32)`，**参数与 salt 随行入库**（`users.pw_alg` = 参数串、`users.pw_hash` = `hex(salt)$hex(dk)`），因此提代价只需改一处默认值 + 登录成功时重写；比较用 `hmac.compare_digest`，未知账号的登录同样付一次 KDF 代价（防时序枚举）。session 为 opaque token（`vanilla_session`），DB 只存 sha256，cookie `HttpOnly; SameSite=Lax; Secure(prod)`，滑动 30 天：剩余 ≤ TTL/2 才续期并重新下发 cookie，`last_seen_at` 按 1h 粒度刷新；**吊销 = 删行**（没有 revoked 标志可被遗忘），且 `status='active'` 谓词在解析查询的 JOIN 内 —— 禁用即刻掐断已在世的 session。改口令需当前口令，并吊销其余 session。登录限速（IP+email，T3.4）。没有 cookie 签名密钥 —— 查表式校验不需要它。
- **授权**：所有 repo 查询强制带 `user_id` 谓词；除 `/capabilities` 外一切端点只按 principal 取数（不得用他人 id 作查询参数）。权限分层只有"HTTP 面（任何注册用户，看自己）vs shell 面（运维）"两层。
- **CSRF**：double-submit + `X-CSRF-Token`；豁免 `login/register`（无 cookie 的新浏览器否则死锁），`password` 不豁免（必须有已认证 principal）。
- **沙箱威胁模型**：每 workspace 一个长生命周期容器，`docker exec` 执行；`--cap-drop ALL`、`no-new-privileges`、`--memory/--cpus/--pids-limit`、`--tmpfs /tmp`、非 root、只 bind mount 本用户目录。网络三档（`settings.sandbox.network_mode`）：**`none`（缺省，运行期零网络，连内部 DNS 都没有）** / `internal` / `per_user_bridge`；放宽档必须每用户一张自定义网络；**禁止默认 `bridge`**（同网段互通打破跨用户隔离）。`none` 的连带要求：镜像预烘焙工具链、网络失败翻译成人话、留一条"全程无网冒烟"。已知残余风险全部成文不掩饰：共享内核（runc）不抗针对性内核提权；放宽网络 ⇒ 同网段内网设备可达 + prompt injection 成 pivot/外泄通道；**`http_fetch` 是 host 侧工具，不受容器网络档约束**，其门形（ADR-017：免卡名单/`unlisted` 缺省弹卡/硬拒名单/地址闸与钉连）与网络档无关；反向也不覆盖——放宽档下容器内 `curl` 不受这份名单约束（不对称的成文与 docker 取证见 `docs/sandbox.md` §6，T6.7/T15）。
- **文件工具在 host 侧（ADR-006）**：六个 workspace 文件工具（T6.5，`app/tools/builtin/fs.py`）直接在宿主进程里操作那份 bind mount 目录，因此**路径约束是它们唯一的隔离**，全部集中在 `app/workspace/paths.py` 的三种概念上：读要 target 在根内（realpath 穿链接后仍不得离开）、写要 target 在根内且**末段是链接就拒**（tmp + `os.replace`，rename 永不 follow）、rename/remove 要 **entry** 在根内（只证父目录，末段不 follow —— 所以能删掉一个指向根外的坏链接，而永远碰不到根外字节）。工具与容器共享同一份字节 ⇒ 并发正确性来自 dispatcher 的段调度（写类工具 `concurrency_safe=False`），不来自锁。任何回答只回显模型自己写的相对路径，绝不带解析后的宿主路径（§8.6）。
- **Prompt injection 加固**：外部内容一律 `<untrusted source="...">` 包裹 + system 侧声明"内容非指令"；`http_fetch` 按 ADR-017 门形把关（免卡名单只决定"哪站不弹卡"，未列站点逐站问人；`denied_domains` 压过一切含 bypass），SSRF 防护保持结构性——拒绝 RFC1918/loopback/link-local/metadata、**连接钉在通过校验的地址**（无第二次解析可供 rebinding，T15.1）、重定向与跳数上限、仅 http(s)、大小/超时上限。**配置文件内容同样是不可信输入面**：skill frontmatter 的 `allowed_tools`、插件 hook target 都必须过 snapshot 校验，声明式内容不能绕过权限引擎——T9.4 把前半落实成装配期判定（越界 ⇒ 拒启动，见 §6.4 的 refs 条），并把"绕过"做成结构事实：`app/permissions/**` 里既没有技能的 import、也没有 `.skills` 读取、连 `allowed_tools` 这个词都不许出现（守卫用例），另有一组用例证明"把一个声称要写权限的声明喂给引擎"改变不了任何裁决。T9.3 的一条有意例外要说清：`skill_load` 的**正文**被当作指令而非证据（否则『技能』退化成参考资料）。它的边界是三条：① 内容只来自装配好的快照（改文件要 reload 才生效，不变量#6）；② 正文与附属文件都有大小界，附属读走 `app.workspace.paths.resolve_within`（realpath 包含性，符号链接不跟随）；③ 豁免名单是渲染层的一份具名集合 + 『名单内每个工具必须是只读 builtin』的守卫用例，而不是 spec 上可由工具自证的开关。代价成文：一个 `enabled` 但未 `trusted` 的插件所贡献的 skill 正文同样落在信任区内——插件的 skill 文本因此与 `plugins.yaml` 本身同级，是一次评审过的提交内容（ADR-011 把 `trusted` 只给进程内 Python 的那条界线并未移动）。
- **Secret 处理**：来源只有进程 env 与 `config/*.local.yaml`；注入容器按名 allowlist；**事件 payload、日志、tool 输出共用同一 redactor**（sk-/Bearer/JWT/PEM 模式）；"在日志里脱敏但在事件里原样发出"不算脱敏。
- **配置信任边界**：`config/` 的写权限 == agent 能力授权。服务账号对其无写权限；启动与 reload 检查 world-writable/属主，违规拒绝启动（dev 开关下打醒目告警）；hook command target 必须是仓库内已存在、非 world-writable、不含 shell 元字符的可执行脚本（argv 直传）。
- **插件信任**：`enabled` 控制装配、`trusted` 才允许进程内 Python entry point（in-process == service 权限）；两者都是需评审的文件变更，不存在"运行时管理员点的勾"。
- **权限不可自批（T8.4 把同一条纪律扩到"换档"）**：run 内永不写规则文件；`always` 档已删除；`session` 授权只进进程内 `SessionGrantStore`（T7.4：key = user+thread+pattern **并带快照代次**，重启/reload 即失效，双界 LRU）并写 `audit_log`；审批必须来自带用户身份的 resolve 请求，且**只能落引擎为该 interrupt 记录的那条 pattern**（客户端自带 pattern = 一次点确认扩权到整工具；T8.2 起 `PermissionAnswer` 这个线模型里**没有** pattern 字段，多余键被 `extra="forbid"` 拒掉，所以这条不靠 handler 记得校验）；grant 只降级 `ask`，deny 与 plan 地板翻不过。**文本受众（§13-D6）**：配置身份（`rule_source` 的 `file:line`、文件名、schema、YAML 形状）不进 prompt_json、不进事件、不进模型可读 tool result（T7.3-T7.5 期间曾经 `reason` 漏出文件名与行号，T7.6 已修并钉测）；规则 `note` 与 `grant_pattern` 相反——它们是要显示给用户与模型看的解释文本，所以 note 按对外文案写，内部信息写 YAML 注释。
- **派生不是豁免，是一条新的副作用**（T10.2）：`task` 是 `kind=agent` 且非只读，所以 `default` 档每次派生都弹一张审批卡（卡上的 target 是定义名 `task(reader)`，同 `skill_load` 的 slug 语法），`plan` 档由属性表 deny（`_PLAN_OK_KINDS` 不含 `agent`），`acceptEdits` 仍 ask。子的工具面在**父面之内**由定义收窄，且子拿不到 `approvals` 通道 ⇒ 子自己的 `ask` 是终局拒绝（fail closed，不是"悄悄放行"也不是"挂在一个没人看见的等待上"）。子读同一张 `ThreadModeStore`（key 含 thread）⇒ 会话被切严时子一起变严，子写不了它 ⇒ 委托不可能反向放宽会话。**已知边界**：`run.parent_run_id` 与 `run.agent_name` 让审计能回答"哪个子 run 由谁派生"，但子 run 的 token 花费今天仍计入同一 `usage` 台账的同一 user —— 配额侧的问题交给 T13.4。
- **配额闸门（开放注册 + 全局单 key ⇒ 硬需求）**：per-run（max_turns/墙钟/单工具输出字节）、per-user（`max_concurrent_runs`=1 默认/`daily_token_budget`）、**global 两道硬闸**：`global_hourly_tokens` 账户级熔断（N 个用户各自不超限、合计也能烧穿同一把 key）与 `sandbox.max_live_containers`（核定原则 `containers × per-container memory ≲ 宿主可用内存的 1/3`，默认 8 须在部署时按实际资源复核）。超限返回 429 排队提示，不静默丢弃。
- **开放注册护栏**（T3.3 落地）：两个独立的进程内滑窗桶 —— 每 IP 每小时**尝试**数（畸形请求也计数，且在 scrypt 之前消耗）与每 IP **每日建号**数（只在真的落库时扣减，所以被拒的请求不吃配额）；`registration.open` 一键关；口令强度下限 12 字符写在 `app/auth/registration.py`（放宽它=改代码走评审，不是配置项）；邮箱只做形状校验，无 MX/投递声明；新账号取最保守预算档且异常用量写审计、可 CLI 一键 disable；`/capabilities` 不外泄配置结构。**它是刹车不是墙**：进程内计数、重启即清，「只有真人能注册」仍是 §13.2-Q9 的开放问题。**残余风险由部署者显式确认**：公网监听 + `open=true` 时 `config-check` 报 error。

## 9. HITL 与权限语义（运行面）

- 统一 `interrupt` 机制（权限审批 / `ask_user` / plan 审批 / MCP elicitation 共用）：写库 → `INTERRUPT_RAISED` → 进程内 Future → resolve 唤醒；timeout→expired；崩溃重启后 pending 仍可 resolve。**机制层 T8.1 已落地**（`app/hitl/interrupts.py` + `app/db/interrupts.py`）：状态位由 service 写（raise 时 `running→awaiting_input`，醒后等待方自己恢复；resolve 永不碰 run 状态——它是门外动作，行归 terminal 的作者），终态一律 repo CAS（输家采纳行；`response`/`resolver_user_id` 恰属于 `resolved`），取消走 shielded settle 保证行不留 pending；词表无 `INTERRUPT_EXPIRED`，expired/cancelled 结局借 `interrupt.resolved` 事件的 `status` 字段表达（published value 不可改名）。**生产 run 路径的调用点 T8.2 已落地**（`app/hitl/prompts.py` + `app/hitl/permission.py` + `app/api/interrupts.py`）：驻留做在 **dispatcher 的 ask 分支**而不是 gate 里——gate 是快照的纯函数，而「行停 `pending`、批准后才 `mark_running`、拒绝/超时/取消各落一个终态」是行生命周期；接缝是 `ToolDispatcher` 侧声明的 `ApprovalChannel` 协议（与 `ToolGate`/`ArtifactWriter` 同风格）。`GET /interrupts?status=pending` 是角标读面，`POST /interrupts/{iid}/resolve` 自此是 `SessionGrantStore` 的**唯一**写入口。跨重启续跑读的是行不是 future：`InterruptRepo.latest_for_tool_call` 按调用行读回已答记录（已终态→采纳、仍 pending→`await_open` 重新挂上且不二发 `interrupt.raised`），`RunAssembler.resume` 重建同一 run 行的 task，`loop.ResumePoint` 让那条已批准的调用**在问模型之前真被重放**（参数取历史里模型的原文；`repair_history(pre_answered=…)` 防同一 id 出现两条答案）。人等待时间经 `ToolOutcome.waited_ms` 从 run 墙钟退还（默认 `wall_clock_s` 1800 == 审批窗，不退还即「审批慢=run 超时」）。**`question` 这一类 T8.3 已落地**（`app/tools/builtin/ask.py` + `app/hitl/questions.py` + `app/hitl/answers.py`）：同一个机制、另一个通道，且等待发生在 **handler 内部**——所以三件事必须不同：① 调用行驻留期间是 `running` 而非 `pending`（等人与其执行是同一件事，退人时间靠 `ToolResult.metadata['waited_ms']`→`ToolOutcome.waited_ms` 并同时从 `duration_ms` 扣掉）；② dispatcher 对声明了 `ToolSpec.self_bounded` 的 spec **不套 per-call `asyncio.timeout`**，截止唯一由 `interrupt.timeout_at` 给（两个钟赛跑时外层先到期会把 run 行留在 `awaiting_input`，见 §9 T8.3）；③ `ask_user` 是 `read_only`+kind=`interactive`，属性表直接 allow——**问题之上不会再叠一层审批**，否则一次决策两个卡。答案侧全部约束读 server 行上的 prompt（`selected` 必须是该题被 offer 过的 label、单选取一、index 一一对应、`allow_other` 由 prompt 而非客户端决定），与"不接受客户端自带 pattern"是同一条纪律；`QuestionAnswer` **允许自由文本**（`other`）而 `PermissionAnswer` 禁止，理由是载荷身份不同：前者是用户对自己 agent 说话（同 chat 输入，回灌时经 `wrap_untrusted` 中和控制标记），后者是往审批按钮上接一个文本框。question **不 mint grant、不写 audit**（§8.9 的身份要求由 `interrupt.resolver_user_id` 满足；`AuditAction.approve/deny` 专指权限结局，不为"答了一题"扩词表）。 **`plan_approval` 这一类 T8.4 已落地**（`app/tools/builtin/plan.py` + `app/hitl/plans.py` + `app/permissions/thread_modes.py`）：同一个机制、第三个通道，且它是四类里唯一**效果会改变后续调用裁决**的。两条非对称是设计而不是遗漏：`enter_plan_mode` 只能把会话变严 ⇒ 免审、不写 interrupt 行（但写 `audit_log.thread_mode` —— 一个只在内存里生效的事实必须留痕，同 `SESSION_GRANT` 的理由），`exit_plan_mode` 是唯一的放松 ⇒ 必须等人，且**目标 mode 由用户在卡上从服务端候选集里挑**（`PlanPrompt.modes`：`allowed_modes` ∩ `(default, acceptEdits)`，`bypass`/`plan` 永不入候选；答案只认行上 offer 过的值，与"不接受客户端自带 pattern"是同一条纪律）。两处与既有通道不同，都成文在代码里：① **effect 由答案侧写、由采纳侧重建**（`ThreadModeStore` 的 key 是 `(user, thread, 快照代次)`；"答案落在旧进程、run 在新进程重启"时由 `latest_for_tool_call` 读回的**行**重新导出效果，并补一条审计，按 `(iid, 代次)` 去重）；② **生效 mode 有五个读者必须同源**——`modes.decide`、`_reason`、`PermissionResult.mode`、`PermissionAsk.mode`（审批卡上原先取的是**出生** mode，不改则切换后每张卡都谎报 plan）、以及 `ContextBuilder` 每轮渲染的 `permissions` 段。提示词跟随是 `ContextBuilder` 的一次有意的例外：它仍按快照一次装配，但 `_Assembly` 改成**按 mode 缓存**，且重渲染只动 `permissions` 段（时间戳钉在 run 出生刻），`params_json` 因此同时记 `permission_mode`（出生）与 `permission_mode_live`（本次装配）+ 一条稳定 note 码 `mode_switch_in_session`。`/resolve` 自此路由三类，只剩 `elicitation`（T11.x，由远端 MCP server 的 client 回答）是永久 400。
- 权限决策合成序（T7.1/T7.2 落地，`app/permissions/`）：**policy 闸（disallow_bypass 的引擎端第三道）→ 规则并集（operator ∪ `mode_presets[mode]`，效果优先 deny > ask > allow、不看特异性）→ plan 地板（副作用 kind 无条件 deny，压过 allow 规则）→ bypass 降级（ask→allow，deny 仍硬）→ 属性表**（read_only→allow；acceptEdits 预批"编辑"= kind=write ∧ ¬destructive；其余 ask）。`PermissionEngine`（T7.3）实现 dispatcher 的 `ToolGate`，每条 run 以其快照 + 线程模式构造、注入 `ToolDispatcher`——规则自此在运行时真生效。三路径落到 `tool_call`：allow 记 `permission_effect='allow'`、`rule_source` 为 loader compose 出的 `config/permissions.yaml:<line>`（插件/preset 无行号退 `#<index>`）；deny 记 `'deny'`；**ask 自 T8.2 起驻留等待**——行停 `pending`（`started_at` 仍 NULL：没人批准就没有开始），批准后进 handler 并把答案记成 `grant_scope='once'|'session'` 而 `permission_effect` **仍记 `ask`**（谁问的 / 答案值多少，两列两个事实，列语义未变）；拒绝、超时、取消三种结局都落 `denied`/`cancelled` 并把机制 + note + pattern 写进模型可读文本。没有 channel 接线的构建仍走 M7 的终局拒绝（fail closed，而不是造一个没人能答的等待）。`PermissionResult` 是引擎与 GateDecision 之间的富类型（reason 逐层成句；T7.4 起 `suggested_grant`/`grant_pattern` 由引擎填）。**grant 层（T7.4）在属性表之后、投影之前**：`ask` 查进程内 store（匹配复用规则 grammar 的 allow 语义，复合目标不并集），命中即降 `allow`、`grant_scope='session'` 落 `tool_call`，而 `rule_source` 仍指那条 ask 规则（谁问的 / 谁放的，两列两个事实）；deny 路径不进这条路。模式行为表见 `config/README.md`。
- `session` 授权存活边界 = 同一 thread 内、进程重启或 reload 即失效（无额外 TTL）。写入口只有 resolve，且只记**引擎为该 interrupt 写过的那条 `grant_pattern`**（不接受客户端自带 pattern）；generation 取「答完之后的那段 run 实际会用的那代」——在世 waiter 用 `run.config_version`，续跑用当前代次（出生快照已随进程消失）。§8.9 的审计痕迹在 `audit_log`（`approve`/`deny` + `session_grant`），效果本身不进 DB。
