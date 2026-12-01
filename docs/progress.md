# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M6）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M5）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M6）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。

- **当前状态（2026-12-01）**：**M6 进行中**——**T6.2 ✅**（`tools/dispatcher.py`：段间有序的并发调度 + per-tool 超时 + 结果 spill + `tool_call` 行生命周期，见 §2 与 `plan.md` r3.44 行）、**T6.1 ✅**（工具声明面 `tools/base.py` + 由 snapshot 构建的 `tools/registry.py`，见 §2 与 `plan.md` r3.43 行）；此前 **M5 收官**——**T5.5 ✅**（thread 侧栏/切换/标题、markdown、capabilities 侧栏、注册页、错误/重连，见 r3.42 行）、**T5.4 ✅**（前端骨架 + 三条 lib + 登录页 + 流式面板 + 浏览器实跑，见 r3.41 行）、**T5.3 ✅**（线格式模型 → 一个生成的 TS 文件 + 漂移即失败 + 用真响应校验归一化，见 r3.40 行）、**T5.2 ✅ 收官**（入口切片 + a 装配层 + b REST 面 + c SSE 路由 + 评审轮）、**T5.1 ✅**（SSE 流门面，见 r3.34 行）。下一项 **T6.3**（`sandbox/base.py` + `FakeSandbox` + sandbox 限额消费 + 预烘焙镜像 `sandbox/image/Dockerfile` + `make sandbox-build`）；开放问题见 `plan.md` §13.2。

## 2. 已完成 TODO 的实现与验证记录（M6）

### M6 T6.1：工具声明面 + 由 snapshot 构建的注册表

- **任务要求**：`tools/base.py` + `registry.py` —— 注册表由 snapshot 构建（内置工具 `enabled` 位、timeout/大小按 `tools.yaml` 收紧且硬上限不可突破）、args 校验、namespace 冲突检测。验收：禁用工具不进 catalog；超限配置被钳制并 warning；非法 schema 报错。

- **范围决定（开工前用户选定）**：① **参数的单一真相按 namespace 分**——builtin 的 `input_schema` 由 `args_model` **派生**，显式传 schema 直接拒；mcp/plugin 反过来，schema 是外部事实（ADR-007 的 `tools/list`）原样声明、**没有** `args_model`。理由：两处真相迟早打架（模型被告知 `limit` 是整数、host 却拒 `"10"`，或参数被文档写了却被 validator 丢掉）。② **只做框架，不含内置工具声明表**——工具规格随各自实现落地（fs T6.5 / search+shell T6.6 / net T6.7 / 元工具 M8–M10），验收用例用测试内 fixture spec；因此 `api/capabilities.py` 的 `TOOL_METADATA` **暂不迁移**（现在迁等于向用户报空工具表），锚点改标 `TODO(T6.5)`。③ **构建期问题收集全部后抛 `ToolRegistryError`**（携带 error + warning 两份 issues，一次 `config-check` 报全），warning 留在 `registry.issues`。

- **实现口径**：
  - `ToolSpec` 是**自洽性**检查点（构造即抛 `ToolSpecError`：名字过 `app.agent.model.TOOL_NAME_PATTERN`、description 非空、`read_only` 与 `destructive` 互斥、ceiling 为正、builtin 必有 `args_model` 且不得带 schema、mcp 名字必须能拆出 `<server>`）；`ToolRegistry.build` 是**跨 spec + 配置策略**检查点（enabled 位、钳制、预算、冲突）——两层分开是因为后者的结论必须能被聚合报告，前者不能。
  - `build_input_schema`：内联 `$ref`/`$defs`（拒环、拒外部文档指针）、丢 `title`（Python 类名对模型无信息量，还会把内部命名泄进每条 transcript）、强制 `type:object` + `additionalProperties:false`、必须能 `json.dumps`。`additionalProperties:false` 是 **load-bearing** 而非装饰：pydantic 对 `extra="allow"` 的模型会吐 `additionalProperties: true`，作者忘了 `extra="forbid"` 也不能让模型被邀请去编造参数（用例钉住）。
  - `check_external_schema` 只查地板（object 类型、`required ⊆ properties`、可序列化），**无 `$ref` 的文档原样转发**——组合子（`anyOf`/`oneOf`）是远端的契约，我们不在这里重写它。`required` 指向未声明属性这条对**两边**都查：一个远端 server 完全可能发一个不可满足的 schema，那时症状是"这个工具每次调用都失败"而报错里毫无线索。
  - 限额归 registry 而非 spec：`min(entry, defaults, 工具自身 ceiling, TOOL_*_HARD_MAX)` 落在新类型 `ToolLimits`，由 `ToolContext.limits` 交付；工具专属旋钮（`bash.hard_timeout_s`、`http_fetch.allowed_domains`）刻意不进这个类型，handler 从 `ctx.snapshot` 按自己名字读——否则每加一个配置旋钮都要改 `ToolLimits`，而"通用旋钮 + 具名旋钮"的分工要到 T6.6/T6.7 才有消费者。`max_args_bytes` 额外被结果上限收口（要模型交出比我们能读回更多字节，不是任何人设的限）。
  - 三种"不给模型"分开记账：`bindings`（enabled + 有 handler + 过预算）、`disabled`（name → **谁**关的：`tools.yaml` 位 / mcp server 位）、`unimplemented`（声明了没实现）。`lookup` 的四态对模型是四种指令（`unknown` = 名字写错了、`disabled` = 别再试、`unimplemented` = 这个 build 还没有），T6.2 直接按它取错误文案。
  - **一条聚合 warning，不是 16 条**：今天 `tools.yaml` 启用的 12 个内置工具都没有实现，逐个报会在每次启动刷屏（那会教会运维忽略 warning），故聚合成一条并列出全部名字 + 指名 T6.5–T6.7/M8–M10；声明了但 `handler=None` 的走另一条（责任人不同）。
  - 预算（`TOOL_DESCRIPTION_MAX_CHARS`/`TOOL_SCHEMA_MAX_CHARS`）按 namespace 分两种处置：builtin 超限 = **error**（被评审的代码，让它变短），外部超限 = **排除该工具 + warning**（那不是我们的文本，而它会进每一次请求——50 个工具各 5 KB 描述就是每轮 25k token 的静默账单）。
  - `mcp__` 语法（`MCP_TOOL_PREFIX`/`mcp_server_of`）从 `agent/context.py` **移到 `agent/model.py`**：两边都要读它，而 context 的 AST 守卫明确禁止它 import `app.tools`（防 T6.1/T9.2 的接缝被提前抢跑），所以唯一真相只能放在 wire 层的叶子上，两处都从那里读。

