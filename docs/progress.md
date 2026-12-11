# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M10）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M9）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M10）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。

- **2026-12-11 r3.74**：**M10 开启的文档搬家（无代码改动）**。按维护规则 3，M9 的 §1 索引行（r3.68–r3.73 + "当前状态"那条跨里程碑欠账）与 §2 各节（T9.5→T9.1）整体移入 `docs/progress-history.md`（该文件标题/§1 范围随之改到 M0–M9 / r1–r3.73）；本文件自此只装 M10。欠账里 ①（agents 进快照后搬 refs、删 `scan_agents` 与两个路径参数）与 ⑥（归档）已由 r3.75 兑现，②③④⑤ 原样带进本文件 §1 末尾那条"当前状态"。

- **2026-12-11 r3.75**：**T10.1 ✅ —— M10 开工**。新 `app/subagents/`（`__init__.py` + `defs.py` + `index.py`）：`AgentDoc`/`parse_agent_file`/`scan_agents`（文件名即地址、正文非空且 ≤ **8 KiB**、跨根同名一胜者）+ `AgentEntry{doc, origin}`/`AgentIndex`（按 name 排序且唯一，`__post_init__` 钉成结构）+ `scan_agent_index`（`config/agents` + 每个 **enabled** 插件的 `agents/`，根去重）+ `resolve_agent`→`ResolvedAgent`（**"省略即继承"的唯一作者**）。扫描进 `assemble_snapshot` ⇒ 坏 agent 与坏 YAML 同一扇门（boot 拒启动、reload 保留旧快照且不消耗版本号）。引用完整性搬进 `app/config/refs.py::agent_reference_issues` 并由 `ConfigSnapshot.validate()` 调用；`check.py` 的 `scan_agents`/agent 循环/`_reference_issues` 的 `config_dir` 参数删除（顺带修掉"`permission_mode` 判定嵌在 `model` 失败分支里"的既有缺陷），`/capabilities` 的 `config_dir`/`repo_root` 参数与 `build_router` 的两个关键字一起消失。栅栏读取器 `_read_and_split` 转正为 `read_resource_file`（`read_frontmatter_file` 随最后一个调用者删除），`is_slug` 上收 `app/config/schema.py`。守卫 +2 组。见 §2 T10.1 行。

- **当前状态（2026-12-11，M10 开工）**：**61 / 82 TODO 完成**，下一项 **T10.2**（`task` 工具 + `spawn.py`）。M9 带过来的跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口；④ T13.2 接住"加载次数/正文每轮付费"的账，"这个 run 用了哪一版"读 `run.params_json.config_version` + `dump` 的 `content_sha256`（不需要新列）；⑤ **线改动同步清单自 T10.2 起会被触发**（`EventType` 加值要同时改前端 reducer 用例 + architecture §6.2 的表 + `app/agent/events.py` 的清单）。

## 2. 已完成 TODO 的实现与验证记录（M10）

### M10 T10.1：`AgentIndex` 进 snapshot —— 子代理定义自此是一代际的事实

- **任务要求**：§9 T10.1 行——"`subagents/defs.py`：`config/agents/<name>.md` frontmatter（name、description、tools/exclude_tools、model、max_turns、permission_mode、timeout_s）→ `AgentIndex` 进 snapshot；非法工具名/越界 model 在 config-check 报错"。验收：单测「非法 tools 报错、默认值继承 settings、bypass mode 被 policy 拒」。开工前四问由用户选定（见下）。

- **四个决定（开工前用户选定）**：① **`tools` 白名单引用被 `tools.yaml` 关掉的工具 ⇒ error 拒启动**（与 skills T9.4 同一扇门），而 **`exclude_tools` 保持 guard 形**（只要名字能解析）——白名单是声明（"这个子代理用 bash"，兑现不了就是描述错），黑名单是护栏（"bash 不在这里"，已被关掉的工具满足这条毫无损失）。② **`max_turns`/`timeout_s` 超过 `settings.limits` ⇒ error**：子 run 就是一个 run，而管线里**没有任何 clamp 消费者**，越界的声明会被原样写进子 run 行 ⇒ 那是"没人执行的限额"，比"没人设的限额"更糟。③ **扫描范围包含 enabled 插件的 `agents/`**（与 T9.2 的 skill 索引对称，`origin` 一次到位，T12.4 只需按 manifest 名单过滤，不必再动索引形状）。④ **正文单独设界 `MAX_AGENT_BODY_BYTES` = 8 KiB**：与技能的 16 KiB 不同数，因为技能正文只在 `skill_load` 那一次付，子代理正文是**子 run 每一轮**的系统 prompt（≈2k token 上界；主 persona 约 1.1 KiB，故约 7×；出厂示例 0.5 KiB）。

