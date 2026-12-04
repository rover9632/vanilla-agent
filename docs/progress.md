# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M8）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M7）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M8）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。

- **2026-12-03 r3.59**：**T8.1 ✅**。`app/db/interrupts.py`（`InterruptRepo`：CAS `settle`、no-principal 的 `expire_overdue`，0001 已冻结的表自此有了第一个写者）+ `app/hitl/interrupts.py`（`Interrupt` 契约模型 + `InterruptService`：写库→`awaiting_input`→`INTERRUPT_RAISED`→Future 等待；resolve 幂等唤醒；timeout→expired；cancel→cancelled）+ **开机回收收窄落地**：`reclaim_active` 返回 `(reclaimed, kept)`，有 pending interrupt 的 `awaiting_input` 行保留、其余照旧，且 `reclaim_dangling` 先把超时已过的 pending 落 `expired`（保留必须有界）。`interrupt.raised/resolved` 载荷类型化并进 gen-ts（词表无 `INTERRUPT_EXPIRED`，expired/cancelled 借 resolved 事件带 `status` 表达）。见 §2 T8.1 行。

- **当前状态（2026-12-03，M8 进行中）**：**T8.1 ✅**。下一项 **T8.2**（gate 的 ask → `type=permission` interrupt 驻留；`/interrupts/{iid}/resolve` 端点 = grants 的唯一写入口；崩溃恢复续跑）。

## 2. 已完成 TODO 的实现与验证记录（M8）

### M8 T8.1：`hitl/` interrupt 机制 + 开机回收收窄

- **任务要求**：§9 T8.1 行——`interrupt` 表（0001 已建，本片为首写者）+ `raise_interrupt`（写库→`INTERRUPT_RAISED`→Future 等待）+ resolve（校验用户、幂等、唤醒）+ timeout→expired；收窄 T4.5 的回收规则为「有 pending interrupt 的 `awaiting_input` 行保留，其余照旧」。验收：ask→resolve→循环恢复、重复 resolve 幂等、超时置 expired、重启演练（带 pending 的行开机后仍可 resolve，无 interrupt 的 `awaiting_input` 行被回收）。

- **范围决定（开工前用户选定，四问）**：① **状态转换归 hitl service**——`raise_interrupt` 写 `running→awaiting_input`（调用发生在 run task 内，单写者对自己动手不算破例），醒来后由等待方自己恢复 `running`；**resolve 永不碰 run 状态**（HTTP 侧的门外动作，行归 terminal 的作者）。放弃的方案：状态留给 T8.2 的 gate——那重启演练只能手工造行，机制自证变弱。② **开机回收顺带 sweep 超时已过的 pending**（`expire_overdue` 进 `reclaim_dangling`，先 expire 再回收）——否则 M4 成文的「永远 awaiting_input 比 failed 更坏」在收窄后重新打开：保留行没有任何有界出口。③ **interrupt 事件载荷本片就类型化并进 gen-ts**（raised 携 render-ready `prompt`，resolved 一事件三结局靠 `status` 字段——词表已冻结、没有 `INTERRUPT_EXPIRED`，published value 不可改名是既有契约规则）；放弃「先 dict、类型留给 T8.5」：事件已落 `event_log`，后补类型=载荷形状分叉。④ **timeout 用模块默认常量** `DEFAULT_INTERRUPT_TIMEOUT_S = 1800`（人审批的现实尺度）+ 参数覆盖；升格为 settings 字段留待有 config-check 成本那天。