- **验证**：`tests/unit/test_tools_base.py` + `test_tools_registry.py` **113 passed**，`app/tools/base.py`、`app/tools/registry.py` **各 100% 覆盖**（共享 fixture 抽到 `tests/unit/tool_helpers.py`，同 `http_app.py` 的既有做法；snapshot 走真 pydantic 模型 + `mcp_origins` 对齐，不是手搭对象）。计划三条验收各有专组：禁用工具不进 catalog（并断言 `lookup`/`validate_args` 的理由串指名 `config/tools.yaml tools.bash.enabled`）、钳制（timeout/max_result 超硬上限 → 生效值 == 上限 + 两条 warning 指名 source/path/原值/上限；defaults→entry→ceiling 的三级 fallthrough 各有用例）、非法 schema（RootModel/非 model/递归模型/不可序列化/`required` 越界）。另钉住：`catalog()` 排序与 provider 顺序无关（**直接构造**一个 bindings 乱序的 registry 来断言——build 侧本就有序插入，不这样测这条变异是活着的）、`ToolNamespace`/`ToolKind` 值集 == `0001_init.sql` 里 `tool_call` 的 CHECK（同 T4.4 对 run 状态机的守卫做法）、args 校验矩阵（空串=无参、非 JSON、非对象、超字节闸、多余键 `extra_forbidden`、`"10"`→10 的宽松数字化、`model_dump(mode="json")` 使 handler 见到的与 T6.2 写进 `tool_call.args_json` 的逐字节相同）、错误文本不回显输入值且按条目数与总长双重截断、registry 是**一个代际的值**（v1/v2 两次构建互不影响，不变量#6）、`app/tools/**` 不 import 它所服务的运行时层（AST 守卫，含禁 `subprocess`/`socket`/`platform`）。**变异自证 12 条全被杀**（去掉 enabled 位、去掉硬上限钳制、去掉同名冲突检测、去掉 `catalog()` 排序、去掉 `handler=None` 排除、去掉 builtin 目录成员检查、去掉 plugin 冒用 `mcp__` 前缀检查、让坏 JSON 静默通过、去掉 args 字节闸、去掉 `additionalProperties:false`、把 `$ref` 检测退回只看顶层键、去掉 `required ⊆ properties`）。全仓 `make test` **1461 passed**；`make lint` 全绿（ruff check/format + pyright + config-check 0 error + `gen-ts-check` 无漂移——本片不动线格式模型，生成的 TS 未变）。

- **顺带更正的文档事实**：`config/tools.yaml` 与 `config/README.md` 原先暗示"把 `enabled` 置 true 就能用"——两处都写明 `enabled` 只是**授权**，实现未落地时它不进模型可见 catalog、只会得到一条 warning；`app/config/check.py` 记下注册表交叉校验为何**不在** config-check（今天跑只产出一条 build 事实而非配置事实），`TODO(T6.8)` 挂回接线那一步；`app/agent/model.py` 的 `ModelTool` docstring 指向已落地的投影点（`ToolRegistry.catalog`）。

### M6 T6.2：dispatcher —— 并发段、超时、spill、tool_call 行

- **任务要求**：`concurrency_safe` 并行 + 写类串行、per-tool 超时、结果 spill/artifact、`tool_call` 行写入。验收：并行 safe 总耗时≈max；unsafe 串行；超时→TOOL_CALL_FAILED。