- **实现口径**：
  - **三层分工照搬 M9，不新造词**：字段形状仍归 T1.1 的 `AgentFrontmatter`（本片一字未改字段集）；**栅栏与 64 KiB 读界复用** `app.skills.frontmatter`（`_read_and_split` 转正为公开的 `read_resource_file`，返回 `(raw, mapping, body, issues)`——agents 也要 sha，所以带字节的那种形状成了唯一形状，`read_frontmatter_file` 随最后一个调用者 `check.scan_agents` 一起删除）；本片只答**文件与树**答得出的三件事：文件名即地址、正文的两个性质、跨根同名一胜者。守卫 `test_no_second_frontmatter_splitter_exists` 未改一字仍绿（owners 仍是 `["skills/frontmatter.py"]`）——复制分割代码会红的是它，不是评审的记忆。
  - **`is_slug` 上收到 `app/config/schema.py`**（判据就是 `SlugStr`，与类型同源），`is_skill_slug` 改成薄封装。理由：目录名（技能）与文件名（子代理）问的是同一个类型同一个问题，两个模块各持一份 `TypeAdapter(SlugStr)` 就是第二作者的开始；但两个调用点各自的**语义**不同，所以名字仍分开读。
  - **身份规则从 T1.6 的宽松收紧**：文件名不合法 ⇒ 先报文件名（**在读文件之前**判），再报 `name` 与文件名不一致；两种情况都是"一条 finding、零行"。T1.6 时代"报错但保留行"是可以的——那时 agents 只有 config-check 一个读者；现在这一行会变成 `/capabilities` 的一张卡与 `dump` 的一行，描述一个**起不来的服务**。
  - **正文两条性质**：空正文 = error（正文就是子 run 的 system prompt，空 = 这条定义什么都没说；"用主 persona"是 T10.2 派生时 `persona=None` 的选择，不是一个配置文件用空白表达的东西）；超过 8 KiB = error，消息直接给出替代方案（拆小，或把"规程"部分写成技能——技能正文只付一次）。
  - **`resolve_agent` 是"省略即继承"的唯一作者**，四个继承源各归各的文档：`model`←`provider.model_name`（不是 `allowed_models[0]`）、`permission_mode`←`permissions.yaml default_mode`（**不是** `settings.permissions.allowed_modes` —— T7.1 给主循环关掉的那个 double write，不许从子代理这侧开回来）、`max_turns`/`timeout_s`←`settings.limits`（与主 run 的 `ResolvedParams` 同一组数，不需要新配置键）。它**不夹取也不复判**：越界的东西在装配期已被拒，这里再夹一次就会出现两个作者，而静默 clamp 会让 `run.params_json` 记下一个没人写过的预算。`tools` 保持三态：`None` = 继承父面，`frozenset()` = 显式声明"一个工具都不要"（`tools: []` 在 schema 层是合法的，与缺键是两个声明，合并成一个就是 §4 的 absent-vs-empty 错误）。
  - **引用完整性搬进 refs，与技能共用一套机器**：提取 `_tool_declaration_issues`（成员资格 + "被无条件 deny 规则整工具拦下"的 warning 交叠，整套复用），`check_tool_reference` 增 `subject` 参数——那条 error 的句子是写给操作者读的（"a skill / an agent may narrow the surface, never widen it"），在 agent 的 finding 里说"skills" 就是错的诊断。`path` 拼法从旧 `toolset` 改成 frontmatter 的键名 `tools`/`exclude_tools`（与 `allowed_tools`/`model` 同规矩：`path` 是操作者要去改的那个键）。
  - **两条只属于 agent 的门**：`permission_mode` 撞上 `policy.disallow_bypass` 时报**指向 policy** 的 finding，而不是"不在 allowed_modes"——两者要改的文件不同（前者是 agent 文件或 policy，后者是 settings 的词汇表），且 `validate()` 里"词汇表仍提供 bypass"已有它自己那条，不重复。② 预算上界（见决定②）。**顺带修掉一处既有缺陷**：旧 `check.py` 把 `permission_mode` 的判定嵌在 `model` 失败分支里，所以"模型合法 + 模式非法"的组合**一条都不报**；搬到 refs 后两者独立，并各有一条用例（`test_agent_mode_and_model_are_two_independent_rules` 就是钉这颗钉子）。
  - **读面全部改接，且删掉了参数**：`/capabilities` 的 agent 行、`dump`/`report` 的行都来自 `snapshot.agents`；`app.api.capabilities` 的 `config_dir`/`repo_root` 与 `build_router` 的两个关键字删除（那是 T1.8 起"agents 是唯一读盘的一半"留下的接缝），`main.py` 少传两个参数，路由器自此只是 `store.current` 的一次读。report 行新增 `origin`/`content_sha256`/`body_bytes` 与四个**声明值**（`max_turns`/`timeout_s`/`permission_mode`/`model`），**不报解析值**：dump 描述配置树，`params_json` 描述解析结果，两个都是真话，混在一起才需要第三个作者。`check` 摘要多报 `N agent(s)`（与 `N skill(s)` 同理由：文件数答不了"我改的那条被扫到了吗"）。
  - **守卫两组**：`app/api`/`app/agent` 不许 import `app.subagents.*`（T9.2 那条的孪生；同时把 T9.2 注释里"capabilities 仍可 import check"的例外条款删掉——例外已不存在）；`app/permissions/**` 不许 import `app.subagents`、不许读 `.agents` 属性、不许出现 `exclude_tools` 字面量（§8.5"声明不授权"的第二半，与技能那组同形）。另加一条防空转断言（扫描必须真的找到文件）。
  - **文档漂移一并修掉**：`plan.md` §4 与 `architecture.md` §6.4 原写"T10.1 用 `persona=` 注入子 agent 正文"——注入发生在**派生**路径，本片只做"正文进快照"，两处改口成"T10.1 放进快照、T10.2 经 `persona=` 注入"；同段的"（T10.1 的子集会收窄工具集）"改 T10.2。`config/README.md` 的 agents 行与"一个新子代理"行按运维口径重写（含 8 KiB、装配期校验清单、自检命令）。`architecture.md` §6 新增 AgentIndex 条、refs 条从"四类口径"改成"五类"（新增"同一 frontmatter 里两种严格度"那条）。
  - **不做也不预建**：`task` 工具与子 run 派生（T10.2）、事件转发与"子 run 与 T8.4 会话 mode 的关系"（T10.3）、`todo_write`/TracePanel（T10.4）；子代理**附属文件**（一个 agent 一个文件；`agents/` 下的目录现在是 error 而不是静默忽略，要附属资源就写成技能的 `references/`）；`run.agent_name` 列（§6 早已存在，本片不写它）；插件贡献 agent 的**声明层**冲突判定（`merge.py::agent_owner` 与本片的"跨根实际文件冲突"仍是两个作者，与技能同账，T12.4 定夺）。