- **实现口径**：
  - **CAS 协议住在 repo，输家采纳行**：`settle` 全部是 `WHERE status='pending'` 的 compare-and-set，返回 `(row, wrote)`；`wrote=False` 的调用方（迟到的 resolve、 racing 的 expire、被 cancel 的等待方）**采纳已落的终态**而不是覆盖——幂等因此是行级事实，不是端点容忍重试。`response_json`/`resolver_user_id` 存在且仅存在当 `resolved`（超时没有答案、取消没有审批人；§8.9「审批必须带身份」做成结构性的：`resolve` 没有匿名写路径）。`interrupt` 无 own `user_id` 列，所有权沿 run JOIN（`tool_call` 先例），跨用户 resolve 读作 absent。
  - **raise 的顺序是 row→status→announcement→wait，两个 wait 前缝做 rollback**：状态挪不动就退行，公告发不出就退行 + 恢复状态 + 抛错——「没人能看见的等待」不许静默进行（invisible wait 会烧完整段 timeout 并占住 thread）。公告成功之后每一步都是「别人的问题」：resolve 永远能落行，boot sweep 给无主等待设界。事件在 wake 路径是 best-effort（行已成事实，坏总线不许把已批准的审批翻回错误）；cancel 路径的 settle 走 `asyncio.shield`（二次 cancel 不许把行留成 pending），公告同样 shield 且吞错，`CancelledError` 原样重抛（不变量#3）。
  - **timeout 不是计时器任务**：`timeout_at` 在 create 时一次写定（`app.core.clock`，FakeClock 可驱动），在世等待方用它界住自己的 `asyncio.timeout`；死了等待方的行由 boot 的 `expire_overdue` 收口——**没有周期 sweeper**，一个时钟纪律，无任务可漏。ISO 串字典序 = 时间序的成立条件与 ±1s 的精度代价写在 repo docstring（`isoformat` 省 `.000000` 的次边界的比较偏差，对人审批尺度无害，成文不装）。
  - **收窄在 SQL 里，sweep 在 runner 里**：`reclaim_active` 一条事务内用 `EXISTS(interrupt … status='pending')` 把 active 行分成 `(reclaimed, kept)` 两张清单，`exclude` 同时豁免两边（本进程在跑的 run 既非死态也非失落等待）。刻意放进 SQL 而非 manager 分支：**没接 interrupts repo 的 manager 也会 keep**——接线漏了不会退化成「全部 stamp」（安全方向），代价是 overdue 行永远 keep，所以 `test_main_app` 钉住真 boot seam 用**过期** pending 行做鉴别（只有接了 sweeper 才会被 age 掉）。`ReclaimReport` 新增 `kept`/`expired_interrupts` 两栏；boot 过期的 interrupt **只记日志不发事件**（刚重启的进程没有活订阅者，重连客户端本来就重读 `GET /interrupts`，T8.5 的角标是 fetch 不是 event 内存）。
  - **「已 resolved 但没续跑」的 run 随同一趟落 `failed`**（计划原文「其余照旧」的字面义）：答案的事实仍在 interrupt 行与事件里可取证；跨重启续跑（rebuild task + 交付答案）是 T8.2 的正题，若它要改这个谓词得自己提出——本片不留活口也不预建。
  - **§4 草图的两处成文偏离**（记在 `Interrupt` docstring）：ids 保持 canonical str 而非 `UUID`（与全部线格式模型同源）；模型带行全事实集（`tool_call_id`/`response`/`resolved_at`/`resolver_user_id`）而非草图五字段——审批卡要能指认答案是谁给的。草图的模块级 `raise_interrupt` 函数落成 `InterruptService` 类：waiter registry 是进程态，函数无处安放而不打算全局。
  - **waiter registry 的纪律**：`dict[interrupt_id, Future]`，任何结束路径（含 raise 失败的两条 rollback）都在 finally pop——完成的等待不许在这里留影子；`resolve` 无 waiter 是重启常态不是错误（`has_waiter` 只服务描述「唤醒了谁 vs 只落了库」）。ADR-012 的「事实入库、效果不入库」维持：本片对 `SessionGrantStore` 的写入口仍是 **0**，T8.2 的 resolve 端点是唯一写入者。

