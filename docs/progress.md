# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M9）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M8）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M9）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。

- **2026-12-09 r3.68**：**M9 开启的文档搬家（无代码改动）**。按维护规则 3，M8 的 §1 索引行（r3.59–r3.67）与 §2 各节（T8.1–T8.6 + T8.5 两则跟进 + `947defd` 收尾）整体移入 `docs/progress-history.md`（该文件标题/§1 范围随之改到 M0–M8 / r1–r3.67）；本文件自此只装 M9。顺带把 `plan.md` §9 头部那段 M8 流水记录换成指向进度文件的指针（它一直在复制 §1 索引行，是同一份叙述的第二作者）。

- **2026-12-09 r3.69**：**T9.1 ✅**。新 `app/skills/`（`__init__.py` + `frontmatter.py`）：`SkillDoc` + `split_frontmatter` / `read_frontmatter_file` / `parse_skill_file` / `scan_skills` / `is_skill_slug` + `SKILL_FILENAME` / `MAX_RESOURCE_FILE_BYTES`(64 KiB) / `MAX_SKILL_BODY_BYTES`(16 KiB)。字段形状一字未改（仍归 T1.1 的 `SkillFrontmatter`），本片只管**文件与树**才答得出的四件事：栅栏、slug 身份、两个大小界、跨根一 slug 一文档。两处 loader 私有转正（`parse_yaml_document`、泛型化的 `validate_model`）⇒ 栅栏与"pydantic→finding"的转换自此全仓只有一个作者，frontmatter 也随之拒绝重复键。`app/config/check.py` 删掉自己的 `_frontmatter`/`_model_issues` 改调本层，`agents/*.md` 共用栅栏读取器（其身份规则保持 T1.6 原样，留给 T10.1）。见 §2 T9.1 行。

- **当前状态（2026-12-09，M9 进行中）**：**56 / 82 TODO 完成**，下一项 **T9.2**（`SkillIndex` 进 snapshot）。M9 要用到的既有事实：① `ContextBuilder` 已留好 skills 的接缝与"catalog 里真有 `skill_load` 才出索引段"的判例（architecture §6.4），且它**零 I/O**（AST 守卫钉住）⇒ `SkillIndex` 的取料必须发生在装配层，不在渲染层。② T8.4 的 `mode_source`/按 mode 缓存装配是"每轮可变上下文"的现成先例（提示词跟随运行时事实，而时间戳钉在 run 出生刻）——skills 索引若也要随 `skill_load` 变化，走同一形状而不是再造一套。③ 新线模型/新事件值都要同时到位：`scripts/gen_typescript.py` 的 WIRE 注册、`test_typescript_codegen.py` 的完整性守卫（它按真实 routers 反查，加端点不注册类型即红）、`test_agent_events.py` 的 `PUBLISHED` 集 + architecture §6.2 表（守卫注释明写"加值要连 reducer 用例与文档一起改"）。④ 现成件：`app/agent/steering.py` 是"边界接缝 + 常量宿主 + 反向 import 取边界值"的最小先例（`ToolSpec.self_bounded`/`builtin/ask.py` 是 HITL 侧的同类）；`config/` 侧新增一类文件时 `make config-check` 的 trust 警告与 `test_shipped_config.py` 的 enabled 集会跟着动。

## 2. 已完成 TODO 的实现与验证记录（M9）

### M9 T9.1：`app/skills/frontmatter.py` —— SKILL.md 的语法、身份与界

- **任务要求**：§9 T9.1 行——`skills/frontmatter.py`：解析/校验（name、description、when_to_use、allowed_tools、model、version），slug 规则、正文大小上限。验收：单测「缺字段、非法 YAML、slug 冲突报 error」。开工前四问由用户选定（见下）。

- **四个决定（开工前用户选定）**：① **解析 + 目录扫描一起落，且本片就把 `check.py` 的私有 `_frontmatter` 换掉**（放弃"新模块自带用例先落地、T9.2 再接"：那会让两套栅栏在仓库里并存一个 TODO 的时长，正是本片要消除的东西）；② **正文 16 KiB + 整文件读界 64 KiB，越界 error**（放弃按字符计界：仓内其它上限全是 bytes，且它约束的是工具结果载荷而非 token 数）；③ **frontmatter 复用 loader 里拒绝重复键的 SafeLoader**（放弃沿用裸 `yaml.safe_load`：`description:` 写两次的静默 last-wins 正是 ADR-015 在六份文档上明令拒绝的漂移，而栅栏块同样是 config）；④ **按维护规则 3 先单独做一个 docs 提交把 M8 归档**，本片再在只装 M9 的文件里写记录。