- **验证**：新增 **90 例**，全仓 hermetic `make test` **2940 passed**（基线 2850；live/docker 56 例仍 deselect）。新文件两个：`test_subagents_defs.py` **39 例**（20 个 `def`，四族参数化：6 个非法文件名 / 9 种坏栅栏与坏字段 / 3 个非正数预算 / 3 档正文界），`test_subagents_index.py` **24 例**。既有面 +27：`test_config_snapshot.py` **+15**（**验收那一对**：改 agent 文件→reload→live 索引与正文跟上、sha 变了，而被 run 持有的旧快照对象 sha/正文分毫未动；坏 agent ⇒ bootstrap 抛 / 失败 reload 保留原对象且不消耗版本号 / 改回来即 v2；**非法 tools** ⇒ 只剩一条 error 且措辞说"an agent"、`path=tools`；unknown 名字；**排除一个已关工具零 finding**（两种严格度）；越界 model；**bypass 被 policy 拒**（finding 指名 `policy.disallow_bypass`）；模式不在词汇表；policy 允许时 bypass 干净；预算越界两条各自报错 + **等值边界放行**；被无条件 deny 规则拦下只报 warning；插件 agent 同判且 finding 指向插件里那份文件；手搓候选被 `swap` 拒；空 agents 树 ⇒ 空索引）。`test_config_check.py` **+9**（四类树级 finding 经审计面各一条且 source 全在 `config/agents/` 下；空正文与超界正文；**mode 与 model 两条独立规则**；禁用工具 error；deny 交叠 warning；**CLI 退出 1 + "1 error(s)"**；摘要 `2 agent(s)`；dump 行的 origin/sha/body_bytes/四个声明值 + **不含 host 路径、不回显正文**；enabled 插件 agent 的 provenance 端到端）。`test_config_exits.py` **+2**（`/capabilities` 的 agent 行报的是快照不是磁盘：改文件不 reload 仍是旧 description，reload 后才跟上；坏 agent ⇒ 拒 bootstrap）。`test_shipped_config.py` **+1**（出厂 `reader` 在快照索引里、origin `operator`、sha 与真实文件字节对账、`name` == 文件名 stem），并把原有那条示例断言从"自己解析 frontmatter"改成"读索引"。`app/subagents/**` 与 `app/config/refs.py` **100% 语句覆盖**（93 + 74 + 68 语句，0 miss）。`make lint` 全绿（ruff check/format、pyright **0 error**）；`make config-check` 在出厂树上 **0 error** + 既有 2 warning，摘要报 `3 skill(s), 1 agent(s)`；`make gen-ts-check` **无漂移（518 行）**——本片**无任何线改动**（`CapabilityAgent` 的 `slug`/`name`/`description` 三字段未动）。出厂树现机冒烟：`snapshot.agents.names == ('reader',)`、origin `operator`、`resolve_agent` 得到 `model=deepseek-flash`（继承 provider 默认）、`permission_mode=plan`（声明）、`max_turns=10`、`timeout_s=300`、`tools=None`、`exclude_tools` 六项。

