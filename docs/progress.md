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

- **当前状态（2026-12-03，M7 开）**：**T7.1 ✅** 下一项 **T7.2**（`permissions/modes.py`：mode preset 与工具属性合成缺省决策）。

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
