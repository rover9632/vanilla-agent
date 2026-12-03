# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M7）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M6）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M7）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。

- **2026-12-03 r3.52**：`app/permissions/` 落地 pattern 语法与匹配器：`deny > ask > allow` 效果优先、复合目标（bash 链/`move_file` 两侧）候选拆分、坏语法装载期拒绝；§13.2 遗留的两处 `default_mode` 双写已收口——settings.yaml 只留 `allowed_modes`，默认值单一真相归 permissions.yaml）。

- **2026-12-03 r3.53**：`app/permissions/modes.py` 落地模式合成：policy 闸 → 规则并集（operator ∪ `mode_presets[mode]`，preset 用合成 provenance 标签）→ plan 地板（副作用 kind 无条件 deny）→ bypass 降级（deny 仍硬）→ 属性表；`write_file`/`edit_file` 重归因 `destructive=False`（destructive 从此 = 毁数据），acceptEdits 的"编辑预批"界线改为纯属性表达。见 §2 T7.2 行。

- **2026-12-03 r3.54**：`app/permissions/engine.py` 落地并**接进生产**——`PermissionEngine` 实现 dispatcher 的 `ToolGate`，每条 run 由快照+线程模式构造注入；`GateDecision.effect` 加 `ask`（M8 前终局拒绝，行 `denied` + `permission_effect='ask'`，不加新线格式码）；loader 新增 permissions 文档的 `yaml.compose` 行号定位 → `Origin.line` → `rule_source` 真 `file:line`（无行号来源退 `#index`）；`PermissionResult` 落 types.py（frozen dataclass，suggested_* 恒 None 待 T7.4/T7.5）。见 §2 T7.3 行。

- **2026-12-03 r3.55**：`app/permissions/grants.py` 落地进程内 session grant 并接进 gate：key = `(user, thread, pattern)` 且**快照代次进 key**（无 TTL 计时器、无 reload 钩子），命中只降级 `ask`——deny 与 plan 地板不可翻越；`PermissionResult` 新增 `grant_pattern`（§4 字段集的一处成文偏离），`Runtime` 持一份 store 但**写入口仍为 0**（唯一写入者是 T8.2 的 resolve）。见 §2 T7.4 行。

- **2026-12-03 r3.56**：**T7.5 决定不做**。`PermissionResult.suggested_rule_yaml` 删字段——系统不再渲染“可粘贴的 YAML 建议片段”；状态标记新增 `➖ 决定不做`。（本行原写“替代路径 = `grant_pattern` + `rule_source`”，该说法已被 r3.57 纠正：那两个是运维/审计证据，不是给用户的出路。）连带改写 ADR-009、§9 T7.3/T7.5/T8.2/T8.5 行、§14 范围外清单、§13-D6、`config/README.md`、`config/permissions.yaml` 注释，以及 `docs/architecture.md` 三处（**其中 §8 不变量与 §9 合成序此前停在 T7.3 口径**：缺 grant 层、“内存 TTL 表” 措辞与 §13-D4 不符，一并补齐）。见 §2 决定记录。

- **2026-12-03 r3.57**：**受众规则明确（§13-D6 重写）**——① **受众边界只挡配置身份**——`rule_source` 的 `file:line`/`#index` 标签、配置文件名、schema 与 YAML 形状不进 prompt_json、不进事件、不进模型可读 tool result；而规则 `note` 与 `grant_pattern` 是**解释通道**，明确要显示给用户并回灌给模型（note 从此按对外文案写，内部信息写 YAML 注释）；② 用户侧只有 `once` / `session` / 拒绝三种结局，**既无 `always`，也没有任何“替代方案”的指向**（改配置是产品外的运维动作）。核出一条 **T7.3 起就存在的活漏**：`app/tools/dispatcher.py` 把 `GateDecision.reason` 原样拼进 tool result content，而 reason 句式内嵌 `file:line` + pattern + `note` 原文 ⇒ 每条 deny/ask 都把配置出处与运维注记喂进了模型上下文。列本身干净（无端点/事件读、TS 无字段）。据此**新增 T7.6（reason 去标识符）**，§9 分母 81→82（与 T7.5 取消相抵）。

- **2026-12-03 r3.58**：**T7.6 ✅，M7 收官**。`_reason`/`_grant_reason` 的句式去掉**配置身份**（`config/permissions.yaml`、`file:line`、`source#index`），保留机制名 + 规则 `note` + pattern（§13-D6 的解释通道）；`PermissionResult.rule` → `GateDecision.rule_source` → `tool_call` 列的指针链一字未动。附带把出厂两条运维自述口吻的 note 改成对外文案（行数不变，规则行号未移）。§9 计数 49/82，下一项 T8.1。见 §2 T7.6 行。

- **当前状态（2026-12-03，M7 收官）**：**T7.1-T7.4 ✅**、**T7.5 ➖ 取消（§13-D6）**、**T7.6 ✅**。下一项 **T8.1**（`hitl/`：`interrupt` 表 + `raise_interrupt` + resolve + timeout→expired）。

## 2. 已完成 TODO 的实现与验证记录（M7）

### M7 T7.1：权限规则语法 + 匹配器 + `default_mode` 双写收口

- **任务要求**：`permissions/types.py` + `rules.py` —— pattern grammar（`ToolName`、`ToolName(prefix*)`、`mcp__srv__*`）、匹配器、**deny > ask > allow**（效果优先，不看特异性）。验收：表驱动单测（通配、命名空间、无前缀全匹配、冲突效果）。附带关闭 §13.2 移交的两处 `default_mode` 双写（plan.md 头部原话；progress-history T4.3 行的"已知未决"）。

- **范围决定（开工前用户选定，三问）**：① **principal 通配首尾各一档**——至多一个 `*`、只能锚在开头（后缀匹配，`write_file(*.env)`、`http_fetch(*.example.com)`）或结尾（前缀匹配，`bash(git *)`）；中间星/多星/裸 `*` 拒绝。设计评审曾建议严格照计划原文只做尾通配（理由：`http_fetch` 规则后缀与 `tools.yaml` allowlist 的 `*.` 含-apex 语义会成为两套域名语法）——裁定为**保留后缀档**（按域/按扩展名收口是防护性规则的真实形状），代价以**成文**偿付：`config/README.md` 与 `docs/sandbox.md` §6 明确写出两套语法的 apex 差异，不收敛、不装作一样。② **候选目标拆分进匹配器**——bash 命令按 `;`/`&&`/`||`/`|`/换行朴素拆分（不管引号，误拦方向安全），`move_file` 的 `"src -> dst"` 拆两侧；deny/ask 任一候选命中即生效、allow 必须全部命中。不做的话缺省的 `deny bash(rm -rf *)` 挡不住 `echo hi; rm -rf /`，验收形同虚设。③ **删 settings.yaml 侧 `default_mode`**——该字段没有任何运行时消费者（核过 `app/**` 全部读点），留着只会与 permissions.yaml 的真默认值迟早分叉；等值校验方案（两字段都留）被否：为死字段加检查是第三件要维护的真相。

