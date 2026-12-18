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

- **2026-12-15 r3.91**：**T11.2 ✅ —— MCP 连接生命周期**。新 `app/mcp/clients.py`：`MCPClients`（每 connectable server 一个 owner task：connect→`tools/list`→心跳 park→失败退避重连；握手/请求超时走 SDK session 读超时 + `mode="legacy"`——从外部 cancel `Client.__aenter__` 打断 anyio 自清理并孤儿化子进程，实测坐实）；stop 为协作式事件（`__aexit__` 必须与 `__aenter__` 同任务，shield 换任务被 anyio 拒绝）；`status()` 结构上不含 argv/env/header（§7 脱敏是构造保证）、`findings()` 以 warning 级 `ConfigIssue` 报降级；reload 经 `reconcile` after-hook 按 plan 值相等 diff（未变连接的会话活着）；lifespan 接线在 `main.py`（start 于 serve 前、stop 于 reloader drain 后）。测试 fixture：`tests/fixtures/mcp/stdio_server.py`（SDK 自家 `MCPServer`，§14 既定测试面，不进产品面）。见 §2 T11.2 行。

- **2026-12-15 r3.92**：**T11.2 跟进 + T11.3 ✅ —— MCP 工具桥接**。`MCPClients` 加 `epoch`（目录变更计数，T11.2 片预留的缓存键面）；`ClientLike` 协议补 `call_tool`。新 `app/mcp/bridge.py`：`build_mcp_specs` + `McpToolBridge`（`ToolRegistries` 缓存键改 `(version, mcp-epoch)`——目录变化只影响未来 run，`app.agent` 经结构协议认识桥、不 import `app.mcp`）；名字 sanitize/collision-drop 带具名 finding；**权限矩阵** fail-closed：destructiveHint⇒write+destructive、readOnlyHint⇒read 且 `read_only=True` 仅在 `requires_approval:false` 的 server、无 hint⇒network；handler 按原始名调用、断连/异常/isError 统一落 `ok=False`→`failed/handler_error`（无新失败码）；结果归一为单条文本（image/audio/blob 具名定量占位、base64 不进 context、structuredContent 仅补空）。fixture 加 `fail` 工具（走 SDK 的 `ToolError`＝isError 通道，崩溃文本留服务器侧的语义写进注释）。SDK 2.x 属性名坑（snake_case 是 Python 属性、alias 读不得）钉进注释与用例。见 §2 T11.3 行。

- **2026-12-16 r3.93**：**T11.4 ✅ —— elicitation→interrupt，sampling 明确拒绝**。关联问题先实测定调（真 stdio 上 legacy 回调读不到调用方 contextvar；modern era 对经典 back-channel 直接拒），用户圈定 **slot+锁**：新 `app/mcp/elicitation.py`（每 server in-flight 槽 + 调用锁；回调投递、**run task** 走 `raise_interrupt`、答案经私有 future 送回）。`prompts.py` 加 `ElicitationPrompt/Field/Answer` + 有界拍平（typed-array 的 options 在 `items` 里——修过；非 http(s) url 与认不出的 shape 回 ErrorData 不出空卡）；`answers.py` 接第四类（`_UNIMPLEMENTED` 清空、带 scope 400 同 question 判）；`MCPClients.call_tool` 走 drive、注册回调即宣告 elicitation capability、sampling 留 SDK 默认拒绝；main 双端接线；前端 elicitation 卡片（form 逐型渲染 + URL 确认 + 发送前把关）。§7 resolve 行同步改口。见 §2 T11.4 行。

- **2026-12-16 r3.94**：**T11.5 ✅ —— M11 收官（status 端点 + 运维文档）**。`/mcp/status` 的 T1.8 占位字段转正：`state` 扩为 `not_connected/connecting/connected/degraded`（manager 的 disabled **折进** not_connected——`enabled` 位是唯一事实）、`tool_count`/`last_error`（净化文本）来自 `MCPClients`；view 以 roster 驱动行、manager 填活状态（幽灵 entry 造不出行）；`build_router(store, mcp=None)` 可选协作者，gen-ts 再生成（union 扩宽 1 行，**M11 全程唯一一次线改动**）。新 `docs/mcp.md`：改动清单五步、§7 脱敏字段表、权限矩阵（annotations 是证词、`requires_approval` 是钥匙）、elicitation 两条明码代价 + sampling 拒绝、信任边界、七行排障表；`config/README.md` MCP 行改写成运维口径 + 指针。见 §2 T11.5 行。

