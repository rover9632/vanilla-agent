# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M11）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M10、M14）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M11）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。

- **2026-12-15 r3.90**：**M11 开启（文档搬家 + T11.1 ✅）**。按维护规则 3，M14 的 §1 索引行（r3.79–r3.89 + 当时"当前状态"）与 §2 各节（T14.8 跟进 → T14.1）整体移入 `docs/progress-history.md`（该文件标题/§1 范围随之改到 M0–M10、M14 / r1–r3.89）；本文件自此只装 M11。**T11.1 落地**：新 `app/mcp/`（`config.py` 刻意不 import SDK，T11.2 才碰协议面）；路径口径住 `app/config/loader.py` stage 5 的新谓词 `declared_path_problems`（MCP stdio argv 与 plugins/hooks 同一扇门：`..` 段、`~`、声称逃出 `config/` 的相对路径拒绝；绝对值=宿主事实放行；裸相对词由 plan 携带的 `cwd=repo_root` 钉住语义）；`build_mcp_plan -> MCPPlan` 产 launch shape（超时两层解析、disabled 留册、secret 保持 `SecretStr`、非 loader 来源经 `MCPPlanError` 复读）。见 §2 T11.1 行。

- **当前状态（2026-12-15，M11 进行中）**：**74 / 92 TODO 完成**，下一项 **T11.2**（`mcp/clients.py` 生命周期，待批）。跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口；④ T13.2 接住"加载次数/正文每轮付费"的账（读 `run.params_json.config_version` + `dump` 的 `content_sha256`，不需要新列）。M10 的 T10.4b（`todo_write`）经用户明示暂缓。另有一笔**与代码无关的待决账**：89b4037 改出厂 `settings.yaml`（`image_models: [deepseek-flash]`）后，三条钉"出厂图片门关闭"姿态的用例随之失败（`test_shipped_config::test_default_posture_is_the_pinned_safest_one` + `test_api_attachments` 消费例 + `test_api_attachments_e2e` 全链路例——前两者在未含 T11.1 改动的 HEAD 上复现，第三例同因的 assert-then-replace 漂移哨兵）；改回配置或重钉测试，由用户定夺。

## 2. 已完成 TODO 的实现与验证记录（M11）

### M11 T11.1：MCP 配置层 —— `MCPPlan` 是交付形状，路径口径住在 loader

- **任务要求**：§9 T11.1 行——新 `mcp/config.py`：`config/mcp.yaml` → `MCPPlan`（stdio command+args+env、http url+headers、`requires_approval`、`enabled`、`connect_timeout_s`），secret 仅 `${env:}`。验收：单测（配置校验、缺 env 报错清晰、路径越界拒绝）。