- **实现口径**：
  - **分层**：`rules.py` 是 **stdlib-only 叶子**（AST 守卫钉住不 import `app.*`/pydantic），因此 `app.config.schema` 可以在 `PermissionRule.pattern` 上挂 `field_validator` 调 `parse_pattern`——语法坏 = **每条装载路径**（bootstrap/reload/config-check/测试构造）拒整份文件，typo 的 deny 不许"生效但什么都不拦"。`types.py` 反过来 import config 词汇（`PermissionEffect`/`PermissionRule`/`Origin`），无环。叶子内 `MCP_TOOL_PREFIX`/工具名字符表是**重述**（守卫用例把它和 `app.agent.model` 的单一真相钉在一起，含 `{"bash","move_file"}` ∈ `BUILTIN_TOOL_NAMES`——拆分键一旦被改名就变静默死代码）。
  - **名字段的 `*` 只许 MCP 两形态**（`mcp__*`、`mcp__<slug>__*`，server 段按 SlugStr 校验）：`bash*` 会让授权面随未来新增工具**自己长大**，这条比计划原文的枚举更严是有意的；`mcp__srv__*` 的字面量含 `__`，不误伤 `mcp__srv2__x`。principal 取**首 `(` 到末 `)`**、无转义字符——`bash(echo $(date))` 是特性，principal 以 `)` 结尾的形状与 typo 不可分辨是接受并成文的代价。大小写敏感、无 unicode 折叠、无 NFC、`*` = 纯 startswith/endswith——匹配器不是正则引擎，可评审优先于表达力。
  - **效果语义进"命中判定"而非"裁决"**：`rule_matches` 里 allow 需全候选、deny/ask 任一候选——"这条规则开火了吗"必须先逐条回答，才能在裁决层只比较效果（`resolve_winner`：deny > ask > allow，特异性/书写顺序/来源全不参与）。同效果多命中时**作者序首条**是报告对象（`winner_ref`），全部命中随 `RuleEvaluation.matches` 留存给 T7.3 的 reason 文本。
  - **§4 草图的三处成文偏离**（都记在 `types.py` docstring）：`Decision` 复用 `PermissionEffect`（同一值集不造平行词表，T6.1 先例）；`PermissionResult` 不在本片定义（mode 归 T7.2、reason/rule_source 展示归 T7.3、suggested_* 归 T7.5——造无生产者的字段是空转），本片落它的原料 `PermissionRuleRef{source#index}` + `RuleEvaluation`；`rule_source` 的 `file:line` 形态与 `Origin(source,index)` 的现实（`#index`）不合，行号映射是 loader 关注点，**留给 T7.3 定夺**。
  - **`default_mode` 收口的连带面**：`PermissionsDefaults` 删字段与自校验（settings.yaml 的 `permissions:` 块现在只有 `allowed_modes`，`extra="forbid"` 让旧字段拼法成**硬错误**而非静默忽略——残留的"第二个默认值"必须可见）；跨文件检查保持原样（permissions.yaml default ∈ settings allowed_modes，`snapshot.validate()` 未动）；`permissions.yaml` 侧的 `_bypass_policy` 现在守的是唯一的 default_mode。fixture 树 `valid-full` 此前**故意**在两文件写不同默认值（正是病灶的写照），随字段删除一并清掉。
  - **config-check 的引用完整性升级为语法感知**：`_walk_rules` 不再"见 `*` 就跳过"，改用 `parse_pattern` 的结果——`mcp__*` 查"有没有命名空间可 wild"（零 server → error）、`mcp__<srv>__*`/精确名走既有 `_check_tool_reference`；rules 仍是 guard 不是 grant（`must_be_enabled=False` 姿态不变）。裸 `*` 今天被容忍的状态随本片**翻转**为装载错误（测试树按此拆分：语法拒绝 ≠ 引用未命中）。

- **验证**：`tests/unit/test_permissions_rules.py` **120 例** + `test_permissions_types.py` **9 例**，`app/permissions/**` 两模块 **100% 语句覆盖**（补了一条 `read_file)` 用例封上"有 `)` 无 `(`"分支后到顶）。计划验收四条各有专表：通配（前缀/后缀/中间拒绝/多星拒绝/空格入前缀/`secrets*` 过匹配成文）、命名空间（`mcp__*`、`mcp__srv__*`、`mcp__srv2__x` 不误伤、server 段 slug 校验）、无前缀全匹配（bare-name 规则对零候选调用仍命中、principal 规则对 target-less 调用永不命中）、冲突效果（`allow bash(rm -rf keep*)` vs `deny bash(rm *)` 同目标 → deny，且**倒序书写结果不变**）。链式绕过与 move 两侧各钉正反两向（`allow bash(git *)` 不放行 `git log && rm -rf /`）。守卫：rules.py 无 app/pydantic import 的 AST 用例 + 重述常量与 `app.agent.model`/`BUILTIN_TOOL_SPECS` 的一致性用例。装载侧：schema 薄参数表钉坏 pattern 报在 `pattern` 路径（config-check 的 belt 分支有直达用例：只 monkeypatch check 命名空间里的 `parse_pattern` 抛语法错——schema 侧仍用真函数，合法树照常装载并进引用面——断言坏 pattern 被**报告成 finding 而非炸掉 config-check**，且还原补丁后同一棵树 0 finding）；`test_config_check.py` 的旧"容忍 `*`"用例拆成语法拒绝/引用完整性/mcp-namespace 三个；`test_shipped_config.py` 补出厂三规则 parse + 形状各异断言。收口波及面逐处修罄（settings.yaml、valid-full fixture、schema 字段白名单、loader/snapshot/agent_context 各测试树）。全仓 hermetic `make test` **2156 passed**（+129）；`make lint` 全绿（ruff check/format、pyright 0 error、config-check **0 error**、gen-ts 无漂移——本片不动线格式模型）；`app/tools/**` 仍零 import `app.permissions`（既有守卫未动，接线在 T7.3）。