- **2026-12-17 r3.95**：**测试策略收口——配置用例盯合法性不盯具体值（plan §10 新行定案）**，并随之结清 §1 末"与代码无关的待决账"（按重钉测试方向，不改回配置）。`test_shipped_config.py` 重写：姿态/数值/roster/规则清单/示例 slug 的值钉全部撤除，保留并强化合法性面（零 findings 装配、索引↔目录镜像、grammar+provenance、明文密钥扫描、示例引用界、文档锚点），唯一 roster 钉为 `todo_write`。功能套脱钩：`http_app.DEFAULT_MODEL` 从 config 树读回（local 替换语义同步 loader）；`test_api_tools_e2e` 的 catalog 断言从快照派生 enabled 集（`todo_write` 钉保留），skill/agent 两例改按形状从快照挑示例并以快照值断言；`test_api_attachments_e2e` 的 image 门改 YAML 级自造（值 = 当时的 `model_name`）；`test_api_attachments`（切片套）新增模块级 `env` fixture 自带树（门 held 关 + 自设 1 MiB 上传界，超限例不再依赖出厂数值）。验证：全仓 hermetic `make test` 绿；另做配置漂移探针（改模型名/关门/改限额/改正文/加合法规则）复跑全绿确认脱钩成立。见 §2 维护行。

- **2026-12-18 r3.96**：**M15（出网策略改造）插入计划**，未开始实施。定案进 `plan.md`：§2 **ADR-017**（`http_fetch` 从"名单准入"改"默认询问 + 名单免卡"：`allowed_domains` 降为 pre-approved 免卡名单、新增 `unlisted: ask|deny`（缺省 **ask**，用户明示）与 `denied_domains` 硬拒名单；scheme/每跳地址检查/大小与超时界/untrusted 包裹原样保留）；§9 **M15 T15.1–T15.4**（实施序 T15.1 connection pinning → T15.2 门形翻转 → T15.3 配置面/config-check/README → T15.4 测试与文档收口；`unlisted: deny`+空名单逐字节复刻旧姿态）；§13.2-12 rebinding 残差改记"由 M15 回答，T15.1 先行"；§9 头部进度行 92→96。背景与"全球信任域名名单为何不存在/不顶用"的论证留在会话记录。

- **当前状态（2026-12-18，M11 收官 + r3.96 插账）**：**78 / 96 TODO 完成**。M11 五片全部落地（T11.1–T11.5 ✅）；**手动验收项留用户**：按 `docs/mcp.md` 接一个真实第三方 server，核对 `/mcp/status` 与 config report 一致。下一项由用户圈定：按原序 **M12 T12.1**（hooks 执行面）、或 **M15 T15.1**（出网 pinning，见 r3.96），T10.4b（`todo_write`）仍暂缓；开 M12 时按维护规则 3 把本文件 M11 各节移入 `progress-history.md`。跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口（M11 后语义再+1：还要并「已连 MCP 工具」，registry 的 MCP 门与桥接 findings 是现成读面）；④ T13.2 接住「加载次数/正文每轮付费」的账（读 `run.params_json.config_version` + `dump` 的 `content_sha256`，不需要新列）。~~与代码无关的待决账（89b4037 姿态改动打红的三条钉值用例）~~ **已结**：r3.95 按新策略重钉测试（撤值钉、功能套自造值），配置保持 M14 起的开放门不改回。

## 2. 已完成 TODO 的实现与验证记录（M11）

### 维护 · 2026-12-17（r3.95）：配置测试盯合法性不盯值 —— 值钉撤除与功能套脱钩

- **要求**：`config/` 的数值/名单是高频运维改动面，人工无法为每个值维护对应测试样例；配置面测试只盯**合法性**，功能测试需要特定值时**自带值**（定案写进 `plan.md` §10「配置值与测试」行）。89b4037 放开 `image_models` 后打红的三条钉值用例即此病的实例。

- **落点与口径**：
  - `test_shipped_config.py` 重写为合法性套：装配零 findings（schema/`${env:}` 展开/跨文件 `validate()` 全在此门后，值改错了照样红）；skill/agent 索引与磁盘目录**互为镜像**（slug 集合从树上读，不再在册）；权限规则只查 grammar、provenance 连续、无重复（条数/效果/pattern 不再在册）；明文密钥扫描、示例引用界（`allowed_tools`/`exclude_tools`/mode/预算 ∈ 装配面）、文档锚点原样保留。撤除的值钉：姿态数值（容器数/并发/附件四界/TTL/超时）、`EXPECTED_ENABLED` 全名单、env 引用集合相等、示例正文短语。唯一保留：`todo_write` 禁用位（无 handler = 代码事实）。
  - `http_app.DEFAULT_MODEL`：从 `settings.yaml`（存在 `settings.local.yaml` 则按 loader 的**整替换**语义取胜者）读回 `provider.model_name`，不再是硬编码——线程/运行断言的是"API 跟随配置的默认值"这件事。
  - `test_api_tools_e2e.py`：catalog 断言 = 「投影与快照 enabled 集逐名相等」+ `todo_write` 不在列（钉因由保留）；"shipped skill/agent 端到端可用"两例改为**从快照按形状挑示例**（read-only 工具集的 skill / 带 `exclude_tools` 的 agent），断言读快照值（版本、正文、预算、排除集），改示例文字不再要求改测试。
  - `test_api_attachments_e2e.py`：`image_models` 翻开改 YAML 级编辑（值 = 当时的 `model_name`），撤掉 assert-then-replace 文本哨兵；`test_api_attachments.py`（切片套）自带 config 树：门 held 关（降级断言是机制的，不是出厂姿态的）+ 自设 1 MiB 上限（超限流随之变小变快）。
  - `test_workspace_attachments.py`：TTL 常量注释改口（注入值，非配置读取）。
