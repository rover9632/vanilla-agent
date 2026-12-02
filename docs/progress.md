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

- **当前状态（2026-12-02，M6 追加一片）**：**T6.9 ✅**（前端对话呈现收敛：新增 `web/src/lib/transcript.ts` 把"持久行 + 在飞 bubble → 卡片"做成纯函数——一次工具调用按 `tool_call.id` ↔ `tool_result.call_id` 合成一张卡（历史里独立的 `role='tool'` 行不再自成一行，角色词前置成 `tool: <name>  <state>`），一次用户输入按 `run_id` 合成一张卡（user 行强制断卡），卡内 `process` 折叠区按时间序放每轮思考 / 中间文本 / 工具行、主体只留最终回答，run 终局结论只在卡头出现一次且重取历史后不再丢失。纯展示层，service / SSE 契约 / codegen 零改动，见 §2 与 `plan.md` r3.51 行）。下一项仍是 **T7.1**。
- **当前状态（2026-12-02）**：**M6 收官**——**T6.8 ✅**（loop 接上 tools：`ToolOutcome.status`/`code` 失败分类 + `tool_call.*` 载荷类型化并进 codegen、`ToolRegistries`/`ToolDispatcher` 装配、`DockerSandbox` 生命周期与 `SANDBOX_MODE` 三档姿态、`/capabilities` 改由 spec 派生、前端工具卡片；顺带把 §13.2-Q11 的三副面孔定位并修掉，见 §2 与 `plan.md` r3.50 行）、**T6.7 ✅**（`tools/builtin/net.py`：host 侧 `http_fetch`——fail-closed 域名 allowlist（`*.` 含 apex 的匹配语义定稿）、逐跳重跑的 SSRF 地址闸（loopback/私有/link-local/metadata/multicast/reserved，allowlist 也救不了内网字面量）、手动重定向 + `max_redirects`、`max_response_bytes` 截断+标注、HTML 粗提取；不对称成文于 `docs/sandbox.md` §6 并由 docker e2e 执行成断言；httpx 升为 runtime 依赖，见 §2 与 `plan.md` r3.49 行）、**T6.6 ✅**（`tools/builtin/search.py` + `shell.py`：glob/grep 走容器内 fd/rg、bash 带 cwd 记账与双超时、网络失败按 `network_mode` 三档翻译，17 条 docker e2e，见 §2 与 `plan.md` r3.48 行）、**T6.5 ✅**（`tools/builtin/fs.py`：六个 host 侧 workspace 文件工具 + `WorkspacePaths` 的三种路径概念（target / entry / 原子写），见 §2 与 `plan.md` r3.47 行）、**T6.4 ✅**（`sandbox/docker.py`：label 对账的 ensure/exec/release + 三档网络 + 容量/LRU/reconcile + housekeeping + 启动探测；docker e2e 36 条含跨用户隔离三条硬断言，见 §2 与 `plan.md` r3.46 行）、**T6.3 ✅**（沙箱接缝 `app/sandbox/`（base+FakeSandbox+限额消费）+ 预烘焙镜像 `sandbox/image/Dockerfile` + `scripts/sandbox_build.py`/`make sandbox-build` + `docs/sandbox.md`，见 §2 与 `plan.md` r3.45 行）、**T6.2 ✅**（`tools/dispatcher.py`：段间有序的并发调度 + per-tool 超时 + 结果 spill + `tool_call` 行生命周期，见 §2 与 `plan.md` r3.44 行）、**T6.1 ✅**（工具声明面 `tools/base.py` + 由 snapshot 构建的 `tools/registry.py`，见 §2 与 `plan.md` r3.43 行）；此前 **M5 收官**——**T5.5 ✅**（thread 侧栏/切换/标题、markdown、capabilities 侧栏、注册页、错误/重连，见 r3.42 行）、**T5.4 ✅**（前端骨架 + 三条 lib + 登录页 + 流式面板 + 浏览器实跑，见 r3.41 行）、**T5.3 ✅**（线格式模型 → 一个生成的 TS 文件 + 漂移即失败 + 用真响应校验归一化，见 r3.40 行）、**T5.2 ✅ 收官**（入口切片 + a 装配层 + b REST 面 + c SSE 路由 + 评审轮）、**T5.1 ✅**（SSE 流门面，见 r3.34 行）。下一项 **T7.1**（M7 权限引擎：pattern grammar + deny > ask > allow）；`plan.md` §13.2 的 Q11 已随 T6.8 关闭，开放项剩 Q8（计费表）、Q9、Q10（公网注册门禁）等。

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

### M6 T6.3：沙箱接缝 + FakeSandbox + 预烘焙镜像与构建入口

- **任务要求**：`sandbox/base.py` + `FakeSandbox` + `settings.sandbox` 限额消费 + `sandbox/image/Dockerfile` + `make sandbox-build`；默认 `network_mode: none` ⇒ 镜像自带内置工具要用的全部工具链。验收：FakeSandbox 单测；`@pytest.mark.docker` build+exec 回显；坏 mirror 构建报错指名失败的源；`none` 档下工具链全跑通（任何步骤依赖运行期联网都算缺陷）。

- **范围决定（开工前用户选定）**：① 预烘焙 Python 包只收 `requests`/`httpx`（精确钉版），pandas/科学栈按 §1.2 宁缺勿滥不装；② 本切片**不含** `LocalSandbox`——§4 sketch 列了三个实现，但 T6.3 任务文本只点名 FakeSandbox，Local 的消费者是 dev 装配，随 T6.4/T6.8 落地；③ docker 用例默认排除（`make test` 只跑 `-m 'not live and not docker'`），`make test-docker` 显式跑——hermetic 纪律沿用 `live` 的先例，无 daemon 的机器必须能绿。