- **交下去的账**：
  - **T7.2**：`mode_presets` 里的规则**没有** Origin（merge 只为 `rules` 打 provenance）——preset 合成默认决策时要么补 stamping、要么报告形态另说；`policy.disallow_bypass` 对 snapshot 内 bypass 请求的拒绝也在那一片；RuleEvaluation `winner=None` 的分支就是 mode 合成的入口。
  - **T7.3**：`engine.py` 实现 `ToolGate` 时把 `GateDecision.effect` 加 `ask`（`tool_call` 行停 `pending` 的机制 T6.2 已留）；`PermissionResult` 从 `RuleEvaluation` 组装；`rule_source` 的 `file:line` vs `source#index` 形态在那片定夺；evaluate_rules 目前每调用重 parse pattern（规则量级下无妨），要缓存按快照代际、不许在 frozen 值对象上开可变侧信道。
  - **T7.4**：session grant 的 key 用 pattern 原文（`RuleMatch.pattern` 已带着走）。
  - **T12.5**：插件 registrar 若用代码构造 `PermissionRule`，新 field_validator 会在**构造期**抛 `ValidationError`——收集进 issues 再报，不许让坏 pattern 炸穿注册路径。
  - **非目标（成文防复爬）**：bash 拆分不做 quote-aware（做了就是半个 shell；执行边界是沙箱不是匹配器）；`http_fetch` 规则后缀不含 apex 与 allowlist 含 apex 的差异不收敛。

### M7 T7.2：mode preset × 工具属性合成缺省决策

- **任务要求**：`permissions/modes.py` —— `default/plan/acceptEdits/bypass` preset 与 tool 属性合成默认决策；`policy.disallow_bypass` 生效；plan 模式下写类工具强制 deny。验收：单测 mode × tool-kind 决策矩阵；disallow_bypass 时 snapshot 里的 bypass 请求被拒。

- **范围决定（开工前用户选定，四问）**：① **acceptEdits 的"编辑预批 vs 删除移动仍 ask"用改工具属性表达**——`write_file`/`edit_file` 重归因 `destructive=False`（kind 仍 write），`delete_file`/`move_file` 保持 True；模式表从此纯属性驱动（`kind==write ∧ ¬destructive → allow`），不引内置工具名表。可行性核过：`destructive` 此前零运行时消费者（`tool_call` 行只存 `kind`、capabilities 用 `read_only`），语义从此收窄为"毁数据"。备选（内置名单 `{"write_file","edit_file"}`）被否：名字表是比属性更脆的耦合。② **bypass 下 operator deny 仍硬**——deny 是操作员的"永不"（出厂注释原话），bypass 只取消"问"，不撤销"不"；ask 规则降级 allow，但无规则/降级的答案记 `layer=bypass`、命中 allow 规则的仍记 `layer=rule`+ref（审计不洗白 reviewed 规则的出处）。③ **plan 地板压过 allow 规则**（"强制"的字面义：用户选的只读姿态不许被运维宽规则偷偷打破）。④ **地板判定基准 = 副作用 kind（`write`/`exec`/`network`）而非"非 read_only"**——设计走查发现 read_only 基准会把未来的 `exit_plan_mode`（meta，非 read_only）在它自己的模式里焊死退出门；且计划原文"写类工具"与 MODE_NOTES 列举（"write files, run commands…, or fetch"）本就对应三个副作用 kind，当前十工具下两版行为重合。plan 属性表配套：meta/interactive → allow（不动 workspace）、agent → deny（plan 不委托；T10.3 接管子 run mode 继承后重估）。

- **实现口径**：
  - **合成序即代码序**（`decide()`，模块 docstring 载全表）：输入卫生（kind ∉ 词表、read_only∧destructive 矛盾原语 → raise， modes.py 不收脏输入）→ **1** bypass×disallow_bypass → `ModePolicyError`（引擎端第三道闸：validate()/allowed_modes/_resolve_mode 已各自拦过，本 raise 是"策略说不"必须在被问到的地方也为真）→ **2** 规则并集 `evaluate_rules(rules ++ presets[mode], origins ++ 合成 preset refs)`（扁平一次裁决，operator 在前 → 同效果双命中时 `winner_ref` 归 operator）→ **3** winner==deny → deny（每模式都硬，且**先于地板报告**——deny 规则命中时报规则出处比报地板更有信息量）→ **4** plan×副作用 kind → deny(plan-floor) → **5** bypass → allow（bypass/或保留 allow 规则 layer）→ **6** 规则 winner → **7** 属性表。
  - **`ModeOutcome{effect, layer, ref, evaluation}`**：`layer ∈ {"rule","plan-floor","bypass","attribute-default"}` 是决策的"谁说的"；`evaluation` 全程随身带——floor/降级不许蒸发规则出处（T7.3 的 reason 要能写"plan 拒了这个写，你的 allow 规则 `…#2` 也命中了"）。不变量 `ref is not None ⟺ layer=="rule"` 在 `__post_init__` 强制（两种违反各有用例）：审计不许指向决策层没有的规则。
  - **preset provenance 合成标签**：`ConfigSnapshot.rule_origins` 只对齐 `permissions.rules`（T7.1 交下的账），`mode_presets[mode]` 的条目由 `preset_source_label()` 打 `"<file>:mode_presets[<mode>]"` 源 + 列表内 index——与 operator 的 `"file#i"` 命名空间天然不撞，格式本身是测试常量。merge 层真 stamping 仍欠（见交账）。
  - **modes.py 不 import `app.tools`**（AST 守卫）：kind 以 str 传入、词表重述 + 守卫用例钉 == `ToolKind` 值集（rules.py 的 `MCP_TOOL_PREFIX` 先例）；T7.3 engine 做 `ToolSpec`→原语适配。
  - **两处"比 prompt 严/松"成文并钉死**（防将来被当 bug 修）：plan 连 `bash(ls)` 也拒（地板读 kind 不读命令内容——MODE_NOTES 说"commands with side effects"，匹配器无从知道，用户自选模式内从严是安全方向）；acceptEdits 的"pre-approved"只描述无规则缺省（operator ask 规则 > 模式属性表）。
  - **重归因的波及面核完**：`test_tools_fs.py` 属性 pin 拆三组（readers/edits/destroyers，另加"未分类写工具即红"的哨兵）；`config/tools.yaml` 注释里"声明了 destructive=True 所以默认 ask"的依据改为 `read_only=false`；capabilities（`requires_approval=not read_only`）与 dispatcher 审计列不受影响；`progress-history.md:912`（T6.5 "四写全 destructive"）是冻结记录，不改写——重归因叙述只进本条目。

- **验证**：`tests/unit/test_permissions_modes.py` **64 例**——A 矩阵 **4 mode × 10 真实 builtin 属性形状 = 40 格**全断 `(effect, layer)`（属性形状镜像 `BUILTIN_TOOL_SPECS`，另有对账用例防 SHAPES 漂移）；B 规则交互 8 例（deny×allow 冲突、plan 读工具照常合成 ask/allow、floor-over-allow 且 `evaluation.matches` 保留被压的 allow、deny 规则先于 floor 报告、acceptEdits promise-vs-rule、bypass 三态 deny/ask-降级/allow-出处）；C preset 并集 3 例（operator 优先、preset-only 的 `mode_presets[plan]#0` 标签、跨 mode 不漏）+ 标签格式常量；D bypass 拒绝 2 例（直构 policy + `PermissionsConfig.model_validate` 快照形状；snapshot 入口拒绝已由 context 测试覆盖、注明不重复）；E 守卫（AST 不 import app.tools、kind 词表 == `ToolKind`、未知 kind/矛盾原语 raise、`ref⟺layer` 双向）。`app/permissions/**` 四模块 **100% 语句覆盖**（rules 120 + types 44 + modes 56 全绿）。全仓 hermetic `make test` **2222 passed**（+64）；`make lint` 全绿（ruff、pyright 0 error、config-check 0 error、gen-ts 无漂移——本片不动线格式模型）。

