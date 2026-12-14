# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M14）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M10）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M14）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。

- **2026-12-14 r3.79**：**M14 规划 + 开启的文档搬家（无代码改动）**。`plan.md` 落 ADR-016 与 §9 M14（T14.1–T14.9，分母 83→92）：附件 = workspace 单一所有者 + 两阶段上传（multipart staged → 发消息按序消费）+ 图片模态三条用户已定口径（**每回合计** ≤3 张按上传先后、`provider.image_models` **能力声明**、带附件必附**清点段**——像素里没有文件名和路径）。连带 §1.1 能力行、§5 配置块、§6 `attachment` 表（14→15 张）与 `message_part` 首写者、§7 三行端点、§12 两行风险。按维护规则 3，M10 的 §1 索引行（r3.74–r3.78 + 当时"当前状态"）与 §2 各节（T10.1→T10.4a）整体移入 `docs/progress-history.md`（该文件标题/§1 范围随之改到 M0–M10 / r1–r3.78）；本文件自此只装 M14。

- **2026-12-14 r3.80**：**T14.1 ✅ —— M14 开工（配置面）**。`ProviderConfig.image_models`（缺省 `[]` = 谁都不发图）带同文件引用完整性校验器（⊆ `effective_allowed_models`，与"默认模型必须在名单里"同一扇门、装载即拒）；新 `AttachmentsConfig` 节（`max_file_bytes` 8 MiB / `max_per_message` 8 / `max_images_per_message` 3 / `staged_ttl_s` 86400，界全走 PositiveInt/PositiveFloat，0 刻意不可表达）；`Settings` 挂 `attachments`；`report` 审计面同步。出厂 `settings.yaml` 显式写出两节并注理由。无运行时消费者（按计划）。见 §2 T14.1 行。

- **当前状态（2026-12-14，M14 进行中）**：**65 / 92 TODO 完成**，下一项 **T14.2**（`attachment` 表 + repo）。M10 的 T10.4b（`todo_write`）经用户明示暂缓、未做。跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口；④ T13.2 接住"加载次数/正文每轮付费"的账（读 `run.params_json.config_version` + `dump` 的 `content_sha256`，不需要新列）。

## 2. 已完成 TODO 的实现与验证记录（M14）

### M14 T14.1：配置面 —— `image_models` 能力门与 `attachments` 限额节

- **任务要求**：§9 T14.1 行——settings 加 `provider.image_models: []` 与新 `attachments:` 块（`max_file_bytes` 8 MiB / `max_per_message` 8 / `max_images_per_message` 3 / `staged_ttl_s` 86400）→ schema + snapshot 贯通；config-check 钉 `image_models ⊆ allowed_models ∪ {model_name}`；本片无运行时行为改动。验收：缺省值、越界拒绝、空名单语义、config-check error 样本各有用例。

- **实现口径**：
  - **闸门住 `ProviderConfig` 的 after-validator，不进 refs/snapshot.validate**——这条引用完整性单文件就能答（三个字段同一文档），与既有 `_default_model_is_allowed` 是同一扇门；`ConfigSnapshot.validate()` 是跨文件事实的家，把单文件规则搬过去会把"哪份文件要改"的诊断搅浑。local overlay 因此自动受检：overlay 走同一个模型再校验（`_ingest_document`），不为它写第二份检查。
  - **`image_models` 是 `list`（缺省 `[]`）而不是 `allowed_models` 那种 `None`-三态**——空名单本身有完整语义（"谁都不发图"），三态化会造出"没写"与"写了空表"行为不同的第四个状态，而这条线上没有任何消费者需要区分它们。校验器引用 `effective_allowed_models`，于是 `allowed_models: null`（=只有默认模型）那半自动被覆盖，不用第二句规则。
  - **四个界全走 `PositiveInt`/`PositiveFloat`，0 刻意不可表达**：关图片模态的开关是 `image_models: []`（能力声明），`max_images_per_message` 只封顶张数——让两处都能"关"就是两个作者；`staged_ttl_s: 0` 更是"上传即删"的枪自指扳机。数值是通用缺省（§12 已把磁盘预算写成部署复算项）。
  - **审计面同步**：`report` 的 provider 段多 `image_models`（操作者要能回答"这个部署发不发图"），顶层多 `attachments` 段（`model_dump`，无 secret）。`dump`/装载管道零改动。
  - **出厂姿态**：`settings.yaml` 显式写出 `image_models: []` 与整个 `attachments` 块并注理由（能力门默认关：本部署的 provider 非视觉端点，400 不该在聊天时第一次被听到；限额显式成文而非躲在 schema 缺省后——ADR-015 的"装配面可读"）。

- **验证**：全仓 hermetic `make test` **3067 passed, 1 skipped**（基线 3061；+3 条显式新用例——`test_image_models_must_be_allowed_models`、`test_attachments_block_defaults_and_bounds`、`test_image_models_outside_the_allow_set_reach_the_audit`，+3 条由白名单/最小载荷两条 sweep 对 `AttachmentsConfig` 的自动扩参；live/docker 56 例仍 deselect）。`make lint` 全绿（ruff check/format、pyright **0 error**）；`make config-check` 出厂树 **0 error** + 既有 2 warning（摘要 `6 files, 3 skill(s), 2 agent(s)` 不变——新节在 settings 内，不加文档）；`make gen-ts-check` **无漂移，538 行**（本片零线改动，`Settings` 不进 WIRE）。`test_shipped_config` 的"出厂即最严姿态"断言带上了 `image_models == []` 与四个限额缺省。

- **交下去的账**：
  - **T14.3**：`max_file_bytes` 的执行点在上传端点（读流时计数，别先整读进内存再判——界的存在就是为了不让洪水的字节先到盘）；magic-bytes 白名单与限额同节读取。
  - **T14.5**：`max_per_message` 在 `submit` 消费侧执行（值取 run 出生快照，不是请求时的 live 代际——不变量#6）。
  - **T14.7**：渲染规则读 `snapshot.provider.image_models` + `snapshot.attachments.max_images_per_message`，两个数都已在快照里，不许回读盘。
  - **T14.8（届时决定）**：`/capabilities` 目前不报模态能力——前端若要把"图片附件"在不可用部署上降级显示，需要给能力面加一个脱敏字段（谁能发图是配置事实，不涉密；但先想清楚它值不值得一份线改动）。