- **实现口径**：
  - `base.py` 只有接缝与消费，**没有任何 docker 代码**：`Sandbox`（runtime_checkable Protocol，ensure/exec/release）、`ExecResult`（stdout/stderr 是**全量**捕获，截断属工具层的 `max_result_bytes`+spill——只有工具知道哪一半对模型有价值）、`SandboxInfo.created`（建/复用是 T6.4 重启对账的可观测面）、`SandboxLimits.from_config`（memory→bytes 与 image 解析的唯一落点，§8.10b 的 sizing 规则、config-check、容器 flags 从此读同一份数）。超时约定钉成常量 `TIMEOUT_EXIT_CODE=124`（GNU timeout 同值，T6.6 翻译时 shell 层与接缝层同一个含义）。`sandbox_limits(snapshot)` 结构化读 snapshot，不给 `app.sandbox -> app.config.snapshot` 造边。
  - image 真相顺序：`settings.sandbox.image_tag` > env `SANDBOX_IMAGE` > `DEFAULT_SANDBOX_IMAGE`，`image_source` 随带审计。构建与运行共用 `resolve_sandbox_image`，`make sandbox-build` 产出的 tag 和容器要起的 tag **不可能分叉**。
  - `FakeSandbox` 按"接缝合同的参考实现"写而不是 dict mock：内置 `echo/true/false`、显式 `stub`（静态结果或 async callable）、**未 stub 的 argv 响亮地 127**（测试意外走到没准备的命令时绝不静默成功）；超时路径用真 `asyncio.timeout` 且用例断言 stub 确实收到 `CancelledError`——这就是 T6.4 必须以"杀进程组后回报 `timed_out`"兑现的同一合同；容量闸按 §8.10b 形状先行（拒绝**增长**、放行复用），T6.4 换成 `SandboxCapacityError` 子类即可；`exec` 拒绝在 `ensure` 之前发生（exec 不是懒 ensure——调用方必须显式过容量闸）。
  - `build.py` 是纯函数（模块内守卫断言不含 `subprocess`/`asyncio`）：`compose_build_plan`（优先级 CLI 覆盖 > settings.sandbox > Dockerfile 默认；空串覆盖=显式要求上游默认，区别于"没传"）与 `describe_build_failure`（apt / pip / registry 三类指纹）。失败模式的正则**刻意不做行首锚定**——buildkit 每行都带 `#5 1.234 ` 前缀，锚定行首的写法只对粘贴版日志成立，对捕获输出必然落进兜底文案；docker 套件用真实输出钉这条。
  - `scripts/sandbox_build.py` 走与 `config dump` 同一装配路径（缺 OPENAI_API_KEY 的机器上构建会被装配拒绝——镜像是评审过的部署产物，与配置同一条 fail-fast 线，脚本不为构建开第二套配置读取）；`sandbox/image/Dockerfile` 的 ARG 名与 settings 字段一一对应。
  - Dockerfile 细节：apt 源替换先 `-security`/`-backports` 后主档（顺序即正确性），mirror 根用 sed 前先转义 `&`/`\`；基础镜像默认 `python:3.13-slim`；非 root `agent`(uid 10001) + `/work`；system 级 `git safe.directory='*'`（bind mount 属主 ≠ 容器 uid，信任边界是沙箱本身）；pip 精确钉版。
  - `ToolContext.sandbox` 维持 `object` 注解：协议已存在，但 tools 层守卫禁止 `app.tools -> app.sandbox`，接缝保持结构化，docstring 改为指路 `app/sandbox/base.py`。

- **验证**：单测 61 条（base 29 + fake 19 + build 13），`app/sandbox/**` 四文件 **100%** 覆盖。docker 套件 17 条（`make test-docker` 全绿）：镜像构建 + `echo` 回显、非 root uid、`/work` 可写、`--network none` 下第 2 节工具链 10 项逐个通过、出网与 DNS 确实快速失败（不是挂起）、**真实坏 mirror**（`.invalid`）构建失败且诊断指名 `settings.sandbox.apt_mirror` 与主机名。Dockerfile 的两条易错口径都有注释锚点（apt 替换的 sed 定界符与替换串转义；Debian `fd-find` 二进制名为 `fdfind`，镜像补 `fd` 软链），docker 套件逐条对着真实构建验证。`make sandbox-build` 真跑通并重建 `vanilla-agent/sandbox:latest`。全仓 `make test` **1576 passed**、`make lint` 全绿（config-check 0 error、gen-ts 无漂移——本片不动线格式模型）。

- **交下去的账**：T6.4 `DockerSandbox` 必须兑现 FakeSandbox 钉住的观察面（超时=杀进程组后 `timed_out`+124、ensure 幂等/`created`、容量 `SandboxCapacityError`、exec-before-ensure 拒绝），并落地 env allowlist 基线与 label 对账；`docs/sandbox.md` 第 2 节的清单是长期合同——T6.5–T6.7 每落一个内置工具，若它需要新组件就走文档第 6 节的五步动作；docker 套件要不要进 CI 属 M13 部署门槛决定。

### M6 T6.4：DockerSandbox —— label 对账、三档网络、容量/LRU、启动探测

- **任务要求**：`sandbox/docker.py`：ensure（复用/创建：label、cap-drop、no-new-privileges、限额、tmpfs、非 root user、`--network` 按 `network_mode` 三档）、exec（argv 直传、env 净化、超时 kill）、release、lifespan reconcile（孤儿容器+孤儿网络清理 + idle TTL + `max_live_containers` 计数与 LRU）。验收：复用命中、超时 kill、跨用户文件不可见、重启对账同容器；网络三条硬断言（B 够不到 A 的容器 IP；internal 出网失败；none 连网关都连不到）。

- **范围决定（开工前用户选定）**：① **本切片不接 main.py**——探测/装配/housekeeping 挂进 lifespan 属 T6.8（今天没有工具消费者，接了会让无 docker 的开发机与全套 HTTP 测试起不来，且降级开关与 ADR-005 的 fail-fast 冲突）；② **容量语义**：ensure 满员只拒绝增长（`SandboxCapacityError`→将来的 429），LRU 只在 reconcile（idle 回收 + cap 调小后的收敛），不抢占他人活容器；③ **reconcile 驱动**：启动对账 + 后台周期任务（start/stop 成对，形状同 SighupReloader；周期 clamp(idle_ttl/2, 15..300)s），纯按需会在低流量部署让超期容器永存。

- **实现口径**：
  - **argv 组装全是纯函数**（`compose_run_argv`/`compose_exec_argv`/`resolve_container_cwd`/`user_network_name`/`container_user`），单测逐 flag 钉死安全面（`--cap-drop ALL`、`no-new-privileges`、`--memory` 字节值、`--pids-limit`、`--tmpfs /tmp:size=512m`、`--pull never`、label 双键、bind mount 只挂本用户目录且 CSV 守卫拒绝含逗号路径）；类只执行与记账。`--` 在 GNU timeout 里必须放 DURATION **之前**——放后面会把 `--` 当命令执行（真实构建里被 docker 用例抓到）。
  - **`--user` 映射 workspace 属主 uid**（root-owned 目录才退回镜像 10001）：ADR-006"同一份字节"要求容器写的文件宿主 fs 工具直接可读写，钉在跨用户文件用例的 `st_uid == os.getuid()` 断言上；跨用户隔离靠**只挂本目录**，不靠 uid。
  - **超时是双保险**：容器内 `timeout(1)`（TERM→2s→KILL）为主——杀客户端不杀容器内进程，泄漏会攒到 `--pids-limit` 毒死后续 exec；外层 watchdog（timeout+10s）只治卡死的传输。观察面与 FakeSandbox 合同一致：`timed_out`+124。124 的歧义（命令自返 124）写进 docs/sandbox.md 第 5 节。
  - **docker 传输失败的判别**：daemon 错误按版本不同落在 rc 1 或 125，所以按 **stderr 首行**匹配 daemon 短语（后续行里的同文本不算——命令自己的输出共享这条管道，不能伪装成接缝失败）；`rc==125` 兜底。
  - **label 而非名字**：复用/重启对账/housekeeping 只认 `agent.vanilla.sandbox=1` + `agent.vanilla.user=<id>`，测试 teardown 也按 label 清场（泄漏的容器会毒死下一条用例的容量计数，所以是正确性的一部分）。网络名 `va-net-<sha256[:12]>`：跨进程确定、不泄原 id、charset 安全。
  - **reconcile**：boot 用 label 收养（adopted 报告带 user，"重启对账同容器"= adopt 后 ensure created=False 且 ref 相同）；每轮 idle TTL 扫（**只扫非 live**——session 持有的容器不能被 TTL 剪，否则违背长生命周期承诺）、cap 超限按 (live 后置, last_use 升序) 收敛；孤儿网络用"容器 label 反推所需网络名"的纯函数关系判定，不解析 docker 的网络列形状。housekeeping 的 daemon 抖动只 warn 不杀循环。
  - **探测的有意偏离**：`none` 档不探测 bridge/`--internal` 能力（不为永不使用的能力拒启动，硬化的 daemon 可能本就禁 network create），其余照 ADR-005 fail fast；镜像缺失指名 `make sandbox-build`。FakeClock 下 housekeeping 会烧虚拟时间，所以周期任务只做 start/stop 幂等断言，回收语义全部走直接调 reconcile 的用例。

- **验证**：单测 34 条（argv/守卫/JSON 双形状/label 解析/redact/transport 判别/协议 conform），docker e2e 19 条 + T6.3 的 17 条 = 全套 36 条全绿（`make test-docker`）：复用命中、release 后 exec 拒、**新对象 reconcile(boot) 收养同一容器**、容器被外部 `rm -f` 后 exec 抛 daemon error、超时 8s 内返回且容器内进程表干净、跨用户文件互不可见+宿主属主=服务 uid、`none` 无网络对象且出网/DNS 快速失败、internal 档 `Internal=true`+跨用户容器 IP 不可达+出网死、per_user_bridge 每用户独立网且永不 `bridge`、容量拒绝增长（复用不拒）、cap 调小后 LRU 收敛只剪最闲的 idle 者、idle TTL 收养与回收（FakeClock）、boot 清孤儿网络、probe 三态。`app/sandbox/docker.py` 91% / 包合计 95% 覆盖（未触达行：watchdog 兜底与 housekeeping 循环体，需杀 daemon/杀时钟才能进）。全仓 `make test`/`make lint` 见下条 flake 说明。

- **发现并登记的既有 flake（非本片引入）**：`test_api_stream.py` 在全套件顺序跑时偶发挂死（单进程 ~100% CPU、SIGINT 不可打断）或 cancel 终态竞态；**单文件重跑也会偶发挂死**（并非套件顺序特异），且在 T6.4 前后两个提交树各复现（前树全量 3 连跑第 3 次挂；本树全量 6 跑 3 挂 1 竞态 2 绿 + 单文件 7 跑 1 挂；其中一次全量挂死与上一会话遗留的孤儿进程并存）。已登记 `plan.md` §13.2-Q11，定位与护栏归 T6.8（它要动同一条 recorder/hub 唤醒路径）。本片验证因此以"多轮全绿 + flake 归因到既有文件"收口，不掩盖。

- **交下去的账**：T6.8 = boot probe + Runtime.sandbox + housekeeping start/stop 接 lifespan + 429 映射（`SandboxCapacityError` 文案已按可展示写）；T6.6 的 bash 工具消费 `exec` 的 cwd/env/超时观察面（124 翻译在 T6.6）；`container_ref` 目前取短 id——若 M13 加审计视图要全 id，接缝类型加字段而不是改语义。

### M6 T6.5：workspace 文件工具（`tools/builtin/fs.py`）

- **任务要求**：`builtin/fs.py`——read_file(offset/limit/行号)、write_file、edit_file(str_replace 精确 + 唯一性)、delete/move（仅 workspace 内 + 默认 ask），host 侧 realpath。验收：diff 正确、str_replace 不唯一拒绝、越界拒绝、二进制/编码检测。

- **范围决定（开工前用户选定）**：① **连 `list_dir` 一起做（六个工具而非任务文本里的五个）**——同为 host 侧 workspace 读、与其余工具共用同一套 realpath 接缝，不做的代价是 T6.6 落地前模型无法列目录；glob/grep 仍归 T6.6。② **写盘用原子替换**（目标同目录建 `O_CREAT|O_EXCL` 临时文件 → `os.replace`），并先 lstat 拒链接：崩溃/取消不会留下半截文件，而 rename 本来就不穿过符号链接——比"就地截断写 + O_NOFOLLOW"更强，代价是"目标本身是链接"从"顺着写"变成**明确拒绝**（与 T3.5 的策略一致）。③ **四个写工具实现落地，但 `config/tools.yaml` 缺省仍 `enabled: false`**（T1.5 决策不变）：M7 之前没有 ask 通道，开放注册语境下"能不能改 workspace"必须是运维逐工具的显式动作。
  另有一处自主裁定：`truncate_text` 从 `tools/dispatcher.py` **移到 `tools/base.py`**（dispatcher 再导出，既有 import 不破）——文件工具自己按行收预算时需要同一条字节算术，两处真相的坏味道是"截断标记里的数字加起来不等于总数"。

- **实现口径**：
  - **路径有第三种概念，不是一种**：读走 target containment（realpath 必须在根内）；写走 target containment + 链接拒绝 + tmp/rename；rename/remove 走 **entry containment**（只证父目录在根内，末段绝不 follow）。第三种是 T3.5 少掉的那半：`delete_file` 遇到指向 `/etc` 的链接必须能删掉**链接本身**（它不碰根外字节），沿用 target 检查就会把 agent 卡死在自己刚造出来的坏链接上。`WorkspacePaths.lexical()` 是入口，用例两侧都钉：逃逸链接的 delete/move 允许且宿主文件完好；链接当目录用（`out/a.txt`，`out` → 根外目录）被拒。
  - **host 侧 = ADR-006**：工具与容器 `/work` 是同一份字节，所以本片一行沙箱代码都不碰（`app.tools -> app.sandbox` 是守卫禁边），没有容器的开发机照样跑通六个工具。
  - **文本策略写死并说明**：只认 UTF-8；前 8 KiB 出现 NUL ⇒ 拒（指向 bash 的 file/od）；解码失败给出**字节偏移**（`iconv` 要的就是它）；扫描/载入上限是具名常量 4 MiB——超限时 read 说"文件更大、用 offset 续读"，edit **拒改**而不是改一半。BOM 与 CRLF **原样保留**（匹配时忽略 BOM、写回时补回去），否则一次"没改任何东西的 edit"会悄悄改掉用户没提到的字节；被扫描边界切断的半个多字节字符容忍（那是我们的读边界不是文件的错），真正的坏字节照报。非规则文件（fifo/device）先 `S_ISREG` 再 open——容器也会写的 workspace 里一个 fifo 能把这次调用挂到工具超时。
  - **read_file 的预算与续读是个合同**：行号绝对 1-based，`offset` = "跳过几行"；输出预算取本调用的 `max_result_bytes`（留 256 B 给解释性 note；预算不足四个 reserve 时就不留，让 dispatcher 的 spill 说话）。被字节预算截断的那一行，给的 offset **跨过它**——一行不能内部分页，说"回同一个 offset"等于给模型一个永远返回同样前缀的死循环。
  - **edit_file 的唯一性按 `str.replace` 的语义计数**（左起非重叠），于是"计数 / 列出的行号 / diff 里真的改了几处"三者不可能互相打脸；0 命中附带 CRLF 或空文件提示（最常见真因）；不唯一列前 8 个行号；`old_string == new_string` 直接拒（不然白付一次写 + 一次 diff）。diff 是 `difflib.unified_diff` + 自算 `+N −M`，并在本片内收进结果预算：diff 是模型自证改对的证据，被 dispatcher spill 成 marker 就没意义了。已知形状差异成文（difflib 不发 git 的 `\ No newline at end of file`）。
  - **拒绝文案是产品面**：每条都说"下一步用哪个工具"（越界 ⇒ 相对路径写法 + `/work` 只是容器的拼法；是链接 ⇒ delete_file；是目录 ⇒ list_dir）。内核错误只取 `strerror` 加一张具名 errno 建议表，**绝不 `str(exc)`**——那会把宿主绝对路径写进 transcript 并此后进每一次重放（§8.6）；有一组用例把"任何回答不含 host 路径 / `workspaces/` 字样"钉成六工具 × 多输入矩阵。
  - **spec 层零特权**：fs specs 不声明 timeout/result 上限（声明低于 `tools.yaml` defaults 的值会让每次启动刷钳制 warning）；`concurrency_safe` 只给两个读工具，四个写工具 `destructive=True` ⇒ M7 落地后"默认 ask"就是 §5 写好的姿态而无需再改代码；`BUILTIN_TOOL_SPECS` 是 T6.8 装配的唯一入口。
  - **每个操作在 `asyncio.to_thread` 里跑**（与 `db/artifacts` 同一做法）：都是小阻塞 syscall，不该占着事件循环；`_answer` 是三族异常的单一翻译点（`_Fault` 已是文案、`WorkspacePathError` 补回相对写法、`OSError` 走 errno 表），其他异常照旧上抛——bug 不许伪装成工具结果（T4.4 口径）。

- **验证**：`tests/unit/test_tools_fs.py` **147 passed**，`app/tools/builtin/fs.py` **100%** 覆盖；`test_workspace_paths.py` 新增 19 条（现 54，`paths.py` **100%**）；`test_tools_base.py` +1（re-export 同一性）。计划四条验收各有专组：diff 逐字节断言（含 `@@` 头与 `+N −M`）、str_replace 不唯一（计数 + 行号 + 断言文件字节未变 + 提示 replace_all）、越界（六工具 × `..`/绝对/`/work/`/空串/链接逃逸矩阵，并断言宿主文件与另一用户目录都不可达）、二进制与编码（NUL、非 UTF-8 偏移、BOM、CRLF、fifo、扫描截尾）。接缝侧另有：经真 `ToolDispatcher` 跑 read/edit 落 `tool_call` 行（`kind`/`namespace` 断言）、deny gate 下写工具一个字都不改且 `started_at` 为 NULL、两个 read 同批真的重叠（证明 specs 的并发位与 dispatcher 的段语义接得上）、4 MiB 长文件走 read 时不产生 artifact（自预算优先于 spill）。守卫：T6.1 的分层守卫改为**递归遍历 `app/tools/**`**（子包由本片开出），另加 AST 守卫钉"模型给的字符串永不直接进内核、本模块不 join 路径、不碰 shutil/subprocess"。**变异自证 20 条全被杀**（首轮两条存活：一条是变异锚点写错没真的改动语义，一条是真测得弱——EISDIR 的内核文案也会让"是目录"断言通过，于是改成断言工具自己的句子并重跑确认）。全仓 `make test` **1779 passed**（37 条 docker/live deselected）、`make lint` 全绿（config-check 0 error、gen-ts 无漂移——本片不动线格式模型）。注意 `test_api_stream.py` 的既有 flake（§13.2-Q11）本轮仍偶发命中（挂死时单进程 98% CPU 空转），归 T6.8 定位，不掩盖也不记在本片账上。

- **顺带更正的文档事实**：`config/tools.yaml` 与 `app/api/capabilities.py` 原先写"内置工具还没有任何实现"——现在六个有了实现，两处改为说明"文件工具已实现、其余待 T6.6–T6.7/M8–M10"，并把 `capabilities` 的 `requires_approval` 与 spec 的 `read_only` 加了一条一致性用例（表要等 T6.8 才删，中间这段时间两处不能各说一套）。

- **交下去的账**：T6.6 的 bash/search 与本片共用同一份 workspace 字节——并发正确性由 dispatcher 的段保证（fs 写与 bash 都是 `concurrency_safe=False`），别让"沙箱内改了文件"与"host 侧正在原子替换"重叠；T6.8 把 `BUILTIN_TOOL_SPECS` 接进 `ContextBuilder(tools=…)` 并删掉 `TOOL_METADATA`；M7 要决定 `move_file` 的 `"src -> dst"` 在 pattern 语法里怎么匹配（两侧都保留就是为它留的）；开放写工具是 `tools.yaml` + `permissions.yaml` 的一对改动，单独改一边只会得到"catalog 里没有"或"每次 ask"。

### M6 T6.6：容器内工具 —— glob/grep/bash（`builtin/search.py`、`builtin/shell.py`）

- **任务要求**：`builtin/search.py`（glob/grep 沙箱内 fd/rg，输出限量）+ `builtin/shell.py`（bash：默认 ask、cwd 持久、env 净化、硬超时）；默认 `none` 档必须把网络类失败翻译成人话（`ENETUNREACH`/`EHOSTUNREACH`/`EAI_AGAIN`/DNS），tool result 里给"沙箱无网络 + 怎么开"而不是裸 traceback。验收：FakeSandbox argv 断言 + docker e2e（`git status` 类命令）+ 网络失败翻译用例。

- **范围决定（开工前用户选定）**：① **`config/tools.yaml` 不动**——bash/glob/grep 保持 `enabled: true`（现状），意味着 T6.8 接线当天 bash 对所有注册用户可用（M7 之前没有 gate），唯一的收紧手段是显式改 `enabled: false`；本片的 specs 用 `destructive=True` 声明默认 ask 姿态，等引擎落地即生效。② **`ctx.sandbox is None` 时响亮拒绝，不降级**：不做"退回 host 侧纯 Python glob/grep"，因为一个结果集会随运行位置变化的搜索，事后无法回答"为什么没搜到"。③ **cwd 按 thread 记账 + `EXIT` trap 尾巴探测**（不是 per-run，也不是每次显式传 cwd）：`exec` 每次都起新进程，容器记不住 `cd`。④ **网络翻译三档都做，文案按档分**：`none` = 预期行为、`internal` = 刻意无出口、`per_user_bridge` = 真故障；同一句"没网"在三种配置下是三个不同的诊断。
  另有一处自主裁定：共享面抽成 `builtin/_exec.py`（拿沙箱、路径容器性、seam 拒绝翻译、网络分类、输出限界、超时预算），三个工具共用一份判断，而不是三份各写一遍再慢慢分叉。

- **实现口径**：
  - **seam 是结构化的**：`app.tools -> app.sandbox` 是守卫禁边，所以 `_exec` 用 Protocol 读接缝、并用**异常类名**识别 `SandboxCapacityError`/`SandboxDaemonError`/`SandboxError`。这是分层规则的代价，付在一处而不是三处；`ToolContext.sandbox` 保持 `object` 注解。非沙箱形状的对象抛 `ToolContractError`（装配 bug 不许伪装成工具结果），`None` 才是可读拒绝。
  - **`ensure` 每次调用都做**：命中是内存表查（docs/sandbox.md §5），而容量闸就在 `ensure` 里——跳过它等于绕过 §8.10b 那道门。
  - **argv 直传 + `--`**：pattern/文件名永远是参数而不是选项（容器侧 `exec` 不经 shell，T6.4）；搜索二进制 `fd`/`rg` 是镜像预烘焙的，`app.tools` 自身禁止 `subprocess`——**Agent 能执行的代码只在容器里**这条，靠这两个约束同时成立。
  - **确定性**：`rg --sort path`（默认并行遍历会换顺序）、`fd` 结果在本层排序、输出路径去掉 `./` 前缀。glob 的 `--max-results` 要的是请求量的五倍（下限 1000、上限 20000），因为 `fd` 从并行遍历里挑 N 个是无序的——先要够、再排序、再截断，并诚实说明"停在 1000 个文件"。
  - **rg 行的三种形状分开解析**：`path:line:text` / `path-line-text`(context) / `path:count`，用两个锚定正则而不是"看有没有冒号"——匹配文本里带冒号是常态（`x: dict`），按冒号猜会让 context 行冒充文件、让 `files` 计数虚高。
  - **bash 的两道超时是嵌套的**：内层容器 `timeout(1)` = `min(limits.timeout_s, bash.hard_timeout_s, 模型请求) - 1s`，外层 dispatcher 预算兜底。内层必须赢：杀 docker 客户端不杀容器内进程，泄漏会堆到 `--pids-limit` 把后续 exec 全毒死（docs/sandbox.md §5）。模型的 `timeout` 只能缩短不能突破。
  - **env 净化在两层**：工具只给 `TERM=dumb`，`DockerSandbox` 另有自己的白名单（`LANG/LC_ALL/TZ/TERM`），其余丢弃——provider key 走的是 snapshot，永远不在这条路径上。
  - **cwd 记账**：`trap 'printf "\n<marker>%s\n" "$(pwd -P)"' EXIT` + 按 `(user, thread)` 存进程内；marker 由 `run_id:call_id` 派生（既不可被命令伪造，又能让单测精确复现 argv）。无尾巴＝解析失败＝什么都没跑，旧值继续有效；目录落到 `/work` 之外则重置（文件工具看不见那些路径）。表有 LRU 上限——开放注册下一个无界的 `(user, thread)` 字典就是接了登录入口的内存泄漏。
  - **拒绝文案分三类**（`SandboxFault` / `WorkspacePathError` / `OSError`）且都不带宿主绝对路径（§8.6）；127 特别指向镜像清单（"装不了包"是 `none` 档最常见的误解），信号死亡翻译成 `killed by signal N`。
  - **网络翻译只在识别到网络形状时折叠 traceback**：非网络失败（agent 自己脚本的 bug）保留原始 traceback——静默改写命令输出比多留几帧更糟。

- **验证**：单测 `test_tools_exec.py` **55**、`test_tools_search.py` **44**、`test_tools_shell.py` **33**，三个新模块 **100%** 语句覆盖；docker 套件新增 `tests/docker/test_tools_sandbox_e2e.py` **17 条**（`make test-docker` 全绿）：真实 `git init/add/status`、cwd 跨两次调用持久、`cd /tmp` 被带回 `/work`、缺失命令指向清单、`sleep 60` 在 3s 预算内被杀且 `/proc` 里无残留、退出码与 stderr 分段、输出限界、`fd`/`rg` 对宿主写入字节的真实结果（含跨目录、`glob` 过滤、`fixed_strings`、无命中＝答案而非失败、指向他人目录被拒）、ADR-006 同一文件三种视图一致（glob→read_file→cat）、`none`/`internal` 两档的网络翻译（断言含指引且**不含** `Traceback (most recent call last)`）、非网络失败保留 traceback。**变异自证 22 条全被杀**（首轮一条存活：`_head_of` 的 `startswith("-")` 守卫其实是冗余逻辑——`--` 本来就没有冒号；顺手把它换成正则形状判定，顺带修掉"文件名以 `-` 开头就被当 context"的真缺陷，再补形状用例）。全仓 unit **1914 passed**、docker 套件 **53 passed**（`make test-docker`：T6.3 17 + T6.4 19 + 本片 17），`make lint` 全绿。`make test` 的单次全量跑仍会撞上既有 flake（§13.2-Q11 的 `test_api_stream.py` 挂死，两次分别卡在 240s/700s 被杀），因此本片的全绿是在两段跑里确认的：排除该文件 **1898 passed**，单跑该文件 **16 passed**——归因与护栏仍属 T6.8，不记在本片账上。

- **顺带修掉的两处**：`bash` 传 `cwd="."` 被误判为"目录不存在"（`inside_path` 把根归一成 `""` 后又被二次 resolve 拒掉）——`_dir_exists` 改为只认已经证明过容器性的相对路径；`fold_traceback` 原来只折叠**最后**一段 traceback，而 urllib 的 `URLError` 是从 `gaierror` 链出来的两段结构，docker 用例直接把它抓了出来，现改为逐块折叠。

- **交下去的账**：T6.7 的 `http_fetch` 是 host 侧工具，别顺手复用 `_exec`（那条路必须经过容器边界之外，allowlist/SSRF 是它自己的接缝）；T6.8 接 `BUILTIN_TOOL_SPECS` 时要把 `DockerSandbox` 注入 `ctx.sandbox`，否则三个工具一律回"没有沙箱"（这是有意的 fail-closed，但装配漏了就会表现为"工具坏了"）；M7 需要 `bash` 的 `ask` 语义时，接缝是 `GateDecision.effect` 加一值 + 行停在 `pending`（T6.2 已留），而 `permission_target` 已经把命令原文交出去了（`bash(git *)` 这类规则可直接匹配）；bash 会话表的清理钩子留给 thread 删除（`ShellSessions.forget`）与 T13.x 的运维视图。

### M6 T6.7：host 侧网络工具 —— `builtin/net.py` 的 http_fetch

- **任务要求**：`http_fetch`（host 侧、SSRF 校验、**域名 allowlist 来自 `tools.yaml`**、大小/重定向/超时、HTML→文本粗提取）。allowlist 是沙箱网络放宽后仅剩的应用层控制点，但它管不到容器内的 `curl`——这个不对称必须写进 `docs/`，不能让文档暗示"http_fetch 有 allowlist ⇒ 出网受控"。验收：单测钉住 私有地址/元数据 IP/非 http scheme/allowlist 外域名被拒 + 本地 fixture 正常抓取；docker e2e 把"容器内可直连白名单外主机"记录为**已知不对称**（非缺陷）。

- **范围决定（开工前用户选定）**：① **两段校验、不钉 IP**——先解析并校验全部地址、再按原域名发请求（httpx 会二次解析）；权衡后不在本片做"把连接钉到已验证 IP"（Host 头 + `sni_hostname` 重写法），残留的 rebinding TOCTOU 窗口写成合同条款（docs/sandbox.md §6"已知残余"）：可参与竞态的只有运维已放行域名的 DNS，攻击面被 allowlist 本身界住。② **`*.example.com` 覆盖 apex 及全部子域**，裸条目只匹配该主机——运维对"这条线以下放行"的直觉优先于 DNS 通配的"不含 apex"语义；比较用小写/去尾点/IDNA 归一化的主机名。③ **超限截断返回 + 标记**（流式读到 `max_response_bytes` 即断），与 dispatcher 的 spill/truncate 姿态一致，模型至少拿到开头。④ **不对称取证走 `internal` 档 + 宿主网关**：宿主测试进程起 HTTP server 绑 `0.0.0.0`，容器（无出口）经该 per-user 网络的网关 IP 直连成功——不依赖真外网，且"同网段可达"恰好就是 §12 说的内网 pivot 形状；同一地址 `http_fetch` 在 host 侧必须拒绝。

- **实现口径**：
  - **不复用 `_exec`**（那是容器接缝，allowlist/SSRF 是 host 侧自己的规则，progress r3.48 已预告）。五道闸按序全部**在发出请求之前**：空 allowlist 全拒（fail closed，T1.5 缺省）→ 仅 http(s) 且 URL 内嵌凭据直接拒（不剥离不转发）→ 归一化主机名过 allowlist → 地址闸 → 重定向逐跳重跑前四道。IP 字面量不走 DNS，但同样过地址闸——**`127.0.0.1` 被显式写进 allowlist 也照样拒**：条目命名"站点"，不是探测内网的许可（这条有单测和 docker 用例各钉一遍）。
  - **地址闸的两个真坑（本机解释器实测钉住）**：CPython 3.12 把 `224.0.0.0/24` 判成 `is_global=True`——所以"非 multicast 且 is_global"才是放行式；`::ffff:127.0.0.1` 必须先解 `ipv4_mapped` 再看类别，否则 AAAA 形状的环回从"看起来全球可路由"里漏过去。标签顺序也有讲究：loopback→multicast→unspecified→link-local（点名 169.254.169.254 元数据）→reserved→private，重叠区间取更准的名字。
  - **解析走 `loop.getaddrinfo` 而非 `socket`**：`app/tools/**` 全局禁 `socket`/`subprocess`（分层守卫），事件循环的解析器是同一个调用不带禁令 import，还天然落在线程池上（不变量#3）。DNS 失败的翻译放在 `_authorize` 而不是 `_resolve` 里——seam 替换 `_resolve` 时翻译仍然生效，测试与生产走的是同一条拒绝文案。
  - **归一化后的主机名写回出站 URL**（`copy_with(host=…)`，v6 补方括号）：httpx 会原样保留 FQDN 尾点，"校验的名字"和"连接的名字"必须是同一个 X。
  - **响应侧**：非 2xx 带状态码拒绝且不取正文；未声明/`text/*`/JSON 族/`+json|+xml` 后缀按文本，其余点名 content-type 拒绝（先拒后读，50 MB 的 PNG 一个字节都不过线）；声明字符集优先、未知字符集回退 UTF-8、`errors="replace"`（对 fetch 合法——它写不回任何文件，区别于 fs 的拒绝姿态）；HTML 用 stdlib `html.parser` 粗提取（script/style/head/svg 整段跳过、块边界→换行、连续空白归一、**产物无空行**——`</p><p>` 出两个标记但模型读段落不需要空行，也不该为标记噪声付 token）。
  - **结果形状**：头部行 `[状态 媒体类型 · 主机 · N 字节]`（重定向计数并进头部）+ 正文 + `…[注记]`；预算 = `limits.max_result_bytes - NOTE_RESERVE`，头部先占位，正文吃剩下的——被裁掉的不该是"我抓了什么"。untrusted 包裹归 loop（T6.8 的 `wrap_untrusted`），本层不重复声明。
  - **spec 姿态**：`ToolKind.NETWORK`、`read_only=False`（ADR-009：出网默认 ask，capabilities 表的 `requires_approval` 一致性用例钉住）、`concurrency_safe=True`、`permission_target = 归一化主机名`（与 allowlist 比较同一函数 `_normalize_host`——两处对"哪个主机"若各算各的，M7 会出现规则批了一个名、守卫查了另一个名）。
  - **依赖面变化**：`httpx` 从 dev 组升为直接 runtime 依赖（`mcp` 本来就传递引入它；app 代码从"不 import 任何一个 HTTP 客户端"变为"import httpx"，openai 的 `httpx2` fork 仍是测试专用——pyproject 注释同步）。`httpx.InvalidURL` **不是** `ValueError` 子类（本机实测），解析守卫不能只捕 `ValueError`——这条在 `_parse` 与 `permission_target` 两处都付了学费。

- **验证**：`tests/unit/test_tools_net.py` **74 条**、`app/tools/builtin/net.py` **100% 语句覆盖**。计划验收逐条：私有/环回/link-local/multicast/reserved/unspecified/v6-ULA/映射环回全表驱动拒绝 ✓（含"解析出的任一地址非公网即整条拒绝"）；元数据 `169.254.169.254` 指名句 ✓；非 http scheme 六例（含无 scheme、`data:`）✓；allowlist 矩阵（空表全拒、精确不点子域、通配含 apex、lookalike 后缀、大小写/尾点/端口、IDNA）✓；本地 fixture 正常抓取（MockTransport + 假 resolver 两个缝，全 handler 路径）✓；重定向逐跳重验（换域被拒且**第一跳之后无连接**、指向内网被拒、`max_redirects` 截链、302 无 Location、相对 Location、scheme 变更）✓；截断+标注、结果预算保头部、404/500 不带页面、空 body、字符集三态、传输错误三形（timeout/connect/其他）均为人话且不含 `Traceback` ✓。docker 侧新增 `tests/docker/test_tools_net_e2e.py` **2 条**（全套 docker **55 passed**）：`internal` 容器经网关直连宿主测试站点成功（hits 计数>0）＝不对称成立；同一私有地址 `http_fetch` 即使 allowlist 放行也拒绝且 hits **不动**＝两道闸各管各的。既有断言同步：`test_tools_exec.py` 的"九工具已实现"改十、unimplemented 聚合 warning 不再含 http_fetch、registry 目录含 http_fetch。全仓 unit **1989 passed**（本轮未撞 Q11 挂死，问题未定位故仍开放）；`make lint`（ruff/pyright/config-check 0 error/gen-ts 无漂移）全绿。

- **顺带更正的文档事实**：`docs/sandbox.md` 新增 §6（不对称的合同：五道闸、通配语义、rebinding 残余、"收紧任何一侧不影响另一侧"）,"加依赖"顺延 §7 并修内部引用；`config/tools.yaml` 的 http_fetch 注释从"归 T6.7"改为落地语义全文；`config/README.md` 缺省姿态条目补"allowlist ≠ 出网受控"一句；`docs/architecture.md` §8.4 的残余风险行加反向不对称（容器 curl 不受 allowlist 约束）与取证指针。

- **交下去的账**：T6.8 把 `BUILTIN_TOOL_SPECS` 接进 loop 时，`http_fetch` 无需 `ctx.sandbox`（host 侧），但结果必须走 `wrap_untrusted`——本层的头部行与正文都是数据；M7 的 `http_fetch(<host>)` 规则可直接匹配 `permission_target`，缺省 ask 已按 ADR-009 备好；IP 钉连（关死 rebinding 残留）若将来要做，改动点是 `_fetch` 的请求构造处 + docs/sandbox.md §6 同步删"已知残余"；`config-check` 可考虑对"allowlist 含私有 IP 字面量"给 warning（现在只在运行时拒，装配期看不见）。

### M6 T6.8：loop 接上 tools —— 失败分类、装配注入、沙箱生命周期与 Q11

- **任务要求**：`TOOL_CALL_*` 事件（args 增量→完成→结果）、tool message 回灌、失败分类；顺带装配注入 `DockerSandbox`/`BUILTIN_TOOL_SPECS` 并定位 Q11 flake。验收：ScriptedModelClient 发一次 `read_file` → 前端出现工具卡片与结果。

- **范围决定（开工前用户选定，三问）**：① **沙箱探测失败 = 降级但响亮**（不 reject boot）：`auto` 下探测不过 → 服务照常起、容器类工具逐次回答 `sandbox_unavailable`、日志 ERROR 指名原因；`required` 保留 ADR-005 原话（隔离或不活），`off` 连探测都不做。理由：daemon 例行重启不该把整个产品带下线，且这是 **fail-closed 的降级**——少的是能力不是保证，本来该在容器里跑的东西一个字节都不落宿主。② **`tool_call.completed/failed` 带上限的 `preview`**（否则直播卡片只能等 run 终态的 history refetch 才有结果，多轮 run 期间满屏"…done, 12k chars"）：全文仍在 `message_part`（+ 溢出时 artifact）各存一份，事件里的头部是**刻意的第三份**，上限换的是"边跑边看"。③ **失败分类做 `status` + 具名 `code`**（不是只加 status）：`code` 让审计与 UI 徽章不解析文本就能回答"哪一步被什么拦住"（T13.7 演练要的），而 status 必须与 `tool_call.status` 同集合——不然同一件事在 trace 与流上两种说法。

- **实现口径**：
  - **事件载荷是 pydantic 模型，不是手拼 dict**。`app/agent/events.py` 新增 `ToolCallStartedPayload`/`ToolArgsDeltaPayload`/`ToolCallOutcomePayload`，进 `scripts/gen_typescript.py` 的 WIRE → 前端拿到生成的类型。codegen 的既有裁定"生成器绝不发明生产者没有的形状"由此兑现：`Event.payload` 仍是 `Record<string, unknown>`（一个信封带二十种事件，做全量 discriminated union 不是本片的账），但**生产侧确实类型化了**，客户端类型跟着走。`started` 的 `call_id`/`name` 可空是刻意的：网关可以先用参数片段开一个 slot、id/name 后到（`TurnFolder` 要到折叠才强制两者齐），所以 loop 现在会在身份到达时**重发一次 `started`**，reducer 按 index 合并——旧代码一次性 `announced: set[int]` 会让那张卡永远显示"tool"，而它的名字其实就在这条流里。
  - **失败分类的边界是谁知道原因**：`ToolFailure` 21 个值按阶段分组（registry 的七个 / gate 的两个 / dispatcher 的六个 / loop 合成的两个 / handler 自己声明的三个），`LookupFailure` 三个名字与 `ArgsCode` **嵌套共用一份定义**（`Literal[Literal[…], …]` 在运行时与 `get_args` 都扁平化，实测钉住）——"工具被禁用"是一个事实，两处各写一个拼写就是两个真相。`ToolOutcome.__post_init__` 拒三件事：`ok` 与 `status` 不自洽、失败没有 `code`、非终态值（`pending`/`running` 是行状态不是结果）。**产出方可达性由用例钉**：`CODE_PRODUCERS` 把每个 code 指到具体模块并断言该源码里有这个字面量，加一个 code 不写产出方就红。`ToolResult.code` 只给了 pipeline 看不见的原因——本片只有 `_exec` 的接缝缺失（`sandbox_unavailable`/`sandbox_capacity`/`sandbox_daemon`/`args_invalid`），65 个内置拒绝点不动：文案是产品面，逐点写 code 的代价是三次里程碑的测试churn，收益是零信息增量。
  - **装配是两件东西、两条生命周期**：`ToolRegistries` **每配置代一次**（缓存 4 代）——每 run 重算会把同一批 finding 每条消息刷一遍（噪声会教人无视它，而这条信息本来只有一次机会被读到），而且 catalog 进 prompt，两次推导就得永远确定性才不影响字节；`ToolDispatcher` **每 run 一个**（带 run 的 identity、snapshot 与 `tool_call` 行）。registry 构建失败时**降级为空 catalog 而不是 500**：走到这里说明 `config-check` 没拦住我们的不变量与运维文件打架，此时"能聊、没工具、ERROR 指名版本"比"每个 POST 都炸"更诚实。workspace 目录在 step 9b（run 行建好之后）用 `asyncio.to_thread` 建，且是 `ensure=True`：容器的 bind mount 源不存在不会是"空工作区"而是一条 docker 错误。
  - **沙箱对象在 boot 里定生死、在 lifespan 里干活**：`Runtime` 是 frozen，所以"我们问了、答案是不行"必须在构造前决定；lifespan 在 `reclaim_dangling` 之后跑 `reconcile(boot=True)`（否则上次进程留下的容器不在 `max_live_containers` 账上，第一个用户替一次重启付容量拒绝）、`start_housekeeping()` 挂在运行循环上、关闭时先停它。reload 改限额是**写回同一个对象**（`SighupReloader.add_after_reload`，只在被接受的 reload 之后跑、失败不翻结论——与 audit sink 同一条规矩）：换对象会把活容器变孤儿，而 ADR-005 的长生命周期容器装着用户的 cwd/env；`network_mode`/`image` 变更**改不了已存在的容器**（docker 在 create 时定死），所以只影响此后新建的、并 WARNING 记一句"旧容器等 idle TTL 收"，不假装全面生效。
  - **`/capabilities` 删掉了 `TOOL_METADATA`**，行由 spec 派生（`description` 首句 + `read_only` → `requires_approval`）。副作用是六个"声明了但没实现"的名字不再出现在表里——这是对的：这个端点回答"我能调用什么"，六张永远回 `disabled_tool`/`unimplemented_tool` 的卡片回答的是另一个问题。为了让"表干净"与"文件说真话"同时成立，`tools.yaml` 里那六个改成 `enabled: false`，**并且 schema 的缺省也改成 disabled**（`_unimplemented_entry`）：fixture 树不带 `tools.yaml`，只改文件仍会得到"干净树报 6 条 warning"。守卫双向钉——默认 disabled 的集合 == 无 handler 的集合，两边都不许多。实现它的里程碑在同一行把缺省翻回 true，能力就不会在自己存在之前先被打开。
  - **`config-check` 补上 registry 交叉核对**（T6.1 留的 TODO(T6.8)）：超限的 per-tool 值、被启但无实现的工具，现在在 boot/reload 时就能看见，不必等到第一条消息。同一份 `ToolRegistry.build` 的结果喂两个面（运维改配置前、以及装配真正构建时），所以两处不可能各说一套。

- **Q11：三副面孔，各自定位、各自修、各自有回归用例**（详见 `plan.md` §13.2 第 11 条）：① **挂死不是事件中枢，是 `ProviderClients.aclose` 的活锁**——`while self._closers: await gather(*list(self._closers))` 靠 done-callback 摘成员，而回调排度、`gather` 面对全已完成的子任务**根本不挂起**，于是同一个 ready-callback 里无限重检一个这一轮没人能清空的集合，timer 一起饿死（SIGINT 因此打不断）。取证链：`faulthandler` 栈钉在 `assembly.py:318 → tasks.py gather`、四个 DB 线程空闲、挂死前建的 watchdog 任务**从未触发**、OS 采样 3.0s wall / 3.0s CPU（正好一核）。同文件的 `settle()` 用的是批处理形状、不会楔死——这是"同一个不变量在相邻两个方法里只有一个被守住了"的形状。修成 `settle()` 的形状。② **cancel 读回竞态**：`request_cancel` 写完位就返回，终态行由 run 任务稍后写；读走 WAL 只读池、写走单写者执行器，两者没有提交边界 → `POST /cancel` 用"仍在运行"回答自己刚做成的动作。修法是打断成功时有界等待终态（`DEFAULT_CANCEL_SETTLE_S`），**不是**把测试改成轮询——端点契约是 `status` 描述这个 run。③ 定位期间撞出第三副面孔：run 绑定的流偶发丢收尾帧——`_items` 的"读到终态行 + 没有 recorder 了"就 return，但终态事件可能在 replay 快照与检查之间提交、signal 本订阅者、并释放 recorder，于是丢掉**已经耐久**的行。修法：先看 `sub.signalled`（唤醒才是"还有耐久行"的证据，行状态不是）。④ 护栏按计划的口径落：**加超时、不加重试**，用 stdlib 的 `faulthandler_timeout`（零新依赖；`pytest-timeout` 的 signal 法在 callback 间空转时同样有效，但没必要为它加一个 dev 依赖）。

- **验证**：
  - **验收逐条**：`tests/unit/test_api_tools_e2e.py` **9 条**真栈 e2e（真 config/middleware/`RunManager`/`EventHub`/`ToolRegistry`/`ToolDispatcher`，只有 provider 是脚本）——`read_file` 的帧序（`started` → **两条** `args_delta` 拼成原文 → `completed`）、卡片字段（`status`/`code`/`chars`/`preview`/`artifact_id`）、`tool_call` 行与事件同源（`namespace=builtin`/`kind=read`/`permission_effect IS NULL`）、history 两侧成对、第二次请求里结果以 `<untrusted source="read_file">` 回到模型、信封逐帧一致（`id:` == `cursor`、`event:` == `type`、键集合闭合、游标单调无重）；失败分类四例各自钉住一个 code（`disabled_tool`/`sandbox_unavailable`/`args_not_json`+`args_invalid`/`unknown_tool`/`handler_error`），其中 `unknown_tool` 还断言**不写审计行**（无 namespace 可填，编一个会腐蚀审计键）；预算一例断言 `len(preview) <= TOOL_RESULT_PREVIEW_CHARS < chars` 且 history 里是全文。
  - **前端**：`reduce.test.ts` +3（denied 不塌成 failed、preview 与 chars 同时在场、身份后到时的二次 `started` 合并成同一张卡）、`messagerow.test.tsx` +5（成功卡折叠、失败卡展开并显示 code、denied 说 denied 不说 failed、"6 of 41902 characters"、历史与直播渲染同一形状）。`make web-check`（eslint + tsc + prettier + vitest **131 passed** + `next build`）全绿。
  - **变异自证 2 处，都被杀**：① 把 `aclose` 的 drain 改回 `while …: await gather(*list(…))`（且第一次改写误动了 `settle()`、暴露出这两个循环文本相同——按最后一处出现才命中）→ 线程 `join(timeout)` 未返回、用例报"又楔住了"；② 去掉 `RunManager.cancel` 的有界等待 → 新用例立刻失败（并复现出"读已关闭的 DB"这一挂死伴随症状）。活锁的回归用例**必须**在独立线程 + 独立循环里跑：同一循环内的 `wait_for` 救不了自己饿死自己的忙等，写成"显然的样子"会得到一个挂住的测试而不是失败的断言。
  - **全量门**：hermetic **1999 passed**（排除 `test_api_stream.py`）+ 该文件 **17 passed**，并把该文件**连跑 12 次全绿**（修复前是挂死 ~2/15、cancel 竞态 ~2/15、丢帧 1/15）；docker 套件 `make test-docker` **55 passed**（`_exec.SandboxFault` 的 `code` 改成必填，只有生产侧的四个 raise 点受影响——用例里没有任何一处自己构造它，所以无需同步，而拒绝文案的断言仍然逐字命中）；`make lint` 全绿（ruff/pyright 0 error/config-check **0 error**/gen-ts **无漂移，340 行**）。
  - **真 dev 跑通**（`make dev FAKE_PROVIDER=1` 的脚本路径 + 一个 scratch `--data-dir`，`SANDBOX_MODE=off`，curl 打 API）：`run.started{tools: 6}` → `tool_call.started{call_id,name}` → 两条 `tool_call.args_delta`（参数被切成两半，逐字符拼回原样）→ `message.completed{stop:"tool_calls"}` → `tool_call.completed{status:"completed", code:null, chars:163, preview:"1\tvanilla-agent dev fixture…"}` → 第二回合文本。`scripts/dev_fake_provider.py` 因此默认第一回合就调一次 `read_file`（`--no-tool-demo` 关掉），并把 `SANDBOX_MODE` 打进启动横幅。