- **验证**：`tests/unit/test_db_interrupts.py` **13 例**（create 的 active/owned 前置与三类输入卫生、get/list 的 §8.2 谓词、settle 三终态 + 重放读回首个答案 + 「response 恰属于 resolved」双向、裸 SQL 的 CAS 风暴、`expire_overdue` 的界内界外与幂等、词表守卫，外加 `get_args` 对账：`events.py` 不许 import `app.db`，两处线模型的 Literal 是**重述**，守卫钉它们 == `INTERRUPT_TYPES`/终端集/状态全集——T7.1 的重述+守卫口径）+ `tests/unit/test_hitl_interrupts.py` **18 例**（round trip 全断言：行/状态两跳/两事件/载荷按线类型 `model_validate`；无总线可用；重放幂等且不二发事件；跨用户 resolve=absent 且等待仍开放；真小 timeout 走 expired；default 1800s 落 clock 派生的 `timeout_at`；cancel→行 cancelled + 状态**不**恢复 + `CancelledError` 重抛；公告失败 rollback；rollback 自身也坏时原错仍上抛、行留给 boot 收口；无 waiter resolve 只落库不动 run 状态；expired/cancelled 后 resolve=Conflict；`ConflictError` 守卫的确定性用例；CAS 输家采纳 resolved 且不二发公告——以 fake 隔离 settle 返回值，真表仍是 pending）；两模块 **100% 语句覆盖**。回收侧 `test_agent_runner.py` **+3**（keep/重启后 resolve/二趟回收、boot 先 expire 后 reclaim、无 sweeper 仍 keep 的成文行为）+ 守卫扩展：no-principal 扫描现覆盖 `reclaim_active`/`reclaim_dangling`/`expire_overdue` 三个名字且**按路径**豁免定义者——T8.2 将新增的 `app/api/interrupts.py` 与 repo 同名，文件名豁免会恰好放过该防的那类文件；`test_db_migrate.py` **+2**（interrupt 的 status/type CHECK == repo 常量集，tool_call 守卫先例——收窄的 SQL 谓词直接引用 `'pending'` 字面量，值集漂移会静默改变「哪行被保留」）；`test_main_app.py` **+1**（真 lifespan 的 sweeper seam）。线格式：`InterruptRaisedPayload`/`InterruptResolvedPayload` 进 `events.py` 并登记 gen-ts（`api.ts` +2 类型；raised 的 `prompt` 是配置身份的入口，§13-D6 约束写进载荷 docstring，生产者侧句式由 T8.2 复用 T7.6 已收口的引擎文案）。全仓 hermetic `make test` **2341 passed**（+37，M7 收官基线 2304）；`make lint` 全绿（ruff check/format、pyright 0 error、config-check 0 error、gen-ts 无漂移）。

- **交下去的账**：
  - **T8.2**：dispatcher 的 ask 分支换成 interrupt 驻留（行停 `pending`、`mark_running` 之前 await；`InterruptService.raise_interrupt` 的调用契约「必须发生在 run task 内」在那片兑现）；`/interrupts/{iid}/resolve` = grants 唯一写入口（`grant_pattern` 服务端比对、generation 取该 run 的 `snapshot.version`、audit_log `grant=session`）；**跨重启续跑**——kept 的 `awaiting_input` 行在 boot 后如何 rebuild task 并交付已记录的答案（本片只保证行可 resolve；若需要「resolved 但未续跑」也被保留，改 `reclaim_active` 谓词是显式决定）；run 终态时仍 pending 的 interrupt 由谁 settle（当前依赖等待方自己的 cancel 路径；**已知成文缺口**：绕过 manager 直写 `cancel_requested` 位的调用不会打断 parked future，行会挂到 timeout——耐久位面若要即时生效，T13.5 的轮询/钩子接这里）。
  - **T8.3/T8.4**：`question`/`plan_approval` 的 prompt/response 子 schema（本片载荷模型刻意让 `prompt: dict` 开放——四形状判别联合是线改动，等消费者定型再做）。
  - **T8.5**：pending 角标以 `GET /interrupts?status=pending` 的 fetch 为准，不数事件（boot expire 无事件是刻意事实）；resolve 端点的请求/响应模型（含 `scope?`）从 `app/api/interrupts.py` 定义并进 gen-ts 的 endpoint 完整性守卫。
  - **非目标（成文）**：周期 sweeper 任务（boot expire + 在世等待方的 timer 已封住有界性）；`interrupt` 表的 HTTP 读端点（归 T8.2/T8.5 的 router 片）；把 timeout 升格为 settings 字段。