- **验证**：全仓 hermetic `make test` 全绿；漂移探针两轮——(1) 模型改名+示例正文改写+加合法规则；(2) 再叠加图片门关闭、`max_file_bytes`/容器数/并发/`max_turns`/provider 超时/`max_tokens` 改动——每轮全量复跑均绿；探针期间误写两条**非法**规则（`glob(**/*.probe)`、`grep(*)`）被启动门正确拒绝，反证合法性门仍在位。探针改动已全部还原，工作区只余测试与文档。

### M11 T11.5：status 端点与运维文档 —— roster 驱动行，manager 填活状态

- **任务要求**：§9 T11.5 行——`GET /mcp/status` 只读端点（server/状态/工具数/last_error）+ `docs/mcp.md`（加 server 的改动清单 = 改 `mcp.yaml` + reload；信任边界；排障）。验收：按文档手动接入一个真实 server；status 与 report 一致。

- **实现口径**：
  - **T1.8 当年留的占位字段原位转正**（`state: Literal["not_connected"]` + `tool_count`/`last_error` 空转了三个里程碑，等的就是这一刻）：`state` 值集扩为 `not_connected/connecting/connected/degraded`。**manager 的 `disabled` 健康态折进 `not_connected`**——行上已有 `enabled` 位，状态字段再复述一遍就是两个作者；`not_connected` 的语义因此是「roster 认识它、此刻没有活连接」（未启动/已关/被摘）。
  - **join 的方向是死的**：roster（`store.current.mcp.servers`）驱动**行**，manager 按名字填活状态。幽灵 entry（reload 摘掉后 manager 里残留的名字）造不出行；manager 缺席（没接线的 harness）时整列 `not_connected`、`tool_count=None`——`None` 与 `0` 是两件事（「不知道」不是「零个工具」）。
  - **脱敏三层，层层独立成立**：结构上模型没有 command/args/env 字段（§7 的「命令与环境变量名不外泄」是形状保证不是过滤保证）；`last_error` 在 manager 侧就已净化（异常组拆到叶、含 `://` 整段替换、300 字符封顶——T11.2 的 `_sanitize_error`，本片零新增逻辑）；e2e 对 **RAW body** 反泄漏 grep（fixture 路径、`command`、env 名、`.yaml`、`config/` 一个都不许出现）。
  - **`build_router(store, mcp=None)`**：可选协作者，主装配传 `runtime.mcp`；capabilities 路由器的「纯 `store.current` 读」性质对 `/capabilities` 原样保留，status 是显式的第二个数据源。
  - **`docs/mcp.md` 的写法**：每节回答一个运维问题而不是复述架构——五步改动清单（含 local overlay 与 config-check 自检）、status 字段表（含「不出现什么」）、权限矩阵（**annotations 是证词、`requires_approval` 是钥匙**这句是 T11.3 裁决的用户可读形）、elicitation 的**两条明码代价**（同 server 跨 run 串行；人等待计入工具 `timeout_s`，等不到就以超时收场、server 收到 cancel）与 sampling 的明确拒绝、信任边界（stdio server = service 权限运行、路径口径、外部输入四处消毒）、七行排障表（每行「症状→先看→常见原因」）。
  - **`config/README.md`** 的 MCP 行从「一行占位」改写成与技能/子代理行同级的运维口径（装配期校验、requires_approval 语义、生效方式），细节指针到 `docs/mcp.md`；文件职责表的 `mcp.yaml` 行同步去掉「连接随 T11」的将来时。
  - **线改动账**：gen-ts 再生成，`MCPServerStatus.state` union 扩宽——**M11 五个片合计唯一一次线改动**（elicitation 走 `Interrupt.prompt: dict` 的既有窄化通道、工具行走既有 `tool_call.*` 帧）。前端无组件消费此端点（`getMcpStatus` 在 api.ts 备着），CapabilitiesPanel 未动。