- **顺带更正的文档事实**：ADR-005 的"启动探测不满足即 fail fast"改成三档姿态并把理由写进 `docs/sandbox.md` §5（含两处对 blanket 措辞的成文偏离：`none` 档不探测网络能力、`auto` 档降级不拒启动）；`.env.example` 说清 `ALLOW_LOCAL_SANDBOX` **只是被接受、没有任何实现**（此前那行注释写着"1 = 直接在宿主跑工具"，而 `LocalSandbox` 从未存在——一个承诺了不存在的逃生口的文档比没有更坏），并新增 `SANDBOX_MODE`；`config/tools.yaml` 六个未实现名字改 `enabled: false` 并写清各自随哪个里程碑翻回；`docs/architecture.md` §6.2 补工具事件的载荷合同（共用模型、按类型折叠会把 denied 渲染成 failed、`code` 与 `preview` 各自为谁存在）。

- **交下去的账**：**M7 接 gate 时 `GateDecision.effect` 加 `ask` 一值即可**——`ToolOutcome.status` 已有 `denied`/`cancelled`，`tool_call` 行停在 `pending` 的机制 T6.2 就留好了，前端徽章也已认这四个值；`code="denied"` 与 `permission_effect`/`rule_source`/`grant_scope` 是同一件事的三种投影，M7 别再加第四种。`preview` 与 `code` 都进 §8.6 的 redaction（sink 拥有），M7/M13 若把 preview 上限做成配置项，记得它同时是 event_log 体积旋钮。沙箱侧剩两件事：`sandbox_mode=off` 时 glob/grep/bash 的拒绝文案说的是"这个 build 没接沙箱"，而 `off` 是"这台机器刻意没有"——两者对模型是同一条指令、对运维是两件事，若将来要分开，接缝是 `ToolContext` 带一个部署事实而非改文案。`workspace` 表（`root_path`/`container_ref`/`container_state`）至今**没有生产者**：ADR-005 选了 label 做重启对账，写一行只能半真的状态（容器在跑而表说 absent）比不写更坏，所以本片刻意不写；真要它就得连带把 `container_state` 的迁移责任定下来（T13.x 的运维视图或 T6.x 的后续）。`EnvironmentInfo.os_arch` 仍为 `None`——补它要在 boot 读镜像 fact（`probe()` 手里就有），而 prompt 的这一段现在由 `sandbox.network_mode` 决定，没有arch也自洽。