- **实现口径**：
  - **分层是"字段形状 vs 文件事实"，不是"schema vs skills"**：`SkillFrontmatter`（T1.1）**一字未改**，本片不新增/不放宽任何字段约束；`app/skills/frontmatter.py` 只答那些拿到 mapping 也答不出的问题——栅栏在哪、这个文件叫什么、它多大、这个 slug 被谁占了。好处是三层（字段模型、文件语法、装配后引用完整性）各有各的唯一作者，config-check、`GET /capabilities`、T9.2 的 `SkillIndex` 消费同一批函数而不是各自重述。**反过来也划清了**：`allowed_tools` ∈ 启用工具、`model` ∈ `allowed_models` 需要装配后的快照，所以它们**不在本层**（留在 `config/check.py`，T9.4 再上 boot 路径），模块 docstring 里写了这条边界与理由。
  - **栅栏自此只有一个作者，而这是"转正"换来的**：`loader._parse_yaml` → `parse_yaml_document`、`loader._validate_model` → `validate_model`（后者顺带改成 PEP 695 泛型 `[M: BaseModel]`，于是调用方拿到的就是 `SkillFrontmatter | None`，不需要 assert 或 cast）。两个函数都是既有实现，本片只把它们从私有提为公开 + 写明"为什么 frontmatter 也走这里"。附带效果三条：重复键拒绝、非 mapping 文档拒绝、**报错行号按文件计**——栅栏块的第一行是文件的第 2 行，而 `parse_yaml_document` 报 `source:<line>`，不补一个换行填充就会让每个 YAML 错误都指高一行（这个数字是给人打开文件用的，指错等于没有）。
  - **身份规则的**顺序**才是重点，不是判据本身**：先判目录名是否是合法 slug，再判 `name` 是否等于它。`My_Skill/SKILL.md` 里写 `name: my-skill` 时，旧代码只会报"名字不匹配目录"——而真正写错的是目录名。判据用 schema 的 `SlugStr` 经 `TypeAdapter` 问（**不复制正则**，否则目录规则与字段规则可以各自漂移），并且比对 `validated == value`：`SlugStr` 会 strip 空白，不比对就等于把 `" x "` 当成合法目录名，再把错报成一条"名字不匹配"。
  - **两个界各住一种事故，不是同一件事的两种写法**：`MAX_RESOURCE_FILE_BYTES`=64 KiB 是**读界**（boot 扫描与 config-check 都要读每一个 SKILL.md，一个 10 GB 的文件不该让服务起不来），实现是 `handle.read(N+1)` 而**不是先 `stat`**——stat 与 read 之间大小会变，而 fifo 根本没有大小；`MAX_SKILL_BODY_BYTES`=16 KiB 是**正文界**，取向由 T9.3 反推：正文是 `skill_load` 的返回内容，16 KiB 保证在出厂 `max_result_bytes`=64 KiB 下永不被截断，还给 `<untrusted>` 包法与附属文件清单留 ≥4× 余量。这条关系做成了**用例**（`MAX_SKILL_BODY_BYTES * 4 <= ToolDefaults().max_result_bytes`），所以改那个默认值会逼着有人重算这条理由，而不是让界悄悄失效。
  - **冲突判"跨根"，不假装单根内会发生**：一个根里两个同 slug 目录不可能共存，大小写变体（`Foo`/`foo`）先被 slug 规则拦下，符号链接换名字也只会撞"名字不匹配"。所以"slug 冲突报 error"这条验收只有多根才有意义，而 T9.2 恰好就是多根（`config/skills` + 各启用插件的 `skills/`）——于是 `scan_skills(roots: Sequence[Path])` 收列表，冲突报**第二个声明者**并指名第一个，第一个根保留 slug。`scan_skills` 返回**按 slug 排序**的文档：索引是系统提示词的一段（architecture §6.4 的 ContextBuilder 契约），顺序若来自 `glob`，同一份配置两次启动就会渲染出不同字节。
  - **树级的"近亲错"值一次报出来**：目录里缺 `SKILL.md`（含 `skill.md` 这类大小写近亲，错误信息点名"exact and case-sensitive"）、根下散落的文件（`skills/notes.md`）、嵌套目录（`skills/a/b/SKILL.md` 会先在 `a` 上触发缺文件错）、根本身是个文件；点开头条目按 §5 roster 的既有豁免跳过。这一组的价值是"静默跳过一条 skill"从此不可能——那是最坏的失败方式（索引少一项、没有任何一句话）。
  - **空正文是 error 不是 warning**：索引会 advertise 一个 load 出来什么都没有的规程，模型照索引调用后拿到空文本；`when_to_use`/`description` 齐全也救不了它。**CRLF 一律拒而不 normalize**：normalize 会让本层返回的 body 与 T9.2 要 hash 的字节不同，两个事实的错配只在事后暴露。
  - **失败的规则不产出行**（一处行为收紧，成文在此）：旧代码在 `name` 与目录不一致时仍然 `rows.append(...)`，于是坏 skill 照样出现在 `dump` 与 `/capabilities` 里；本片改为"一条 finding、零行"——slug 是行的键，半张 skill 没有诚实位置。配套用例钉住 `/capabilities` 不再列出坏 skill（`test_a_skill_that_fails_the_grammar_is_not_offered`）。
  - **agents 侧只换栅栏，不换判定**：`agents/*.md` 自此走 `read_frontmatter_file` + `validate_model`（同一份严格度、同一种 finding 形状），但**身份规则保持 T1.6 原样**（`name` 与文件名不一致时仍照常出行）——那是 T10.1 的决定，本片不偷改，理由写在 `scan_resources` 的 docstring 里。
  - **守卫：栅栏不许被复制第二份**。扫 `app/**` 源码里出现 `\n---\n` 字面量的文件集合 == `{skills/frontmatter.py}`。T10.1 若图省事把分割代码抄进 `subagents/defs.py`，红的是这条用例而不是评审的记忆。
  - **不动的东西**：无新线模型/事件值（gen-ts 无漂移）、无 DB/迁移、无 §7 端点面变化、`SkillFrontmatter` 字段集不变、出厂 `config/skills/summarize-file` 一字未改（804 字节正文，扫描 0 finding）。