- **验证**：`test_config_exits.py` **+1**（`test_mcp_status_joins_live_state_onto_the_roster`：ghost entry 不成行、degraded 行带净化错误、connected 行 `tool_count=3` 来自 `tools()` 而非 status 的计数——两个读面各自对账；旧 roster-truth 用例改口为「无 manager ⇒ 占位态」）；`test_mcp_bridge_e2e.py` **+2**（真子进程：`connected` + `tool_count=6` + RAW 反泄漏五连 grep；`sleep` 假 server 拖到 `degraded`，`last_error` 含 "timed out" 且 body 不含 `time.sleep`/`args`/`command`/`.yaml`）。全仓 hermetic `make test` 除 §1 待决账三例外全绿；`make lint`（ruff、全项目 pyright **0 error**）；config-check 0 error；`make gen-ts-check` 再生成后**无漂移**；`make web-check` 全链绿（vitest **331**）。**手动验收项（按文档接真实第三方 server、status 与 report 一致）留用户**——脚本化替身（fixture stdio server 全链路）已在上列用例。

- **M11 整体交下去的账**（散在各片的汇总，避免收官即失忆）：
  - **T12.4/T12.5（插件贡献 MCP server）**：manifest 的 `mcpServers[]` 进 merge 后，路径口径要在 **manifest 校验侧**复用 `declared_path_problems`（装配期报错优于 lifespan 降级）；`build_mcp_plan` 的 `MCPPlanError` 复读兜底仍在，但它不该是插件路径的第一道门。`enabled_tool_names`（欠账③）届时扩成「内置 ∪ 插件 ∪ 已连 MCP」，registry 的 MCP 门与桥接 findings 是现成读面。
  - **T13.6（部署）**：systemd 单元无需为 MCP 特设——stdio 子进程随连接关闭被 SDK 回收（进程树 terminate），`WorkingDirectory` 与 plan 的 `cwd` 冗余但无害；`docs/mcp.md` 的排障表已按「服务日志 + status 端点」两个入口写。
  - **T13.7（安全演练）**：三个新演练候选——elicitation 表单的注入面（server 文案进审批卡，React text 语义已挡 tag，但值得一次红队过）、per-server 锁的饥饿（一个 park 住的 elicitation 卡死同 server 所有 run 直到工具超时）、`last_error` 净化规则的绕过样本（含 `://` 才替换——不带 scheme 的敏感串是已知残余）。
  - **SDK 升级时**：`mode="legacy"` + ping 探针 + 窄化的 deprecation 过滤（`clients.py` 顶部）是一组耦合决定；`elicitation` 的 slot+锁方案绑在「回调不在调用方 task」这个实测事实上，现代 era 的 server 若普及 input_required 嵌回路径，关联可以免费——届时连同 mode 一起重开（`elicitation.py` 模块 docstring 有全部实测依据）。

### M11 T11.4：elicitation 走前端 —— 槽与锁把收包 task 的问题交还给 run 自己问

- **任务要求**：§9 T11.4 行——`mcp/elicitation.py`：server→client elicitation 映射为 interrupt；`sampling` 明确 unsupported（返回清晰错误而非静默）。验收：elicitation 走前端审批并回填；sampling 请求返回预期错误。

- **开工前的实测定调**（写进 `elicitation.py` 模块 docstring，决定整个形态）：
  - **legacy 模式下回调不在调用方 task 里**：真 stdio 传输上，session 的收包 dispatcher task 于 connect 时创建；`call_tool` 外围 set 的 contextvar 在回调里读得 `None`（内存传输"看得见"是假象——同进程共享 task tree 的产物，教训：**关联必须在真传输上证**。
  - **切 modern 不是出路**：`mode="auto"` 下经典 server 的 `elicitation/create` back-channel 被 SDK 直拒（"no back-channel for server-initiated requests"）；T11.2 的 `mode="legacy"` 三理由原样成立。
  - 结论：run 归属必须在我们的层垫——用户圈定 **slot+锁**（代价：同一 server 的 MCP 调用跨 run 串行；elicitation 罕见且人驱动，实际几乎不可见；跨 server 与 builtin 不受影响）。
  - **invariant #1 是这次设计的裁判**：`raise_interrupt` 的 caller contract 写明"必须跑在 run 自己的 task 里"（状态翻转与事件宣告都是己方动作）——回调 task 顺手 raise 在最开始就是禁路，slot 方案不是为了优雅，是为了这条不变量。