### M6 T6.9：前端对话呈现收敛 —— 一次调用一行、一次提问一张卡

- **任务要求**：① 单次工具调用从开始到结束合成一张卡（折叠是一行，点开是参数与结果），历史里
  独立成行的 `role='tool'` 行不再自带卡片；② 一个用户问题的完整内容（多轮工具调用、每轮思考、
  最终回答）落在同一张卡里，到下一次用户输入才断。验收：纯函数单测 + markup 用例 + `make web-test`
  / `npm run build` 全绿，且**流式与刷新后的历史渲染同一张卡**。

- **落点与边界**：新增 `web/src/lib/transcript.ts`（纯函数层），`components/MessageRow.tsx` 退化为
  只管 markup，`components/ChatPanel.tsx` 的 `rows` 变成一次 `buildTranscript(messages, liveRuns)`。
  **service、SSE 事件契约、`lib/reduce.ts` 的折叠语义、codegen 全未改动** —— 分组与配对需要的东西
  早就在线上了：`MessageView.run_id`、`tool_call.payload.id` ↔ `tool_result.payload.call_id`、
  `message.completed.message_id`、`BubbleUi.turn`。规则放在纯函数层而不是组件里，理由与
  `reduce.ts` 同源：本仓库组件测试走 `react-dom/server` + 字符串断言（无 jsdom），而这里最难验的
  三条规则都是**行的序列**性质（一行跟着另一行、历史尾巴接在飞气泡），只有拿到数据结构本身才断言得动。