- **范围决定（开工前用户选定）**：① `tool_call` 行走 `pending → running → 终态`（每次调用 3 次库写），因为 `pending` 要留给 M7 的"等待人工放行"，而 `started_at` 由 `mark_running` 写——被拒/未执行的调用没有开始时间。② 取消新增 `cancelled` 终态（`0001_init.sql` 的 CHECK 就地加值 + 结构守卫），与 `failed` 分开：T13.7 的审计演练要能不解析文本就回答"哪一步被什么拦住"。③ `ToolOutcome` 带 `artifact_id`，由 loop 写进 `message_part.artifact_id`（那列本来就是 context.py 合成"输出已存 artifact"提示的依据，且是 FK）。④ M7/M12 留一个窄接缝 `ToolGate`，缺省无 gate。
  另有一处自主裁定：接缝类型 `ToolOutcome`/`ToolRunner` 从 `app/agent/loop.py` **移到 `app/tools/base.py`**（loop 再导出，既有 import 不破）——契约属于工具层，消费者不该是它的权威；`ToolRunner` 加 `@runtime_checkable`，装配期能断言"这个对象真的实现了接缝"。

- **实现口径**：
  - **调度**：`concurrency_safe` 是唯一输入。按模型顺序把连续 safe 调用切成段，段内 `gather`、段间按序等待 ⇒ 写不会与它前后的读重叠。`kind`/`destructive` 不参与调度（两个权威迟早对不上，而对不上的表现是撕裂的文件）。
  - **超时**用 `asyncio.timeout(...)` 而非 `wait_for`：外层被 cancel 时它抛 `CancelledError`，不会把取消误读成超时；且 handler 确实收到取消（用例断言这一点，否则沙箱里会留僵尸进程）。
  - **spill**：按字节切、`errors="ignore"` 解（不把 U+FFFD 塞进模型历史）；`omitted` 按**实际显示**字节数算，否则标记里的数字加起来不等于总数；整段落内容寻址 artifact（handler 已自己存过就复用，不重复存）；store 坏了**只降级**——调用照常成功，标记改说"没能存下"。
  - **gate**在 args 校验后、handler 前；gate 自己抛异常 ⇒ **fail closed** 并把行落 `failed`（既不静默放行，也不留下永远 pending 的悬空行）。无 gate 时 `permission_effect` 留 NULL：「没人检查过」与「检查过且放行」是两个事实，M7 上线的可审计性全靠这一列。
  - **异常边界**：普通 handler 异常 = 失败结果（模型读得懂就能改）；`ToolContractError` = 我们的 bug ⇒ 先落终态行再重抛（T4.4 口径）；`CancelledError` 永不转成结果（不变量#3），`gather(return_exceptions=True)` 会把子任务的取消**吸收**成返回值，所以收集后显式重抛。
  - **未知/被禁/未实现的名字不写行**：`namespace`/`kind` 是 NOT NULL CHECK 列，注册表对这些名字一无所知——编一个值就是把审计键写脏，而拒绝本身已经到达模型与事件流。

- **验证**：**43** 条 dispatcher 用例 + repo 生命周期 2 条 + DDL 守卫 2 条 + loop 透传 1 条 = 48 条新增，`app/tools/dispatcher.py` **100%** 覆盖（`base.py`/`registry.py` 仍 100%）。验收三条之外另钉：peak 计数与墙钟上界双断（只断墙钟会在慢机器上假绿）、段间屏障、spec ceiling 与 config 谁赢（两个方向各一条）、UTF-8 边界、artifact 复用（故意让 handler 存的字节与返回文本**不同**——内容寻址会让重复 spill 得到同一 id 从而看不出问题）、两步 CAS 幂等、`cancelled` 终态、被拒永不 `running`、gate 坏了 fail closed、跨批次重放 call id 只答一次、`tool_call.status` 值集 == DDL。**顺带查出并修掉两处既有缺陷**：`ToolCallRecord.started_at` 把 NULL 读成字符串 `"None"`（T2.4 遗留，正是 T6.2 让这列可为 NULL 才暴露）、`truncate_text` 的 omitted 少算了被解码丢掉的那半个字符。**23 条变异全被杀**（首轮 22 条里有 4 条存活：两条是变异目标写错、两条是真测得不够弱——补强后逐条重跑确认）。分层守卫改为**分文件**：`app.db` 只在 `base.py`/`registry.py` 里禁（它们的价值就是纯函数），dispatcher 按 T6.2 的任务文本必须写库；禁 `subprocess`/`socket`/`platform` 与回指运行时层这两条全包生效。全仓 `make test` **1515 passed**、`make lint` 全绿（config-check 0 error、`gen-ts-check` 无漂移——本片不动线格式模型）。

- **交下去的账**：T6.8 接线时把 `tool_call.args_json` 换成校验后的规范 dict（现在留 `{}`，模型原文在 assistant part 里已有）；M7 若要 `ask`，`GateDecision.effect` 加一值并把行停在 `pending`；M12 的 PreToolUse `modify` 需要 gate 之外另一个接缝（`updated_input`）。