- **实现口径**：
  - **两段式会合**：`callback_for(server)`（session task 侧）把 `(params, future)` 投进该 server 的槽并 await——槽不在（只可能是非 call_tool 触发的请求）就回 `ErrorData` 说明原委；`drive(server, run_ctx, invoke)`（**run task 侧**，bridge handler 经 `MCPClients.call_tool` 进入）持 per-server `asyncio.Lock` 装槽、起 `invoke()`、循环 `asyncio.wait(call_task, queue_get)`：调用先到就撤 getter 返回，请求先到就 `_park`（真 `raise_interrupt`，run task 里），行 settled 后把 SDK 形状的 `ElicitResult` set 回 future。
  - **收口规则**：`finally` 里未回答的 outstanding future 一律 `action:"cancel"`（回调永不胜出调用而活）；行 expired/cancelled 对 server 都译作 `cancel`——server 只需要一句"人没答"，差别住在行里给审计读；dispatcher 的 per-call `timeout_s` 天然罩住整段人等待（工具调用就是被计时的单元；刻意不开 self_bounded——T8 那条豁免属于自己握有耐久期限的等待）。
  - **拍平即消毒**：`elicit_prompt` 把远端 schema 读成 bounded 文档（message 1024、字段 16、选项 32、名字 64；**typed-array 的 options 住在 `items` 里**——spec 把它放那里，读错层就全体 opaque；非 http(s) 的 url、认不出的 mode/shape ⇒ `ErrorData`，**不出空卡**——空卡的 accept 按钮等于替用户签字）。opaque 字段保留可见但拒绝 accept（required 且 opaque ⇒ 卡片明说只能 decline）。
  - **resolve 侧与 §7 同步改口**：`ElicitationAnswer{action, content?}` 先过形状再过**行上存的 prompt**（required/未知键/类型/枚举/数值边界；`isinstance(True, int)` 老坑按 bool-first 挡；URL 带 content 400）；带 `scope` 一律 400（与 question 同判）。`answers.py` 的第四类接上，`_UNIMPLEMENTED` 清空但机制留着（下一类仍会被点名）；旧的两处"elicitation＝未接门"钉桩按新契约重钉——questions 套件改为"harness 没接该缆线 ⇒ 具名拒绝 reason"、真 app hitl e2e 改为"已路由：坏 body 与不可读 prompt 各 400、好 accept 200 recorded"（存量 prompt 不可读的行以 400 收口，不让 500 冒头）。
  - **capability 的两半**：注册 elicitation 回调即让 SDK 在握手里宣告该能力（不宣告则守规矩的 server 压根不问）；sampling 反向——**留 SDK 默认**：不宣告、来了就 `INVALID_REQUEST "Sampling not supported"`。fixture 的 `sample` 工具把这句 refusal 原样带进 tool 结果，e2e 断言的是"错误是一句话，不是沉默"。
  - **前端**：`interrupts.ts` 新增 `elicitation` 卡片（form/url 两态逐字段窄化，认不出 ⇒ 无按钮的 unreadable，沿用 T8.5 纪律）+ `elicitationBody`（accept 才带 content，别的动作什么都不带）；`ApprovalCard.tsx` 的 `ElicitationBody`：enum→select、typed-array→复选组、number/integer 边沿**发送前**把关（提交后吃 400 是坏产品）、URL 模式渲染带 `rel="noreferrer"` 的外链、server 消息按纯文本渲染（测试里那个 `<b>` 活着到 HTML 转义即证据）。

- **验证**：`test_mcp_elicitation.py` **13 例**（真 sqlite + 真 `InterruptService`：form 往返、decline、URL 无 content、七种坏 answer 逐条 400 且行仍 pending、跨 principal 404、replay 幂等、无槽回调 ErrorData 且零行、不可拍平请求不出卡、drive 取消收口、per-server 锁串行、拍平 bounds、sampling 默认文案在场）+ `test_mcp_elicitation_e2e.py` **4 例**（真子进程两段式：先批 network-kind 调用再答表单 → `picked:green`；visit URL 态（带 content 在 HTTP 面真 400）；sample 无 elicitation 卡且结果含 "Sampling not supported"；decline → `action:decline`）；web +8 用例（三态解析 + 四态渲染，含 unreadable 无按钮），`make web-check` 全链绿（vitest **331**）；全仓 hermetic 除 §1 记账的三例预存在失败外全绿；`make lint`（ruff check/format、全项目 pyright **0 error**）；config-check 0 error；gen-ts **无漂移 550 行**——elicitation 的 prompt/response 走 `Interrupt.prompt: dict` 的既有窄化通道，本片**没有**新增 WIRE 模型（"新 kind 不必新线型"是 §6/§7 当年留 dict 的兑现）。