- **验证**：新增 `tests/unit/test_skills_frontmatter.py` **64 例**（栅栏：mapping + 正文逐字节、缩进正文不被改写、八种坏形各成 error（缺栅栏/未闭合/空栅栏/非 mapping/CRLF/**重复键**/语法错）、语法错的**行号指向文件行**、栅栏后空行合法；读界：缺文件、目录当文件、非 UTF-8 带字节偏移、`±1` 三档读界（用 YAML 注释把文件填到精确字节数，正文界不受影响）；slug：4 个合法值 / 11 个非法值（含 `None`、整数、带空白的目录名这个 strip 陷阱）；字段：8 组坏 frontmatter 各自报出**自己的 path**（含 `allowed_tools[0]` 这种列表项路径）；身份：目录名非法时**只**报目录、`name`≠目录时报不一致且两个名字都在句子里；正文：空正文拒、`±1` 三档字节界、CJK 正文证明量的是 bytes、finding 里绝不出现绝对路径；扫描：多 skill 按 slug 排序 + source 是显示路径、缺根不报、根是文件、散文件、缺 `SKILL.md`（含点名大小写）、嵌套目录不被走、点条目豁免、**跨根 slug 冲突**（第一个根保留 slug、第二个根被报且指名第一个）、一个坏 skill 不藏住另一个好的、两常量的相容性）；`app/skills/**` **100% 语句覆盖**。审计面 +1（`test_t9_1_grammar_rules_reach_the_audit_surface`：四条只有文件/树规则能产出的 finding 经 `run_config_check` 各出现一次、不多不少、source 全在 `config/skills/` 下）、退出面 +1（坏 skill 不进 `/capabilities`）；既有面同步 2 处（`test_frontmatter_failure_modes_report_cleanly` 的两个片段改成共享解析器的措辞：`frontmatter YAML is invalid` → `YAML syntax error`、`frontmatter must be a mapping` → `must be a mapping`——同一句话换一个作者是本片的目的本身）。出厂配置现扫：1 skill、0 finding。全仓 hermetic `make test` **2744 passed**（基线 2678，+66 = 新 64 + 2）；`make lint` 全绿（ruff check/format、pyright **0 error**、config-check **0 error** + 既有 2 warning、gen-ts-check 无漂移 518 行）。

- **交下去的账**：
  - **T9.2（`SkillIndex`）**：① `SkillDoc` 已经带着正文与 `directory`，索引直接持有它即可（`skill_load` 因此读快照的副本而不是文件 ⇒ 中途改文件改不了在世 run 所见，不变量#6）；② **hash 哪几个字节要先定**——hash 整个文件会让一条 YAML 注释的改动也算"版本变了"，hash 正文则相反，`SkillDoc.body` 与文件原文已经因为"剥栅栏换行"而不同（CRLF 被拒就是为了让这两者不悄悄分叉）；③ 一片坏 skill 在 T9.2 起会变成**拒绝 boot**（`ConfigLoadError` 吃 error 级 finding），所以 `scan_skills` 的 finding 措辞是给"启动失败的运维"看的，别在这之后再加只能靠上下文理解的短句；④ 插件根进来时注意 `config/merge.py` 已经有一份"跨源 skill slug 保留"（按 manifest 声明的名字），与本片的"跨根实际文件冲突"是**两个作者**，要显式决定谁权威（声明与文件不一致时谁说话）。
  - **T9.3（`skill_load`）**：正文界的理由就是本工具的余量，`<untrusted>` 包法与附属文件清单一起要留在 `max_result_bytes` 里；附属文件从 `SkillDoc.directory` 列，且要落在 §5 的路径约束内（同目录、不许 `..` 越出）。
  - **T9.4**：引用完整性（`allowed_tools`/`model`）目前只在 config-check 报；要让 boot 也拦，得把同一判据挂到 `ConfigSnapshot.validate`，别在 index 里重写一遍工具名集合。
  - **T10.1**：`read_frontmatter_file` + `validate_model` 是给 `agents/*.md` 备好的（守卫会挡住复制分割代码）；agents 的身份规则（`name` vs 文件名、是否出行）在本片**刻意保持 T1.6 原样**，改它要连带改 `/capabilities` 与 dump 的行为并写明。
  - **T9.5 / `docs/skills.md`**：两个界与"目录名即 slug"要进写作指南，否则作者第一次撞的是 config-check 而不是文档。