- **交下去的账**：
  - **T10.2（`task` + `spawn.py`）**：① 子 run 的一切从 `snapshot.agents.get(name)` + `resolve_agent` 出发，**不要再读盘**（读了就把不变量#6 请回门外）；② 正文经 `ContextBuilder(persona=…)` 注入，工具子集收窄后**若不含 `skill_load`**，索引段按既有判据被丢弃并留 note（`skills_index_dropped:*`）——这条路径要在真子集里跑一次，不能只靠构造空 catalog 的用例；③ `tools=None`（继承）与 `tools=[]`（一个都不要）是两个语义，收窄逻辑要分开处理；④ `max_turns`/`timeout_s` 已经是**解析后**的值，写进 `run` 行时不要再对 `settings.limits` 取 min（那会造出第二个 clamp 作者）；⑤ `task` 自身要从子工具集里默认排除（§9 行原文），而今天它 `enabled: false`——翻开关与实现必须同一个改动（T9.3 立过的规矩，连带六处：`schema._unimplemented_entry`、`tools.yaml`、两处守卫名单、`EXPECTED_*`、e2e 的鉴别样本）。
  - **T10.3（转发与会话 mode）**：`resolve_agent` 里那句"父 run 的生效档要不要覆盖 agent 声明的 mode"是**留给这一片的决定**，不要在 spawn 里悄悄实现；`ThreadModeStore` 的 key 是 `(user, thread, 代次)`，子 run 与父共享 thread ⇒ 默认共享同一生效档。
  - **T12.4/T12.5（插件）**：manifest 声明的 agents 名单与本片"目录里有就算"仍是两个作者（与技能同账）；插件贡献工具时 `enabled_tool_names` 要扩成"内置 ∪ 插件 ∪ 已连 MCP"，`check_tool_reference` 里"plugin-contributed tools land with T12.5"的文案届时改口。
  - **T13.2（压缩）**：子代理正文每轮付费的账落在压缩上——一个 8 KiB 的 persona × 30 轮 ≈ 240 KiB 的重复系统提示词，压缩策略要不要把子 run 的历史与父的分开算，在这里定。
  - **T13.7（安全审查）**：一个第三方插件的 `agents/<name>.md` 现在能把宿主服务拒在启动外（与技能同），且它的正文落在**指令区**（T9.3 用户选定的界线）；真要收紧，改动点是渲染层那份名单（把 `origin` 传进去），不是 `ToolSpec`，也不是快照层。
  - **文档自身的账**：`architecture.md` §6 的 AgentIndex 条写了"主 persona 约 1.1 KiB、正文界约 7×"这个比值；哪天 `DEFAULT_PERSONA` 长到接近 8 KiB，这个"7×"的理由要重算（界本身的理由是"每轮付费"，不是这个比值）。