- **实现口径**：
  - **配对键只有 `call_id`**。id 由 provider 铸、loop 原样透传，所以历史侧与流式侧说的是同一个名字；
    位置匹配被明确拒绝——并行调用下 `tool_result` 的到达顺序与调用顺序无必然关系，按位置会把
    A 的答案写到 B 的卡上，"错得整齐"比"少一格"更坏。`tool_call` 卡片永远在（哪怕结果没到），
    结果只在命中时填进去；配不上的结果（历史页被 `HISTORY_PAGES` 截成前缀、或 `repair_history`
    把答案插在没读到的行后面）**挂到它前面最近的那个 turn**，实在没有 turn 才开一张无头卡：
    模型看过的东西不能因为前端读不到就消失。
  - **分组键是 `run_id`，但 user 行无条件断卡**。`app/agent/assembly.py` 给触发 run 的那条 user
    消息也打了同一个 `run_id`（幂等与重连要靠它对齐），所以纯按 `run_id` 分组的实现会把用户自己的
    气泡吞进助手卡片里 —— 这是本片唯一的"看起来对、实际错"的写法，用例专门钉住。同理，一个 run
    被 §4 的 `awaiting_input` 人工回复切成两张卡时，卡的键要带序号（它同时是 React key），且 run
    的终局结论只写在最后一张上。
  - **轮号用位置不用 `BubbleUi.turn`**。历史表没有 turn 列，只有事件载荷里有；用组内序号是唯一
    两条路径都能算出同一个标签的量（`thinking · turn 2` 在直播与刷新后必须说同一个数）。
  - **turn 的稳定键是 `messageId ?? bubble.key`**。终态帧触发历史重取时，同一轮从"来自 fold"变成
    "来自行"，键不变才不会重挂载、才不会把用户已展开的折叠区冲掉。叠上原有的 `message_id` 去重，
    `buildTranscript` 对"历史 + 在飞"混合输入的合并是原地续写而不是重排。
  - **主体是"最后一个说了话的轮"**，不是"最后一个轮"：多轮 run 里 turn 2 刚开、只吐了思考时，
    若按后者回答区会突然空掉。代价是最终回答开始吐字的那一刻，上一轮的中间文本会从主体移进
    折叠区 —— 一次移动，且方向正是读者预期的（新话顶上来）。
  - **折叠区的开合是派生值**：流式中展开、结束后全成功收起、有 failed/denied/cancelled 或断轮则保持
    展开。已知代价是流式期间用户手动收起会被下一个增量重开；改成"挂载时取一次初值"是一行的事，
    注释里写了，本片按选定口径保持派生。
  - **单卡不套折叠区**：一轮 + 只有思考 + 无工具的普通问答，过程区里只有那个 `thinking` 块，套两层
    `<details>` 是拿外壳描述外壳；这时直接把 `thinking` 块放在回答上方，视觉与 T5.5 之前一致。