- **交下去的账**：
  - **T11.5**：status 面把 parked elicitation 数并进去（"连接活着但慢着"的信号）；`docs/mcp.md` 必须写两条代价——**同一 server 的调用串行** 与 **elicitation 的人等待计入工具调用超时**——外加 sampling 是既定不做；§7 行的 elicitation 语义已改口，端点文档与之对齐。
  - **并发升级路径**（若将来嫌 per-server 锁太粗）：现代 era 把输入请求嵌在 `call_tool` 返回值里（调用方 task 驱动，关联免费）——但那是 server 侧的选择；等生态迁移再连同 mode 决定一起重开。
  - **重启语义**（写明而非暗示）：回调 future 是进程记忆；进程死回调随会话一同死，boot sweep 把行过期；resume 重派调用、server 重新问——与权限等待的重启姿态一致。

### M11 T11.3：MCP 工具桥接 —— 名字是权限语法，注解是证词不是钥匙

- **任务要求**：§9 T11.3 行——`mcp/bridge.py`：`mcp__<server>__<tool>` 注册、schema 透传、结果（text/image/resource）归一化 + 截断/spill、错误→`TOOL_CALL_FAILED`、annotations(`readOnlyHint`/`destructiveHint`)→默认权限（不自动放行）。验收：模型调用 MCP 工具拿到结果；destructive 默认询问。

- **实现口径**：
  - **注册面**：`build_mcp_specs(manager, snapshot)` 对**该代际 enabled × 当下 connected** 的交集逐个建 `ToolSpec.external`（schema 经 `check_external_schema` 原样透传，`ToolSpec.__post_init__` 就是它的门）。名字是产品面：sanitize（`[^A-Za-z0-9_-]`→`_`）、>64 或消毒后碰撞**drop + warning finding 点名 raw 名**——静默改名会把歧义焊进权限语法（规则匹配的就是这个名字），静默丢能力更是红线。handler 闭包按**原始** tool 名发起调用：注册身份消毒、寻址地址不消毒，一个事实一个方向。
  - **权限矩阵（本片真正的裁决）**：server 的注解是它对自己的证词（§8.5：输入不是承诺），`requires_approval` 才是运维批过的位。destructiveHint⇒`kind=write, destructive=True`（default/acceptEdits 处处 ask，plan 走 floor deny）；readOnlyHint⇒`kind=read` 但 `read_only=True` **仅当** `requires_approval:false`——豁免 server 的干净读才吃 attribute-default 的自动 allow，未豁免 server 的读照样 ask（"不自动放行"）；无 hint/自相矛盾⇒`kind=network`（destructive 读优先，矛盾留 finding）。注解从不压过显式规则（rules 层在上），`permission_target=None` ⇒ `mcp__srv__tool`/`mcp__srv__*` 规则原样可用（M7 语法早已备好）。
  - **结果归一化住桥接层**：dispatcher 只对**摊平文本**做 truncate/spill（`as_text()` 会把 parts 打回 `[type]` 占位），所以 text/image/audio/resource/structured 的语义归一在桥接做一次：文本拼接；image/audio 变具名定量占位（base64 永不进 context——像素进模型是 ADR-016 的用户上传通道，MCP 结果刻意不进）；文本资源内联、blob 定量省略；`structuredContent` 只在没有 text 块时 JSON 序列化（两个读者一份事实，不做双份报告）；空结果明说"没有内容"。`isError` ⇒ `ToolResult(ok=False)` + `mcp_is_error` 元数据，dispatcher 记 `failed/handler_error`——**没有发明新失败码**（CODE_PRODUCERS 表因此一字未动）。
  - **接入面**：`ToolRegistries` 的缓存键从 `version` 改为 `(version, mcp.epoch)`——epoch 是 `MCPClients` 的目录变更计数（connect/degrade/spawn/stop 各自 bump，T11.2 片就留了注释位）；目录变了 **未来** run 得到新 registry，在世 run 继续持有出生的那本（invariant #6 的 registry 半边）。`app.agent` 经结构协议 `McpSpecSource` 认识桥、不 import `app.mcp`（sandbox/questions 同族的"seam 声明在消费者侧"纪律）；`MCPToolBridge` 把 epoch 与 specs 捆成一个对象，防"键与目录不同源"。`main.py` 把 manager 接进 registries 构造，reconcile 换 plan ⇒ epoch 变 ⇒ 自动换代。
  - **SDK 2.x 的两个坑，各自钉死**：① `Tool`/`CallToolResult`/`ToolAnnotations` 的 **Python 属性是 snake_case**（`input_schema`/`is_error`/`read_only_hint`），用 alias 去 getattr 会静默落回默认值——注解全盲、schema 全空还不报错；测试与实现同用 snake 读法，注释写明来历。② server 侧崩溃（裸异常）被 SDK 包成协议错误、**文本留服务器侧**，只有 `ToolError` 走 isError 通道把话带到客户端——fixture 的 `fail` 工具因此显式 raise `ToolError`，e2e 断言"服务器的话到了模型眼前"。
  - **§8.5 包裹白送**：MCP 工具不在 `INSTRUCTION_RESULT_TOOLS` 名单里，结果进历史自动被 `<untrusted source="mcp__demo__echo">` 包裹——e2e 逐字节钉住（start/end/attrs 与 read_file 同一形状），桥接层零额外代码。

