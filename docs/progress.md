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

- **当前状态（2026-12-01）**：**M6 进行中**——**T6.4 ✅**（`sandbox/docker.py`：label 对账的 ensure/exec/release + 三档网络 + 容量/LRU/reconcile + housekeeping + 启动探测；docker e2e 36 条含跨用户隔离三条硬断言，见 §2 与 `plan.md` r3.46 行）、**T6.3 ✅**（沙箱接缝 `app/sandbox/`（base+FakeSandbox+限额消费）+ 预烘焙镜像 `sandbox/image/Dockerfile` + `scripts/sandbox_build.py`/`make sandbox-build` + `docs/sandbox.md`，见 §2 与 `plan.md` r3.45 行）、**T6.2 ✅**（`tools/dispatcher.py`：段间有序的并发调度 + per-tool 超时 + 结果 spill + `tool_call` 行生命周期，见 §2 与 `plan.md` r3.44 行）、**T6.1 ✅**（工具声明面 `tools/base.py` + 由 snapshot 构建的 `tools/registry.py`，见 §2 与 `plan.md` r3.43 行）；此前 **M5 收官**——**T5.5 ✅**（thread 侧栏/切换/标题、markdown、capabilities 侧栏、注册页、错误/重连，见 r3.42 行）、**T5.4 ✅**（前端骨架 + 三条 lib + 登录页 + 流式面板 + 浏览器实跑，见 r3.41 行）、**T5.3 ✅**（线格式模型 → 一个生成的 TS 文件 + 漂移即失败 + 用真响应校验归一化，见 r3.40 行）、**T5.2 ✅ 收官**（入口切片 + a 装配层 + b REST 面 + c SSE 路由 + 评审轮）、**T5.1 ✅**（SSE 流门面，见 r3.34 行）。下一项 **T6.5**（`builtin/fs.py`：read/write/edit/delete/move + host 侧 realpath）；开放问题见 `plan.md` §13.2（新增 Q11：`test_api_stream.py` 套件级 flake，T6.8 必须一并定位）。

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