- **交下去的账**：
  - **T7.3**：engine 做 `ToolSpec`→原语适配并调 `decide()`；`PermissionResult` 从 `ModeOutcome` 组装（`reason` 要引 `layer` + 被压规则证据）；`GateDecision.effect` 加 `ask`；dispatcher 接线时注意 `decide` 的两类 raise（`ModePolicyError`/脏原语）都属"引擎坏了"——走 fail-closed 分支，不许转成 allow。
  - **merge 层 preset Origin stamping**：modes.py 的合成标签是 interim——若将来 local overlay 替换 permissions.yaml，preset 标签的 base source 要随 `source_for()` 指回真正生效文档（现在由调用方传 `presets_source`，接 engine 时从 snapshot 取）。
  - **M8**：plan 模式 meta/interactive 的 allow 复核（`ask_user`/`todo_write` 真落地时）；**T10.3**：plan 对 `task`(agent kind) 的 deny 在子 run mode 继承落地后重估。
  - **非目标（成文）**：本片不做 grants（T7.4）、不做 gate 接线（T7.3）；`_PLAN_OK_KINDS`/`_PLAN_FLOOR_KINDS` 是 modes.py 内的模块常量，不外露为配置面。

### M7 T7.3：PermissionEngine 落地并接进生产 + rule_source 真行号

- **任务要求**：`permissions/engine.py`——以 snapshot.rules 为唯一规则源；`PermissionResult` 带 `rule_source(file:line)` + `reason` + `suggested_rule_yaml`；结果写进 `tool_call`。验收：集成 allow/ask/deny 三路径；用户隔离（同一规则对所有用户一致、跨 thread 不串）。

- **范围决定（开工前用户选定，两问）**：① **本片就把引擎接进生产 run 路径**（不等 T8.2）。接受的后果：default 模式下 `bash`/`http_fetch` 每次命中 ask，而 M8 审批通道未开——ask 按**终局拒绝**处理，`bash` 因此在生产暂不可用（write 工具本就 `enabled:false`，http_fetch 无 allowlist 也调不通，净影响面只有 bash）。取向是 fail-closed："先落闸再开门"，而不是留 gate=None 让出厂 deny 规则继续形同虚设（此前 `permission_effect` 恒 NULL = "没人查过"）。② **`rule_source` 做真 `file:line`**——给 loader 加一道 `yaml.compose` 行号定位，`Origin` 加可选 `line`，ref 标签优先 `file:line`、无行号来源（插件贡献、`mode_presets`、手工 Origin）退 `#index`。行号先例已在 loader 里（duplicate-key / YAML 报错都用 `source:line`）。放弃的方案：只在计划里把 `file:line` 记为偏离、维持 `#index`——但 §6 列注释、`GateDecision` docstring 的例子、`rule_source` 的运维用途（"点卡片跳到配置文件那一行"）都在指向真行号，退让会让三处文档各自改写。