- **验证**：`test_mcp_bridge.py` **14 例**（名字边界/碰撞 keep-first/矩阵两态/坏 schema 只丢单工具/归一化五块/structured 仅在无 text 时/断连与异常文本长度有界/`(version, epoch)` 缓存键的三态：同键复用、bump 重建、在世对象不变）+ `test_mcp_bridge_e2e.py` **4 例**（真 config 树 + 真 stdio 子进程 + 真审批回路：豁免 server 的干净读直接 completed 且行 `namespace=mcp, kind=read, permission_effect=allow`、catalog 含三把工具、第二轮请求里结果被 §8.5 包裹逐字节；destructive 在未豁免调用下 park→resolve once→`wiped:inbox.csv` 落帧、行 `permission_effect=ask, grant_scope=once`；`requires_approval:true` 的 server 连干净读也 park（卡片 `prompt.tool` 点名 namespaced 名）再放行；`fail` 工具 `isError`→`tool_call.failed code=handler_error preview 含服务器原话`、run 继续 completed）。全仓 hermetic `make test` 除三例预存在失败（§1 待决账）外全绿；`make lint` 全绿（ruff check/format、全项目 pyright **0 error**）；config-check 0 error；gen-ts **无漂移 550 行**（本片零线改动——工具行走既有 `tool_call.*` 帧与卡片，MCP 不新增事件词汇）。

- **交下去的账**：
  - **T11.4**：elicitation 通道从 `_sdk_client` 的 Client 构造点注入 callback（现在 server 侧 elicitation 会以错误收场——对模型是 `handler_error` 文本，诚实但粗糙）；sampling 同理，且要在桥接文案里指名"unsupported by design"。
  - **T11.5**：`/mcp/status` 并 `manager.findings()` + 桥接 findings 目前只在 registry 日志里——status 端点要能把"注册时被 drop 的工具"讲出来（能力面缩水必须可读）；`report` 审计面同场决策。
  - **并发**：`concurrency_safe=True` 只给豁免 server 的干净读；若实测 MCP 调用成为串行瓶颈，放宽的旋钮是 `mcp.yaml` 的 requires_approval 而不是桥接矩阵。

### M11 T11.2：MCP 连接生命周期 —— owner task、内存目录、协作式停机

- **任务要求**：§9 T11.2 行——`mcp/clients.py`：生命周期（连接、`initialize`、`tools/list`、结果缓存在内存、重连退避、健康状态、lifespan 优雅关闭）；失败 server 降级为 disabled 并写 `ConfigIssue`/report。验收：官方示例 stdio server 连上并列工具；kill 后重连；启动失败不阻塞服务。

