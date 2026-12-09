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

- **当前状态（2026-12-09，M9 进行中）**：**55 / 82 TODO 完成**，正在做 **T9.1**（`app/skills/frontmatter.py`）。M9 要用到的既有事实：① `ContextBuilder` 已留好 skills 的接缝与"catalog 里真有 `skill_load` 才出索引段"的判例（architecture §6.4），且它**零 I/O**（AST 守卫钉住）⇒ `SkillIndex` 的取料必须发生在装配层，不在渲染层。② T8.4 的 `mode_source`/按 mode 缓存装配是"每轮可变上下文"的现成先例（提示词跟随运行时事实，而时间戳钉在 run 出生刻）——skills 索引若也要随 `skill_load` 变化，走同一形状而不是再造一套。③ 新线模型/新事件值都要同时到位：`scripts/gen_typescript.py` 的 WIRE 注册、`test_typescript_codegen.py` 的完整性守卫（它按真实 routers 反查，加端点不注册类型即红）、`test_agent_events.py` 的 `PUBLISHED` 集 + architecture §6.2 表（守卫注释明写"加值要连 reducer 用例与文档一起改"）。④ 现成件：`app/agent/steering.py` 是"边界接缝 + 常量宿主 + 反向 import 取边界值"的最小先例（`ToolSpec.self_bounded`/`builtin/ask.py` 是 HITL 侧的同类）；`config/` 侧新增一类文件时 `make config-check` 的 trust 警告与 `test_shipped_config.py` 的 enabled 集会跟着动。

## 2. 已完成 TODO 的实现与验证记录（M9）