- **实现口径**：
  - **行号管道**（loader→merge→snapshot→types，四段各改一处）：`compose_permission_rule_lines(text)` 用 `yaml.compose_all`（**只建节点、不跑构造器**，所以 `_ConfigLoader` 的 dup-key 检查在此不触发，`compose` 永不因内容抛错）取根 mapping 的 `rules` 序列，逐项 `start_mark.line + 1`；`${env:}` 展开不移动行号，故 marks 对**展开前**原文有效。`_ingest_document` 返回值加第 4 元 `marks`（仅 PermissionsConfig 且校验通过才算，其余路径 None）；`LoadedConfig`/`OverlayBundle` 各带 `permission_marks`；`assemble_snapshot` **winner-aware** 取（`permissions.local.yaml` 胜出时用它的 marks，与"取它作模型"同一逻辑，否则 base 的）；`merge_contributions(permission_marks=…)` 按 index 对位打进 `Origin(source,index,line)`，越界/缺省 → `line=None`。`Origin`/`PermissionRuleRef` 的 `label` 从此两形态。
  - **engine 是 dispatcher 接缝的实现者，不是新调用方**：`PermissionEngine(snapshot, mode)` 结构化满足 `ToolGate`（dispatcher 的 `_decide` 在 args 校验后、handler 前 await 它）。`evaluate(ctx, spec, args)` 是同步纯核——`spec.target_for(args)` 取目标（异常上抛，T6.1 的"不许为 bug 编造权限判定"经此继承）、`modes.decide(...)` 合成、组 `PermissionResult`；`async decide()` 只是 `project(evaluate(...))` 的异步壳（await 为 T8.2 在这里 Future 等待预留，接缝形状不变、只换 body）。**`ctx` 收下但一字不读**（`del ctx`）：用户隔离是构造性事实而非测试结论，测试仍用两个不同 principal 的 ctx 逼出这条（frozen dataclass 逐字段相等 + 两次 `decide` 的 GateDecision 相等）。
  - **ask 的落库语义复用 denied，不新增码**：行 `status="denied"`、`started_at` 恒 NULL（从不 `mark_running`，与 deny 同）、outcome `status/code = "denied"`；ask 与 deny 的**区分住在 `permission_effect` 列**（`0001_init.sql` 的 CHECK 早已允许 `'ask'`，零迁移）。刻意不加第 21 个 `ToolFailure` 码：模型的下一步动作（改approach / 问用户）对 deny 和"无法审批的 ask"是同一个，为一句文案去动线格式码、TS 类型和前端徽章不值得；"M8 前无通道"这句话属于 dispatcher 的 content 文案（`needs user approval … not wired yet (M8)`），**不进 engine 的 reason**（reason 保持部署无关，T8.2 原样复用引擎）。不用 `pending` 驻留：被调度的调用必须到终态，否则在没有 interrupt owner 的情况下会一直挂到下次开机 reclaim。
  - **三类 raise 一律 fail-closed**（`ModePolicyError`、脏原语、`target_for` 异常）：穿透到 dispatcher 的 `gate_error` 分支（`status=failed`），**不写** permission 列——"检查坏了"既不是 allow 也不是 deny，写任何 `permission_effect` 都是让审计说谎；error_message 指名异常类型。这是 T6.2 既有分支，本片只是第一次让真引擎去触发它。
  - **`PermissionResult` 落 types.py 为 frozen dataclass**（非 §4 草图的 BaseModel——无序列化消费者，本包一致用 dataclass）；`suggested_grant`/`suggested_rule_yaml` 字段就位但恒 None（生产者 T7.4/T7.5）——与 T7.1"不造无生产者字段"的口径有一处**受控松动**：这两个是计划行点名 + §4 契约 + T8.2 审批卡要一次读全的形状，故以"契约字段 + 文档化 None + 各自 TODO"落地，而非让 T8.2 的 diff 现场加字段打断接缝。
  - **接线注入用 `gate_factory(snapshot, mode) → ToolGate|None`**（`RunAssembler.__init__`，默认 None → 构造引擎）：main.py 不动；需要观察无 gate 语义（或替换脚本 gate）的测试传 factory，不改生产行为。submit 里 `_runner_tools` 多收一个 `mode` 参数——已解析模式在 `builder.params.permission_mode` 手里（`_context` 先于 `_runner_tools`），gate 与 prompt 的 mode 句子同源，不可能各说一边。
  - **reason 逐层成句**（一 layer 一句，测试钉死）：rule 层引 `pattern` + 可选 `note` + 标签（审批卡要显示"哪条线说了不"）；plan 地板 / bypass / 属性表各说机制名，绝不把"没有规则拦"伪装成"有规则拦"。
  - **两处 e2e 翻转即验收**：`test_a_read_file...` 的 `permission_effect is None` → `'allow'` + `rule_source == _shipped_rule_label("read_file")`（helper 现扫出厂文件派生行号，**不硬编码 22**——改注释移动规则时断言随文件走）；泊位测试 `test_a_refused_call...` 改真断言（`rm -rf` → deny + deny 规则行标签；`git status` → denied/**ask** + ask 规则行标签）。原"沙箱缺失→bash 报 sandbox_unavailable"的 e2e 改题 `test_the_gate_answers_before_the_sandbox...`——**顺序本身成了被测事实**：bash 现在被闸拒在 handler 之前，`sandbox_unavailable` 下移到 handler 层（`test_tools_exec.py` + docker 套件仍覆盖）。

- **验证**：`tests/unit/test_permissions_engine.py` **17 例**——三路径端到端（allow 规则带 `:22` 标签 / allow 属性无 ref / ask 属性 + ask 规则 / deny 规则 reason 含 pattern+note+标签 / plan 地板压过 allow 且 `rule=None` / bypass 静默与 bypass 命中 allow 规则的出处之别 / bypass×deny 硬拒）、`ModePolicyError` 与 `target_for` 异常上抛、`suggested_*` 恒 None、隔离双 principal 逐字段相等、preset 规则 `mode_presets[default]#0` 标签、`project` 覆盖全 effect 词表、AST 守卫钉 engine 不 import `app.agent`/`api`/`db`/`sandbox`。`_reason` 属性三分支 + `mode` property 各有专测补到顶。dispatcher 单元 `test_gate_ask_is_terminally_refused_as_evidence`（fake 引擎返回 ask → 行 denied/effect='ask'/无 started_at/rule_source 透传，handler 未调用）。行号管道：`test_compose_permission_rule_lines_shapes`（block/flow/嵌套/多行）+ `_degrades_to_empty`（空/无 rules/非序列/非 mapping 根/多文档/坏 YAML 六形）+ `test_permission_marks_are_the_real_rule_lines`（valid-full = 9/10/11）+ snapshot 集成标签断言 + merge 并集标签（operator `:2`/`:3`、plugin `#0`）。e2e 三处翻转。**波及面**：`test_config_merge` 两处 label 断言从 `#index` 改 `:line`（这是本片**故意的**契约变化，非破坏）。`app/permissions/**` 四模块 **100%** 语句覆盖。全仓 hermetic `make test` **2256 passed**（+34，T7.2 收官为 2222）；`make lint` 全绿（ruff、pyright 0 error、config-check **0 error**、gen-ts **无漂移**——`permission_effect`/`rule_source` 只在 DB 行，不上事件线，故未动 TS 类型）；`app/tools/**` 仍零 import `app.permissions`（gate 经装配注入，方向没破）。

- **交下去的账**：
  - **T7.4**：`SessionGrantStore` 查在 `evaluate` 与 `project` 之间——命中把 ask 降为 allow 并填 `GateDecision.grant_scope='session'` + `PermissionResult.suggested_grant`；**不进 `modes.decide`**（模式层是配置纯函数，grants 是进程态）。
  - **T7.5**：`suggested_rule_yaml` 生成器（当前恒 None）；生成的是"我刚想允许 `bash(git *)`"形状、含 note 字段，仅作文本回前端。
  - **T8.2**：把 dispatcher 的 ask 终局拒绝分支换成 interrupt 驻留（行停 `pending`、`mark_running` 之前 await Future）；`PermissionResult` 喂审批卡（reason + rule.label + mode），列语义不变故 codegen 不动。engine 的 `decide` 已是异步壳，接缝就位。
  - **merge 层 preset Origin 真 stamping**：仍欠——modes 用合成标签，engine 经 `snapshot.source_for("permissions.yaml")` 传 base source；若 local 替换了 permissions.yaml，preset 标签前缀当前用 `source_for` 的结果（已 winner-aware），但 preset 内部**条目行号**没有（只 operator rules 打了 marks）。需要时扩展 compose 到 `mode_presets`。
  - **非目标（成文）**：`http_fetch` 的域名 allowlist 与规则后缀两套语法不收敛（T7.1 已记）；plugin 贡献规则的行号（T12.5 再说）；把 `rule_source` 变成可点链接的前端呈现属 M8/M13 的 trace 视图。


### M7 T7.4：进程内 SessionGrantStore + 命中降级 ask→allow（接进生产）

- **任务要求**：`permissions/grants.py`——进程内 `SessionGrantStore`（key = user+thread+pattern，TTL 默认 = 进程/快照存活期），命中即免询问；**不落库、不提供写规则端点**。验收：grant 后同类免问；重启/reload 后失效；无 HTTP 写路径（grep 端点清单）。

- **范围决定（开工前用户选定，三问）**：① **pattern 为键，且 `PermissionResult` 新增 `grant_pattern`**（§4 字段集的第四处成文偏离，与 T7.1 的三处同性质）：store 只存调用方交来的 pattern、匹配复用 `rules.py` 的语法与 allow 语义（两套匹配器迟早分叉，而分叉的度量是"放进来了什么"）；引擎把"将被记住的那条 pattern"随决策一并交出，T8.2 的卡片因此能原样显示记住的正是这一条。放弃的方案：守 §4 字段集、由 T8.2 自己从 tool/target 拼 pattern（= 第二套作用域语言，与引擎那条迟早不一致）。② **suggested 档位按"能不能变窄"分**：ask 且存在可表达的窄 scope → `session` + `grant_pattern`；否则 → `once`（对无 target 的工具提 session，实际等于"整工具本线程放行"）；deny / plan 地板 → 恒 `None`。放弃的方案：ask 一律 `session`（把作用域判断整体推给 UI，宽窄就没人负责了）。③ **本片接进生产装配**（沿 T7.3 的"先落闸"姿态）：`build_runtime` 建一份 store → `Runtime.grants` + 注入 `RunAssembler` → 每条 run 的引擎共享；写入口留给 T8.2 的 resolve。放弃的方案：只落 store 与引擎读侧、把装配推到 T8.2——那"重启/reload 后失效"就没有真实生命周期可依，只能靠单元构造的 store 自证。

- **实现口径**：
  - **存活边界做成 key，不做计时器也不做 reload 钩子**：`generation = snapshot.version` 是 grant 身份的第四段，新代次的 run **结构上**匹配不到旧授权（§13-D4 的"重启或 reload 即失效"），且查不到就顺手清（`_pruned`：被清空的 thread 连 dict 一起回收，未知 thread 的查询不分配任何条目——一次 lookup 不能是长大这条路）。为何不用 `reloader.add_after_reload` 回调（`RateLimiter.reset` 的先例）：在飞的 run 按不变量 #6 保留出生快照，钩子改的是"当前代次"，而判定要比较的是"**这条 run 的**代次"——回调既不充分也不必要。为何 `grant()` 的 generation 必须取**该 ask 所属 run 的** version 而非 store 当前代次：ask 与点确认之间若发生 reload，那份批准是在旧配置下给的，盖到新代次上正是 D4 要关掉的漏。
  - **只降级 ask，且把这条钉成构造不变量**：deny（operator 规则 / plan 地板）路径根本不进 grant 分支；`PermissionResult.__post_init__` 再挡一层——`deny + grant_pattern` 抛错、`suggested_grant` 非 None 而 decision 不是 ask 抛错、提 `session` 却不带 `grant_pattern` 抛错（"让用户批准一个他看不见的 scope"是 T8.2 最容易犯的形态）。风格与 `ModeOutcome` 的 `ref`/`layer` 对偶同处一个包。
  - **覆盖 = 单条 pattern 全覆盖，不做并集**：`rule_matches(parsed, tool, "allow", candidates)`——复合目标（bash 链、`move_file` 两侧）里两条 grant 各盖一段**不算**覆盖，因为规则层从不 union allow（T7.1）；bare-name pattern 按工具名命中一切（含无 target 调用），是语法允许的最宽形状。同 thread 多条都能覆盖时报**最早授予**那条：结论相同，引入"最窄优先"等于把 ADR-009 丢掉的特异性序请回来。
  - **`grantable_pattern` 的三处返回 None**（引擎据此改提 `once`）：无 target（否则记住的是整个工具）、目标会拆成多候选（精确串匹配不到任何候选 = 记了个永不响的 grant）、语法写不出（中间星如 glob 的 `**/*.py`、裸 `*`、超 512 字符）。**不转义、不截断、不规整**：grammar 无转义字符是 T7.1 换取可评审性的决定，篡改目标等于记住另一条调用。另有 `covers()` 守"规则自带 pattern"那一支——ask 规则按**任一**候选开火，其 pattern 未必覆盖整条链，故 offer 前先查覆盖性，不覆盖就退 `once`（否则用户批了还被同一条命令再问一遍，读起来像批准被吞）。
  - **store 是机制，engine 是政策**：写侧只保证 grammar 合法（坏 pattern 在写入处抛 `PatternSyntaxError`，不留"存了但永不命中"的死条目）+ 身份段非空（空串会在 key 上跨 principal 相撞），"哪个 ask 可降级、哪个 pattern 可 offer"全在引擎。有界两处（thread 1024 × 每 thread 32 pattern，LRU 逐出）：照 `RateLimiter`/`ShellSessions` 的口径——开放注册下无界字典是带登录端点的内存泄漏，而淘汰的代价是再问一次，方向安全。
  - **接线与投影**：`RunAssembler(grants=…)` 缺省自建（装配脚本/测试不传也有 store，"grants 存在但没人记得"不是谁会选的姿态），main 建的那份放 `Runtime.grants` 是因为 T8.2 的 resolve 必须写**同一个对象**（一进程一内存，ADR-014；字段先于写入口存在正是为了"没有第二个把手"）。`project()` 只在 `result.granted`（ask 被记住的 pattern 答了）时写 `grant_scope='session'`，**不投影 `'once'`**——一次性批准不是闸做过的决定，闸报 once 等于宣称知道它不知道的事。降级行仍留 `rule_source` 指向那条 ask 规则：`permission_effect`(allow) / `rule_source`(谁问的) / `grant_scope`(谁放的) 三个事实三列，§6 零迁移。reason 新增 grant 层两句式（有 ask 规则时同时报规则标签，无规则时报 mode），T7.3 的既有句式未动。
  - **自批防线（已写进 §9 的 T8.2 行，不在这里实现）**：resolve 只能落引擎为该 interrupt 记录的那条 `grant_pattern`——接受客户端自带 pattern 就等于把"允许这一条"点成"允许整个工具"（§8 风险表"权限自批"）。`SessionGrantStore.grant()` 是机制不是政策，这句约束必须住在调用方，所以它同时出现在 grants.py 的模块 docstring 与 §9 的验收文字里。

- **验证**：`tests/unit/test_permissions_grants.py` **39 例**，四节：① store 机制（精确/前缀/bare-name/mcp 命名空间各自的覆盖与不覆盖、复合目标不 union、跨 user 与跨 thread 隔离、代次失效**并顺手 prune**、重授不叠加、坏 grammar 写不入、空身份段两处都拒、thread 与 pattern 双界、最早覆盖者被报、miss 不分配、`forget_thread`/`clear`、记录无时间戳字段）；② `grantable_pattern` 的能拼与三处不能拼（含 glob 的中间星、`bash(echo $(date))` 的"括号是文本"）；③ 引擎（规则 ask 命中降级 + reason 逐字 + `rule_source` 保留、mode 默认 ask 命中降级、`project` 报 `grant_scope='session'`、**deny 规则与 plan 地板翻越不动**、有窄 scope 才提 session / 无则提 once / 无 store 只提 once、grant 不跨 thread 与 user、代次不符则仍 ask、不需 grant 的 allow 不携 grant 字段、`covers()` 本体）；④ 结构守卫（`grants.py` 只 import `app.permissions.rules` 且不 import 任何持久化/IO stdlib——"不落库"是依赖事实；HTTP 写端点集合 pin 成闭集且路径含 grant/permission/rule/policy/approve 者必须为空——"不提供写规则端点"从此是可执行断言，加一条写路由要在 diff 里显式改这张表）。`app/permissions/**` 四模块 **100%** 语句覆盖。连带改写：`test_permissions_engine.py` 的 `suggested_* 恒 None` 例改成"无 store 时 ask 提 once 且不携 pattern"（生产者已到位），隔离例的 docstring 改口径（ctx 从此可读**一处**：grant 查；规则层仍身份无关），`ctx()` 注释指出带 store 的用例走真 `Principal`；`test_api_tools_e2e.py` 的 `grant_scope is None` 注释改为"store 已就位、写入口仍无"。全仓 hermetic `make test` **2295 passed**（+39，T7.3 收官为 2256）；`make lint` 全绿（ruff check/format、pyright 0 error、config-check 0 error、gen-ts 无漂移——新增字段都在进程内值对象与 DB 既有列上，未上事件线，故 TS 类型不动）。

- **交下去的账**：
  - **T8.2**：唯一的 grant 写入者。三件已为本片留好的接缝——`PermissionResult.grant_pattern`（卡片文案 + resolve 服务端比对）、`PermissionEngine.decide` 的异步壳（在那里 await Future）、`Runtime.grants`（resolve handler 拿得到同一个对象）。generation 必须取**该 interrupt 所属 run** 的 `snapshot.version`，`grant_scope='once'` 不经闸（批准即放行，行不落 grant 值）。§9 的 T8.2 行已把"不接受客户端自带 pattern"写成验收项。
  - **audit_log 的 grant 行**：§6 的 `audit_log` 说明里 `grant=session` 是一条动作，写点在 T8.2 的 resolve（store 本身不带审计回调——它不认识 DB，这是刻意的）。
  - **thread 清理**：`forget_thread()` 目前无生产调用方（无删除 thread 的端点，与 `ShellSessions.forget` 同状态）；thread 归档/删除落地时接上，否则靠代次与 LRU 兜。
  - **非目标（成文）**：`always` 档与任何 durable scope（无 `always`、无规则写端点、无 DB 表——T7.5 的片段是唯一"持久"路径，且要人工提交）；grants 的 UI 列表（"本线程已记住什么"）没有端点也没有需求；每 pattern 的时间 TTL（§13-D4 明写不加）。
### M7 决定（r3.56 + r3.57）：T7.5 不做，删 `suggested_rule_yaml`；受众规则立起，逼出 T7.6

- **触发**：开工前讨论。问题原文是"用户并不能改权限，给出来也貌似没啥用"。**r3.56 的判定**曾把它折中成"受众不是用户而是会编辑 config 的人，角色是删掉 `always` 后留一条持久出路，成本落在了渲染动作上"——**该折中已被 r3.57 推翻**：既然用户改不了永久权限，用户侧就**连出路也不该被指过去**。"复制片段"与"这是那条 pattern、去改那一行"是同一件事的两种长度，都属于把运维面塞进产品面。取消的理由因此不是"价值低"，而是**受众错位 + 净价值仅剩 YAML 包装**两条。

- **取消的三条理由**（记进 §13-D6）：
  - **外泄面**：把 `config/permissions.yaml` 的路径与 `effect/pattern/note` 的 schema 形状显示给开放注册用户可见的审批卡，与 §7 既有判例冲突（`/config/report` 因此挪进 CLI、`/capabilities` 只给名字不给装配）。被挡的是**配置身份**，不是解释内容——note 与 pattern 属于“说清拦了什么”，是产品该说的话。
  - **模型上下文**：§9 的 T8.2 行原写"拒绝回灌为模型可读的错误 + 建议规则"——即片段会进 prompt，被复述出去，且每一次拒绝都付 token。审批信息与模型上下文混在一起本来就是 M7/M8 反复回避的姿态。
  - **净价值**：T7.4 落地后"该允许什么"与"该改哪一行"都已在服务端结论化（`grant_pattern` 只在真覆盖本次调用时才给、`rule_source` 是 `file:line`）。生成器剩下的只是 3 行 YAML 包装——复制粘贴级别。**注意这两个事实的读者是运维，不是用户。**

- **没有丢掉的保证**：原验收里有价值的一半是"建议出来的 pattern 能被 loader 解析回等价规则"。这条不靠 T7.5 成立，而由 T7.4 的用例钉住：`grantable_pattern` 的产物必经 `parse_pattern`（拼不出就返回 None → 只提 `once`），store 写入处拒畸形 pattern。故"建议了一个其实解析不回来的 pattern"在删掉生成器之后仍然不可达。

- **连带改写（一次做完，不留悬空引用）**：ADR-009 的替代路径句、§9 T7.3 行的落地注、T7.5 行改 `➖` 并保留原文（划掉）+ 理由、T8.2 行"拒绝回灌"内容、T8.5 行按钮语义（"复制建议规则" → "复制 pattern"）、§14 范围外清单、§13-D6 整行、`docs/architecture.md` 的 PermissionResult 字段与 §8 自批不变量与 §9 合成序、`config/README.md` 的"一条新权限规则"行、`config/permissions.yaml` 示例注释（**保持行数不变**，否则出厂规则的行号标签整体下移，`rule_source` 断言与运维肌肉记忆一起遭殃）。§9 分母从 82 改 81，进度标记新增 `➖`。
  - **同时补齐 architecture.md 的 T7.4 欠账**：§8"权限不可自批"原写"session 授权只进内存 TTL 表"（与 §13-D4 的"无额外 TTL、按代次失效"不符），§9 合成序缺 grant 层——T7.4 那片只改了 plan.md 与本文件，是本片的范围外补漏。

- **若将来要恢复**（不预建、不留死字段）：唯一正确形态是**运维侧只读渲染**——例如 `python -m app.config` 的一条子命令从 `tool_call` 行（`tool_name` + `args_json` + `rule_source`）重建该提交的规则块，输出到终端。它不进 API、不进事件、不进卡片。且必须重新单独审批。
  - **`note` 的归属（r3.57 定稿，反转 r3.56 的判断）**：`note` 就是**对外解释通道**——用户与模型都会读到；运维要表达的是“为什么拦”，不是“我怎么想的”。代价随之内移：note 里写主机名、事故号就等于贴到聊天窗口，这条约束落在 `app/config/schema.py` 的字段注释与 `config/README.md`，不靠评审记忆。`grant_pattern` 同理进卡片（“本会话将记住 `bash(git *)`”），因为它正是那次批准的作用域。

- **验证**：`suggested_rule_yaml` 无任何**活性**引用（`grep -rn` 逐文件核过 `service/app`、`service/tests`、`docs/plan.md`、`docs/architecture.md`、`config/**`、`web/src`；余下的命中只有“它已不存在”这句说明，以及本文件 T7.3/T7.4 行的历史记录——历史记录不回写，由 r3.56 行覆盖）；`test_permissions_types.py` 以 `dataclasses.fields()` 钉死 `PermissionResult` 的**字段集**，让"顺手加回来"变成一次显式决定；`test_permissions_engine.py` 那条"suggested_* 恒 None"的用例早已在 T7.4 改成"无 store 时 ask 只提 once"，本片删掉其残余断言。全仓 hermetic **2295 passed**（与 T7.4 收官同数：本片只删字段与断言，不增删用例）；`app/permissions/**` 仍 **100%** 语句覆盖；`make lint` 全绿（含 gen-ts 无漂移——该字段从来不上事件线）。

- **r3.57 核出的活漏（T7.6 的由来）**：把受众规则拿去对代码，`app/tools/dispatcher.py` 的两条拒绝分支（`:471` deny、`:507` ask）都把 `decision.reason` 拼进 `ToolOutcome.content` —— 那是**模型可读文本**，模型又把它说给任意注册用户。而 T7.3 定下的 reason 句式带着 `rule config/permissions.yaml:17` 这段**配置身份**——用户由此知道规则住在哪个文件、第几行（同句的 `pattern 'bash(rm -rf *)'` 与 `note: 递归删除永不执行……` 两段则**该给**：r3.57 定稿把它们定为解释通道，漏的只是文件名与行号）。列侧是干净的：`rule_source`/`permission_effect`/`grant_scope` 只被 `app/db/tool_calls.py` 读写，无任何 router/event 消费，生成的 TS 类型里也没有这些字段——所以这是**一处文本泄漏，不是一次数据暴露**，修在引擎的句式层（T7.6），不改列、不改线格式。
  - 修的方向（T7.6，待批）：reason 去掉**配置身份**——不再内嵌 `file:line`/`#index` 标签与配置文件名；机制名（"plan 模式不接受写类工具""有一条规则要求批准""bypass 模式放行"）与 `note`、pattern 两段解释文本**保留**——模型靠机制名决定下一步（在 plan 里就该停止尝试写）、靠 note 明白这不是故障。运维证据仍走 `tool_call.rule_source` 列与 CLI。附带：出厂三条 note 里有两条是运维自述（“写成规则是示范语法”、“无目标参数，工具名即可”），note 既然对外就得改写。

### M7 T7.6：引擎文本去掉配置身份（note 与 pattern 留作解释通道）

- **任务要求**：§9 T7.6 行——`_reason` 与 `_grant_reason` 不再内嵌 `file:line`/`file#index` 标签与配置文件名；规则 `note` 与 pattern **保留**（它们就是写给被拦下的人看的）；机制名保留。验收：出厂配置下触发 deny 与 ask，模型可见文本不含 `permissions.yaml` 与行号标签，但含 note 子串与 pattern 字面量；`rule_source` 列仍完整。

- **实现口径**：
  - **一句规则话同时服务两个读者，靠的是"说什么"而不是"给几份"**：`reason` 进模型与聊天窗口（dispatcher 的 deny/ask 分支直接拼进 tool result content），`rule_source` 进 DB 列（无端点读）。所以句式改成"机制 + 规则自身内容"——`a configuration rule denies this call (pattern 'bash(rm -rf *)'; note: 递归删除永不执行……)`、`a configuration rule requires approval (…)`、`allowed by a configuration rule (pattern 'read_file')`——地址整段撤出，而**同一 result 里的 `rule.label` 一字未改**。刻意不做"两份文本"（`reason` + `operator_reason`）：那会让 DB 列、日志、卡片各挑一份，迟早分叉；地址本来就有一列专门住。
  - **allow 句也补上了 pattern**：旧句 `allowed by rule <label>` 去掉标签后就什么都不剩，而 allow 的出处对运维仍然有意义——`rule_source` 列 + 这句里的 pattern 两处同源，读谁都是同一条规则。
  - **grant 句去掉重复**：旧句同时报 `grant.pattern` 与规则 `label` + 规则 pattern，其中规则 pattern 与记住的串**通常相等**（引擎只在它真覆盖本次调用时才 offer 它），于是句子里同一串出现两次。现在只在**规则范围比记住的宽**时补一句 ` (the rule covers 'bash')`——差异才是信息。
  - **`note` 的语义反转随本片落地**：r3.57 定 note 为对外解释文案，于是出厂两条自述型 note 不合格（`写成规则是示范语法`、`无目标参数，工具名即可` 是在跟配置文件说话，不是跟被拦下的人说话），改成 `git 会改动仓库状态，运行前先确认；批准只覆盖本次调用或本会话` 与 `只读工具直接放行，不需要你批准`。约束本身写在三处：`app/config/schema.py` 的 `note` 字段注释、`config/README.md` 的权限行、`permissions.yaml` 的示例注释——主机名/事故号写 YAML 注释，不写 note。**改 note 时保持行数不变**：`rule_source` 的 `:17` 来自 loader 的 compose 行号，加行会让出厂规则标签整体下移（本文件的 e2e 用现扫派生，不受影响；运维的肌肉记忆受影响）。
  - **守卫是表驱动 + 正负双向**：8 个句式（规则 deny/ask/allow、plan 地板、plan 属性 allow、default ask、bypass、acceptEdits）各自断言"该出现的解释内容在"与 `config/`、`permissions.yaml`、`:22`、`#0` 不在。只有负向断言是不够的——把 `reason` 删成空串也能过，所以每形都钉一个 `expected` 子串。

- **验证**：`test_permissions_engine.py` 新增 8 形参数化守卫 + 两处原有钉测改写（allow/ask 的新句；ask 那例同时断言 `result.rule.label == config/permissions.yaml:19` 仍在——一个用例里逼出"列有地址、句子没地址"这组对偶，正是 §13-D6 的最小可执行形态）；`test_permissions_grants.py` 的 grant 句改新文案并加 `permissions.yaml not in reason`，另补一例钉住“窄 grant 答宽 ask 才补 (the rule covers 'bash')、两者相等就不重复”的形状；`test_api_tools_e2e.py` 在**出厂配置**的 deny/ask 两用例上取 `tool_call.failed` 的 `preview`，断言含 pattern 与 note 子串、不含 `permissions.yaml`，而 `rule_source` 列仍等于现扫派生的 `_shipped_rule_label(...)`。全仓 hermetic **2304 passed**（+9）；`app/permissions/**` 仍 **100%** 语句覆盖；`make lint` 全绿（ruff、pyright 0 error、config-check 0 error、gen-ts 无漂移——句式改动不上线格式）。
- **交下去的账**：
  - **T8.2**：审批卡渲染 `note` + `grant_pattern` + once/session 三档，**不渲染 `rule_source`**（§13-D6）；resolve 只能落引擎记录的 `grant_pattern`，generation 取该 run 的 `snapshot.version`。
  - **trace 视图若要让用户看到出处**：那是 §13-D6 的开口，得先定 visibility 并单独批（§6 的三列说明已记此点）。
  - **note 若要分内/外两份**：新增显式 authorable 字段（例如"内部注记"另立一名），属 §13 级配置语言变更，本片不做也不预建。
  - **M8 开工时的口径**：M7 收官，`progress.md` 的 M7 整节将在 M8 开启时移入 `progress-history.md`（维护规则第 3 条）。