- **实现口径**：
  - **SDK 2.3 的高层 `Client` 是生命周期宿主，我们只加三样**：每请求读超时（=条目的 `connect_timeout_s`）、心跳 park（legacy ping）、指数退避（`backoff_base_s` 翻倍至 `backoff_cap_s`，成功即复位）。owner task 一次 attempt = connect→`tools/list`→park→关闭；transport 死亡（ping 失败/EOF）与普通异常走同一条 except 墙，降级为 `DEGRADED` 并继续后台重试。
  - **两条从挂死测试里买来的硬规则**（都写成了代码注释，防止下一次再买一遍）：① 不能用 `asyncio.timeout` 从外面 cancel SDK 的 `__aenter__`——anyio 的清理会被半途掐断，留下孤儿 stdio 子进程；超时预算必须走 session 的 `read_timeout_seconds`，让 `initialize` 从 SDK 自己的异常路径超时（`MCPError: Request 'initialize' timed out`），退出栈完整展开、子进程被 terminate+reap。② `__aexit__` 必须与 `__aenter__` **同任务**——shield 到别的 task 会让 anyio 抛 "exit cancel scope in a different task"，所以停机是协作式：owner loop 盯 `stop` 事件自然走出 finally，`stop()` 只对超过 `close_grace_s` 的钉子户 cancel（并留日志）。
  - **`mode="legacy"` 是决定**：ADR-007/M11 的协议面就是经典生命周期（initialize/tools·list/tools·call/elicitation），`auto` 协商会在握手前插一段不吃我们超时预算的 discover 探测；经典服务器照常应答 legacy 握手。SDK 对 ping 的 deprecation 警告（2026-07-28 起移除）在模块级窄过滤，留 TODO：升级 SDK 时换活锁探针。
  - **目录只在内存**（ADR-007 删了 `mcp_server`/`mcp_tool` 表的兑现处）：`tools(name)` 给 T11.3 的注册、`client(name)` 给调用通道；重启即重连重取，无持久化。
  - **脱敏是构造保证不是过滤**：`MCPServerStatus` 只有 name/health/count/attempts/connected_at 和一段**净化过的**单行错误（`_sanitize_error`：拆 ExceptionGroup 到叶、含 `://` 的整段替换为 "endpoint details omitted"、300 字符封顶）；command/args/env/header **没有字段可放**。`findings()` 把降级与 plan 拒绝写成 warning 级 `ConfigIssue`（source 走 `snapshot.source_for("mcp.yaml")`，path 指名册行）——§12 "失败降级 + report 留痕"的运行时半边。
  - **reload 合同**：`reconcile` 是 `SighupReloader` 的 after-hook（build_runtime 里注册，先于 install，同 sandbox 线的规矩）；按 `MCPServerPlan` 值相等 diff——未变条目会话原样活着（改了 `settings.yaml` 的 SIGHUP 不该掐断所有 MCP 连接，invariant #6 在连接层的形状），变更条目**先停旧再起新**（同名 stdio 不许并跑），删除/关闸即停，被拒的 reload 与被拒的 plan 都保留现状。
  - **lifespan 接线**：`start()` 在 serve 前（每条目首试有界 settle，预算 = connect_timeout + 拆伙余量，坏 roster 最坏拖慢启动一个超时，绝不让启动失败）；`stop()` 排在 reloader `drain()` 之后（在飞的 reload 不会再 fire reconcile 与拆伙赛跑）、`assembler.settle()` 之前。
  - **fixture 是 SDK 自家的 `MCPServer`**（§14 测试面行）：`stdio_server.py` 注册 `echo`/`wipe`（带 readOnly/destructive annotations，T11.3 复用），env 通道收 PID 文件路径（SDK 用最小默认环境起子进程，plan env 是唯一进得去的路，顺带把这条语义钉成了活测试）。

- **验证**：新 `test_mcp_clients.py` **10 例**——三条验收口径全部走**真 SDK + 真子进程**：fixture 连上并列出 2 工具、stop 后子进程被回收（`kill(pid,0)` 轮询，测试里刻意不碰 `waitpid`——子进程归属 loop 的 child watcher）；SIGKILL 子进程后 ≤20s 内出现新 pid 且目录重取（`attempts>=1` 留痕）；`sleep` 假 server 握手超时后 `start()` 有界返回、该条目 DEGRADED、健康兄弟照常 CONNECTED。fake transport 钉时序契约：enter 失败不 exit（配对规则）、ping 死 ⇒ 关旧起新且 attempts+1、退避在成功后复位、plan 拒绝 ⇒ findings 不抛、reconcile 的 keep/replace/add/drop/enable 五形、`ok=False` 与 pre-start 报告不动作、错误文本不含 fixture 的 URL 与 header 值。全仓 hermetic `make test`：除 §1 记在账上的三例预存在失败外全绿；`make lint`（ruff check/format、pyright **0 error**）绿；`make config-check` 0 error；`make gen-ts-check` **无漂移 550 行**（本片零线改动——`/mcp/status` 是 T11.5 的活）。

- **交下去的账**：
  - **T11.3**：桥接读 `manager.tools(name)` 注册 `mcp__<server>__<tool>`、调用走 `manager.client(name)`（`raise_exceptions=False` 默认 ⇒ 工具级失败以 `CallToolResult.is_error` 返回而非异常，dispatcher 的 TOOL_CALL_FAILED 映射在那里做）；条目 DEGRADED 时 `client(name)` 返回 None——"server 暂时缺席"要渲染成诚实的工具错误，不是静默。annotations→默认权限读 fixture 的 `echo`/`wipe` 两把真标签。
  - **T11.4**：`elicitation_callback` 在 `_sdk_client` 的 Client 构造点注入（现在是默认 None——server 侧 elicitation 会以错误收场，本片口径如此）。
  - **T11.5**：status 端点 = `manager.status()` + `manager.findings()` 的 JSON 化（脱敏已由形状保证，端点只需不复述 command）；`report` 审计面要不要并 mcp 段届时一并定。
  - **升级 SDK 时**：ping 探针与 `mode="legacy"` 是一对耦合决定（TODO 注已在），动前先读 `_probe.negotiate_auto` 的新语义。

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