- **验证**：
  - `web/src/lib/transcript.test.ts` **18 条**（纯数据）：调用与答案合一张卡、`ok:false` 走 failed、
    并行两调用逆序到达仍按 id 对上、孤儿结果挂前一 turn / 无 turn 时开无头卡、run 合卡、
    user 行断卡（含"user 行带同一个 run_id"这一条）、两个 run 两张卡、`run_id` 为空的行不互并、
    一个 run 被人工回复切成两卡时键不同且结论只在末卡、`message_id` 去重、在飞轮接在已落盘轮之后、
    终局结论 `failed: provider_error` 重取后仍在（此前会被去重掉，失败看起来像完成）、
    取消不重复说 code。**核心一条是深比较**：把一段真实事件喂 `reduceAll` 折成 `RunUi`，与把同一个
    run 的持久行喂 `buildTranscript`，两条路径的卡**逐字段相等**（含 turn 键、工具卡、轮号、note）。
  - `web/src/components/messagerow.test.tsx` 重写为 11 条 markup 断言：user 行仍右对齐/限宽/不走
    markdown、单轮纯问答不含 `process ·`、多轮合成一卡且 `TOOL` 标签彻底消失、
    `tool: read_file  done` 一行带参数与结果、成功折叠 / 失败展开并显示 code、denied 不说 failed、
    截断说"6 of 41902 characters"、以及历史与直播两段 markup 同时命中同一批片段。
    `lib/testing.ts` 补 `makeMessage`/`makePart`/`makeBubbleUi`/`makeRunUi` 等行级 fixture 构造器
    （payload 键与 `app/agent/loop.py` 的 `_persist_*` 对齐，避免 fixture 测一个服务端不发的形状）。
  - 门：`npx tsc --noEmit`、`npx eslint .`、`npx prettier --check`、`npx vitest run` **157 passed
    (11 files)**、`npm run build` 通过。
  - 已知且成文的呈现差异（不是本片缺陷）：历史行只存 `call_id/name/content/ok`，失败 `code` 是事件
    载荷，所以刷新后 `failed` 行少了 `timeout` 这类词；同理事件侧的 `chars` 是全文长度而历史侧的
    `content` 就是全文，"N of M characters" 只在直播时出现。要补齐得动 `_persist_tool_result` 的
    载荷，属后续 TODO，不在纯展示层里偷偷假造。

- **交下去的账**：`docs/plan.md` §12 里"UI 丢字/重放"那几条风险现在的断言点从组件搬到了
  `transcript.ts`，M8 的 human-in-the-loop 真把 `awaiting_input` 接上时，"一个 run 两张卡"的
  键序号与结论落点需要一条真 e2e（本片只有构造出来的数据用例）；artifact 溢出（T6.2）的
  "全文另存"目前仍只在 trace 视图（T10.4）有接缝，卡片上的 `N of M` 要变成"可展开全文"时，
  接缝是 `MessagePartView.artifact_id` 而不是再抄一份正文。