- **实现口径**：
  - **判定与交付分居两处，扇门只有一个**：路径裁决住 `app/config/loader.py` 的 stage 5（新谓词 `declared_path_problems`，与 plugins/hooks 的 containment 同批执行 ⇒ boot 拒启动、reload 保旧快照、`config-check` 报同一批 finding，一个作者）；`app/mcp/config.py` 只做**交付形状**，且不 import `mcp` SDK——T11.2 的 clients.py 才需要协议依赖，此前 import 本模块必须便宜（ADR-007 的导入面账）。方向沿用 skills/subagents 先例：`app.mcp` 读 `app.config`，运行时层不反向依赖它。
  - **口径只审"声称是路径"的 token**（argv 是自由文本，门误伤一次就会被绕成装饰）：`..` 路径段一律拒（段=按 `/` 切分；`0..255` 无此段，`--k=../x` 要连 flag 值一起扫——glued 首段 `--k=..` 会漏）；`~` 拒绝（stdio 走 exec 无 shell，波浪号会以字面量进 child）；`./` 前缀与 command 里含斜杠的相对值归一化后必须落在 `config/` 内（§5 的相对锚点是仓库根）。**绝对值放行**：在此阶段与 `${env:VAR}` 展开值不可区分，而 §5 明文允许 path 用 env 引用；`*.local.yaml`（宿主事实的既定落点）本就不经 stage 5。裸相对 argv 词（`config/mcp/fs-root`、`@scope/pkg`）不改写也不被审——它们不是路径声称，语义由 plan 携带的 `cwd=repo_root` 在 spawn 时钉住。
  - **`MCPPlan` = launch shape**：超时两层解析（server 值 ?? roster 根值）在 builder 完成，消费者不再复算；disabled server **留在名册**、`connectable` 收窄（T11.5 的 status 要分得开"关着"与"不存在"）；`env`/`headers` 保持 `SecretStr`（repr 安全，解包是 clients.py spawn 时的显式动作）；stdio 的 `./` 声称被锚成绝对（`--root=./x` 重建为 `--root=/abs/x`，flag 形状保留），相对含斜杠的 command 同理（execvp 语义：含斜杠即路径）；`__post_init__` 把 transport 两半 XOR、stdio 必带 `cwd`、名册名字唯一钉成结构。
  - **builder 复读同一谓词是为不经 loader 的来源兜底**：插件贡献的 servers（T12.4 之前不存在，之后经 merge 进快照）不经 stage 5；`build_mcp_plan` 重跑 `declared_path_problems`、收集式抛 `MCPPlanError`。经正常门装载的名册永远触发不了它——触发即指认手工构造。
  - **§2 架构图的"``MCPPlan(+已连工具)``"本片不落 snapshot**：`ConfigSnapshot.mcp` 维持原始 `MCPConfig`（loader 的门对 source/行号归因负责），plan 由 T11.2 的 lifespan 按快照代际派生；"(+已连工具)"的增长在 clients.py。

- **验证**：新 `test_mcp_config.py` **18 例**全绿——装载+建计划字段逐一对账（锚定、超时 fallthrough、disabled 保留于 `servers`/缺席 `connectable`、header 拼接值）；`repr(plan)` 无敌意明文（`**********` 在、fixture 值不在）；缺 env 与空 env 各报具名变量且 fault isolation（`loaded.mcp is None`）；schema 形状错（stdio 携 url）仍走同一扇门；**拒绝面 7 组参数**（command 的 `..`/`./` 逃逸/`~`/裸相对逃逸，args 的 `..` 段/`=` glued/`./` 声称）各钉精确 `servers[0].*` path、"containment 不 void 模型"（plugins 先例）与 builder 复读同路径；**不误伤面**三 server 零 error（PATH 名、`${env:}` 绝对 root、`@scope/pkg`/`0..255`/裸 `config/…` 词 argv 原样透传）；`MCPPlanError` 收集两条具名 problem；结构 pin 四例；空名册合法。全仓 hermetic `make test`：除三例**预存在失败**（89b4037 出厂配置漂移，见 §1"待决账"）外全绿；`make lint` 触改文件绿（ruff check/format、pyright 0 error）；`make config-check` 出厂树 0 error；`*.local.yaml` 覆盖与 plugins/hooks 既有门未受影响（相关用例全绿）。

- **交下去的账**：
  - **T11.2**：`clients.py` 消费 `plan.connectable`，在此首次 import SDK——stdio 用 `command/args/env 解包/cwd`（`StdioServerParameters`），http 用 `url/headers`；建 plan 处捕 `MCPPlanError` → 该 server 降级 disabled + 写 `ConfigIssue`/report（§12 风险行的既定口径：坏 server 不拖垮启动）；重连退避与健康状态归它，本层只交静态名册。
  - **T12.4**：插件贡献的 mcp servers 进 merge 后，manifest 校验侧应复用 `declared_path_problems` 做同一条路径口径（装配期报错优于 lifespan 降级），别让 builder 的兜底成为插件路径的第一道门。
  - **T11.5 / docs/mcp.md**：status 面读 `plan.servers`（含 disabled）时不得外泄 command/args/env 名（§7 脱敏行）；文档要写明"宿主 binary 与数据目录用 `${env:}` 或 `mcp.local.yaml` 表达"这条口径的边界（loader 放行绝对值≠鼓励写进提交文件——CLAUDE.md 可移植性是评审侧的门）。
