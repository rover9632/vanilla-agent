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

- **2026-12-14 r3.81**：**T14.2 ✅ —— `attachment` 表 + repo（第 15 张表）**。`0002_attachments.sql`：status 闭集 `staged/consumed/discarded`、配对 CHECK `(status='consumed') = (consumed_at IS NOT NULL)`、sha256 **无 UNIQUE**（去重属 artifact store，ADR-016）、级联随 users、两条索引（thread 上传序 + staged 扫描）。`app/db/attachments.py`：`stage`（可预先指定 id——先文件后行）、`consume`（**单事务批量** CAS，失败回滚整批）、`get`/`list_for_thread`（`(created_at,id)` 升序＝"最先上传"唯一作者）、`discard_expired`（process-level，先标记后删文件的交接形状）。守卫：迁移测试从"v1/14 表"重钉为"v2/15 表"、seed/级联纳入 attachment、status 值集三方相等 + 拒绝插入三态；新 `test_db_attachments.py` 15 例（含 §8.2 签名的结构守卫）。architecture.md §表清单同步 15 张。见 §2 T14.2 行。

- **2026-12-14 r3.82**：**T14.3 ✅ —— 上传/读取通道**。新 `app/api/attachments.py`：`POST /threads/{id}/attachments`（multipart，流式 64 KiB 计数 ⇒ 超限 **413 `payload_too_large`** 且**不留行不留文件**；magic bytes 定 `image/*`，白名单外自报退 `application/octet-stream`；先文件后行、每条失败路径回滚字节；id 预先 mint ⇒ `stage(attachment_id=)` 兑现）+ `GET /threads/{id}/attachments/{aid}`（`Content-Disposition: attachment`、`Cache-Control: private, no-cache`、越权/缺失/错配 thread 同一 404 形状）。`python-multipart` 升为 pyproject 直接依赖。新错误类 `PayloadTooLargeError`（注册表守卫进册）；`AttachmentView` 进 gen-ts（538→548）；写面 `WRITE_ROUTES` 进册。见 §2 T14.3 行。

- **2026-12-14 r3.83**：**T14.4 ✅ —— staged 清理与孤儿对账**。新 `app/workspace/attachments.py`：`AttachmentHousekeeper.sweep()` 两趟（行驱动 TTL 过期→删字节；目录驱动对账→收孤儿，新鲜度豁免护住进行中上传，discarded 行免等待重试）+ sandbox 同形循环（间隔 `max(60, min(ttl/2, 3600))`，lifespan 开机同步扫一次、stop 先于 DB 关闭）。`AttachmentRepo.statuses_by_id()`（进程级第二例外，§8.2 守卫名单同步）；布局常量 `ATTACHMENTS_DIR_NAME` 收归 workspace 层单一作者，端点改引它。见 §2 T14.4 行。

- **2026-12-14 r3.84**：**T14.5 ✅ —— 消息消费附件**。`AttachmentRef{attachment_id}`（extra=forbid）定形 body；`RunAssembler.submit` 撤 422 stub，顺序定死 **校验(6b)→append+parts(9)→consume(9a)**（重复/未知/跨 thread/超额全在建行前拒绝；重放路径在 consume 之前返回，untouched ids 由 TTL 过期——不需要 release 补偿方法，absorbing 语义原样保住）；开局轮改由 `render_history([message])` 渲染（纯文本逐字节不变，在世=重放成为构造事实）；`_file_tag` 认 `workdir_path` ⇒ 附件自本片起即对模型文本可用；`UnsupportedFieldError` 失去最后一个生产者（类留册，注册表不变）。见 §2 T14.5 行。

- **2026-12-14 r3.85**：**T14.6 ✅ —— ModelMessage 图片通道与 Chat Completions list-parts**。`ModelImagePart{data_base64, media_type}`（base64 字符集 + `image/<subtype>` 双正则，是 data URL 插值前的最后一道形状门）；`ModelMessage.image_parts` 仅 USER 可携（`__post_init__` 拒绝其余三角色）；**成形偏离**：`content` 保持 `str` 而非改 parts 序列（计划原文），渲染器需要的恰是"一段文本 + N 张图"、`.content` 的几十处读者零波及。`to_chat_messages`：有图才发数组、空 text 段省略（部分兼容网关拒空 text part）、data URL 逐字段钉死；估算加 `IMAGE_TOKEN_COST=1024`/张（base64 永不按字符计）。见 §2 T14.6 行。

- **2026-12-14 r3.86**：**T14.7 ✅ —— render_history 图片规则与清点段**。决定与渲染分居两层：`ImageDecision`（XOR：part/reason 恰一）词汇与清单模板住 context.py，装配层 `_opening_image_decisions` 独占事实判断（能力门×出生快照、`(created_at,id)` 选取前 N、字节读取 + 超限复检、缺文件降级 `read_failed` 绝不 fail run）。`render_history` 增 `image_decisions`（按 message id 键控）：**无 decisions 的行一律 T4.1 文本形**——历史/steer/resume 不重挂图片自此是构造事实。`_attr` 补 `<` 转义（三处属性共享的防逃逸收口）。见 §2 T14.7 行。

- **2026-12-14 r3.87**：**T14.8 ✅ —— 前端上传与附件渲染**。`api.ts`：`uploadAttachment`（XHR——进度是 fetch 给不了的；FormData 边界不手写 Content-Type；envelope→`ApiFailure` 与 requestJson 同款）+ `attachmentUrl`；`useChat`：`upload`（bare `/chat` 先建 thread，与 send 同规则）+ `send(content, attachments)`（steer 分支不携带，§7）；Composer：chips 即选即传（uploading %/✓/failed，可移除，**error 阻塞发送**）、拖拽上传、`key=threadId` 重置；`transcript.ts` `PlainItem.attachments`（payload 窄化读取）+ `MessageRow` 缩略图（thread 作用域端点、`alt=名字`）与文件 chip（name·size）。web-check 全链绿（vitest **316**，+9）。见 §2 T14.8 行。

- **2026-12-15 r3.89**：**T14.8 跟进修复 —— bare `/chat/new` 上传后 chips 消失**（用户实测报告：后端建了 thread、附件也传成功，前端不显示；疑点正是 `/chat/new → /chat/<id>` 的地址变化，诊断坐实）。根因是双重的：① T14.8 给 Composer 加的 `key={activeId}` 在"上传使 thread 诞生、activeId 从 null 翻成 T"时触发**重挂载**，component-local 的 chips state 随之蒸发（文本框同罪）；② 在飞 XHR 的 `.then(setState)` 闭包指向已卸载实例，就算 chips 活着进度也无人接收。修复两层：chips 迁到**模块级 draft store**（`lib/attachDraft.ts`，`useSyncExternalStore` 订阅、按 owner=归属 thread 过滤、`adoptAttachDraft` 在 `useChat.upload` 建 thread 时收养在飞 chips——组件死store不死）；路由 `replace` **推迟到首条消息落库**（`chat.messages.length > 0` 才导航——"会话已开始"的诚实谓词，上传建 thread 不再中途换页）。见 §2 跟进节。

- **2026-12-15 r3.88**：**T14.9 ✅ —— M14 收官**。新 `test_api_attachments_e2e.py`：自带 config 树（出厂副本 + `image_models` 翻开）走真 HTTP 全链路——2 图 1 文上传 → 发消息 → 开局请求 2 image parts（base64 与上传字节逐一对账）+ 清单段 3 项各标去向 → 模型按清单路径 `read_file` 字节相符 → completed；**同 run 第二轮**图片随请求持续在场（无状态 API 的题中之义），**第二次 submit** 证明跨 run 历史退回 `<file>` 文本行、无清单无图。文档收尾：architecture §5 `attachment` 生命周期段 + §7 三行端点；`config/README.md` settings 行与"给模型开图片模态"改动清单一行；plan §7 上传响应回改 `thread_id` 第六键（唯一实现偏差）。见 §2 T14.9 行。

- **当前状态（2026-12-15，M14 收官）**：**73 / 92 TODO 完成**。M14 全部落地（T14.1–T14.9 ✅）；手动验收项留用户复跑（真服务传 2 图 1 文 → 转录 → 硬刷新一致）。下一项由用户圈定：按原序 **M11 T11.1**（MCP 配置层），T10.4b（`todo_write`）仍暂缓。跨里程碑欠账不变：② 信任区界线；③ T12.5 `enabled_tool_names`；④ T13.2 压缩账。M10 的 T10.4b（`todo_write`）经用户明示暂缓、未做。跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口；④ T13.2 接住"加载次数/正文每轮付费"的账（读 `run.params_json.config_version` + `dump` 的 `content_sha256`，不需要新列）。

## 2. 已完成 TODO 的实现与验证记录（M14）

### M14 T14.8 跟进：bare `/chat/new` 的 chips 必须活过 thread 诞生与路由迁移

- **症状（用户实测）**：新对话（`/chat/new`）还没发过任何消息时上传附件——后端日志显示 thread 建了、附件 staged 成功，但前端 chips 一闪即无（或根本不显示）；用户点破的方向（地址从 `/chat/new` 变成 `/chat/<id>`）正是根因的一半。

- **诊断**：T14.8 有两个各自成立的决定在 bare-`/chat` 上传这个点上相撞——① `upload` 必须先有 thread 才能传（端点是 thread 作用域的），所以**第一个附件会当场诞生 thread**；② Composer 以 `key={activeId}` 重挂载来防"换会话带走 chips"。于是上传的瞬间 `activeId` 从 `null` 翻成 T ⇒ key 变 ⇒ 重挂载 ⇒ component-local 的 `chips` state 蒸发（用户已敲的文本同罪）；`router.replace` 紧随其后可能再整页重挂载一次。更深一层：即便 state 活着，在飞 XHR 的进度/完成回调闭包指向的是**已卸载实例**的 `setState`——chips 会永远停在 uploading。
- **修复（两层，各自独立成立）**：
  - **`lib/attachDraft.ts`：chips 迁出 React state，住模块级 store**。staging 是"会话的事实"不是"组件实例的事实"：`{owner, chips}` 单一不可变快照 + `useSyncExternalStore`；owner = chips 归属的 thread（bare 期为 `null`）；`useChat.upload` 在 `createThread` 之后立刻 `adoptAttachDraft(T)`——在飞上传的回调打的是模块函数，组件换了几茬都打得中。composer 不再挂 `key`（托盘按 owner 过滤天然不串会话），文本框因此也不再被误杀。
  - **路由 `replace` 推迟到"会话已开始"**：谓词从 `chat.thread !== null` 收紧为 `&& chat.messages.length > 0`。原注释的语义本就是"由**首次发送**创建的 thread 在此落地"——上传建 thread 只是备料，不是会话开始；推迟后 staging 全程 URL 停在 `/chat/new`，没有任何重挂载。发送后行为与改动前逐字节一致（发送路径必然先落消息行）。
  - **owner 语义顺带钉住一个边角**：adopt 之后 chips 属于 T——用户中途离开再回 `/chat/new` 不再看见它们（也就不可能把 T 的 staged ids 发给新建的 T2 吃 `attachment_wrong_thread`），从侧栏打开 T 则 chips 重现、可正常发送。刷新页面丢托盘（模块态）是可接受的：staged 行由 TTL 收尸，与"草稿不落库"的既有姿态一致。
- **验证**：`attachDraft.test.ts` **8 例**（owner 过滤/一次性收养/空托盘不认领/异 owner 换托盘/定向 clear/patch 全生命周期含 ghost key 惰性/remove/订阅通知与**快照不可变**——`useSyncExternalStore` 的两个硬要求各有断言）；web-check 全链绿（vitest **324**，基线 316；tsc/eslint/prettier/build 全过）；gen-ts 无漂移（零线改动）；后端零改动。手动复验路径（留用户）：`/chat/new` 先敲文本再拖 2 图 → chips 与文本全程在场 → 发送 → URL 才变 `/chat/<id>` → 转录见缩略图。

### M14 T14.9：e2e 与文档 —— M14 收官，五片在真 HTTP 上对账

- **任务要求**：§9 T14.9 行——脚本化 provider 全链路（建 thread → 上传 2 图 1 文 → 发消息 → 断言 2 image parts + 清单段 3 项各标去向 → `read_file` 读附件字节相符 → 终态）；architecture/config README/plan 偏差回改；提交前隐私 grep。验收：`make test` 全绿、e2e 落 `service/tests`。

- **实现口径**：
  - **e2e 自带 config 树**（T9.3/T10.3 先例）：出厂副本 + `image_models: [deepseek-flash]` 一处显式替换（assert-then-replace，出厂文件漂移会炸在这里而不是静默测错姿态）。出厂 `image_models=[]` 本身有 `test_shipped_config` 钉着——"视觉部署是配置事实"这句话在测试结构里成立，而不是靠注释。
  - **上传时自报类型刻意撒谎**（`application/octet-stream` 罩 PNG 字节）：全链路必须证明的是嗅探说了算，测试恰好说了真话的证明不算证明。
  - **一个 e2e 钉住 ADR-016 的两半**：同 run 内第二轮请求里开局消息**仍带图**（无状态 API 下模型得持续看见用户给它看的东西——这不是"重挂"，是同一轮的上下文延续）；**第二次 submit**（真 HTTP、真历史重放）里同一行退回 `<file>` 文本行、无清单无 image parts。assembly 层已有同构用例，这里是它在完整栈上的复本——两层各钉一次是刻意的：单元层失败指认渲染器，e2e 层失败指认接线。
  - **清单地址与工具路径的闭环**：模型调 `read_file` 用的 path 逐字符取自清单行（`json.dumps({"path": notes["workdir_path"]})`），tool 结果里断言上传字节原文——"清单是模型调工具的地址来源"从设计句子变成可执行断言。
  - **文档三处**：architecture §5 加 `attachment` 生命周期段（两趟回收、consumed 永不删、两档可达性），§7 表加两行端点并扩 messages 行；`config/README.md` settings 行扩 `image_models`/`attachments.*`，改动清单表加"给某个模型开图片模态"一行（含降级语义与张数上限的指针）；plan §7 上传响应补 `thread_id`——这是 T14.3 落地时对计划的唯一形状偏差（客户端自查"传对了会话"用），收官对账时回改计划而非删字段。
  - **隐私 grep**（CLAUDE.md 文档纪律）：本里程碑全部文档/代码改动扫过——无主机路径、无 IP、无本机规格、无 registry 地址；测试里的 `test-key-not-a-secret` 是既有先例的假值。

- **验证**：全仓 hermetic `make test` **3133 passed, 1 skipped**（基线 3132，+1 = e2e 一例走完五片）；`make lint` 全绿（ruff/pyright 0 error）；`make config-check` 0 error；`make gen-ts-check` 550 行无漂移；`make web-check` 全链绿（vitest 316）。e2e 断言账目：2 image parts 的 base64 与上传字节逐一对账、media_type 全部 `image/png`、清单头 `<attachments count=3>`、三行 status 依次 `injected/injected/file`、`read_file` 结果含文件原文、第二次 submit 的历史行 `<file path="attachments/…` 且零图。**M14 九项全部落地**；留给用户的只有那条手感验收（真浏览器：传 2 图 1 文 → 转录缩略图/chips → 硬刷新一致）。

- **M14 整体交下去的账**（散在各片的汇总，避免收官即失忆）：
  - **T13.1（估算校准）**：`IMAGE_TOKEN_COST=1024`/张与清单文本（每行约 30 token 级）一起对表 provider usage。
  - **T13.2（压缩）**：带图开局轮被压缩后图片自然消失（摘要走文本）——压缩策略要不要为"图还在被引用"留 pinned 例外，在那里定。
  - **T13.4（配额）**：per-user 磁盘预算/workspace 总量告警（§12 部署复核项）；`live_count` 与附件无涉但同族闸门。
  - **T13.7（安全演练）**：附件面新增三个演练候选——上传洪水（staged TTL 是否追得上）、`workdir_path` 被模型改写后的渲染降级路径、GET 端点的属主矩阵；mid-walk 竞态支路（T14.4 覆盖率那 4 行）可选注入。
  - **T11.3（MCP image 结果）**：MCP 返回的图片归一化为文本是既定口径；若将来要进模态，`ModelImagePart` 与 `ImageDecision` 的形状已在，缺的只是"第二个生产者要不要过同一张能力门"的决定。

### M14 T14.8：前端上传与附件渲染 —— 传输选 XHR，chip 讲真话

- **任务要求**：§9 T14.8 行——Composer 附件入口（选择 + 拖拽、即选即传、chip 三态可移除、发送携带 ids 成功清空、上传中不许发空正文）；`transcript.ts`/`MessageRow.tsx` 把"忽略 image/file"换成真渲染（缩略图走 GET 端点带 cookie、文件卡 name/size）；gen-ts 再生成 + `tsc --noEmit` + vitest。验收：单测 + 手动（传 2 图 1 文 → 发送 → 转录渲染、刷新一致）。

- **实现口径**：
  - **上传用 XHR 不用 fetch**：多兆文件在慢线上唯一诚实的进度反馈来自 `upload.onprogress`，`fetch` 没有上传进度事件。其余全部镜像 `requestJson`：CSRF 头（非安全方法）、same-origin credentials、§7 envelope 解析成同一个 `ApiFailure`——UI 的失败分支不该为这一个端点重写一套。`Content-Type` 绝不手写（boundary 归 FormData）。测试注入面 = `vi.stubGlobal("XMLHttpRequest", FakeXHR)`，进度事件手触发（`fetchImpl` 那类既有接缝在 XHR 上的对应物）。
  - **error chip 阻塞发送**：计划只说"chip 可移除"，落地收紧——失败的附件**必须**被移除或重挑才能发。静默丢掉 error chip 发出去的是用户没写的那条稿子（挑了 3 个文件、发出去 2 个），这正是本里程碑反复拒绝的"礼貌谎言"。hint 行同步说清该做什么（remove × or pick again）。
  - **steer 永不携带附件**（§7）：running 时整个附件入口隐藏（📎 不渲染），`say` 的 steer 分支与 `no_active_run` 回落都把 attachments 定为空——回落那条尤其要说：run 恰好在点"note"后结束，这条消息变成新回合，但用户当时并没有为它挑附件；留在 staged 的自有 TTL 收尸（T14.4），不需要这里的任何补偿。
  - **上传先建 thread**（bare `/chat`）：附件必须属于一个 thread（路径与行都是），与 `send` 的首条消息建会话同一规则；不做"本地缓冲等 thread"——那会让进度条撒谎。
  - **`key={activeId}` 重置 Composer**：chips 是 thread 作用域的 staged 行，换会话不重置会把 `attachment_wrong_thread` 的 400 留给用户自己去撞。
  - **转录读法延续既有纪律**：payload 一律窄化不 assert（`attachment_id` 可能是 `null`——渲染成名字 chip 不渲染链接；`size` 非数字 → `?` 省略），`isImage` 以**存储的 media_type 前缀**为主、part type 为辅——缩略图端点对没了的文件诚实 404，`alt` 保底。图片 `<img>` 不加 token：同域 cookie 即凭证，GET 非安全方法外无 CSRF 面。
  - **线协议零改动**：`AttachmentView`/`AttachmentRef` 早在 T14.3/T14.5 进册，本片 gen-ts 无漂移（550 行）；UI 的事实源是 **parts**，不是模型可见的清单文本（清单只进模型——两个读者，两个视图，T5.3 分工的延续）。
  - **刷新一致性**：不做乐观气泡——发送成功即 `refreshMessages`（既有），chips 的落点是行，转录从行渲染 ⇒ live 与刷新同源的证明就是既有"history is rows"纪律，本片无需新机制。

- **验证**：web-check 全链绿——eslint、`tsc --noEmit`、prettier、`next build`；vitest **316 passed**（基线 307，+9：`api.test.ts` 4——URL 形状/编码、FakeXHR 全生命周期（multipart 字段、无手写 Content-Type、进度 0.5→1、201 解析）、413 envelope→typed failure、网络失败→`network_error`；`transcript.test.ts` 3——part 序收集、恶意/旧 payload 窄化成瘦 chip、无附件行空表；`messagerow.test.tsx` 2——缩略图 URL+alt+文件 chip、无 threadId 退化为 name chips 且 `formatSize` 两档）。后端零改动（`make lint`/config-check/gen-ts 复跑全绿）。**留用户复跑（手动验收）**：真服务起 web → 传 2 图 1 文 → 发送 → 转录渲染缩略图与 chips → 硬刷新比对一致（形状各有钉死用例，端到端手感需要一次真人过）。

- **交下去的账**：
  - **T14.9**：e2e 断言"请求含 2 image parts"直接走 `provider.current.seen` 的 `ModelRequest.messages[-1].image_parts`（T14.6 备好）；出厂 `image_models=[]`，视觉路径的 e2e 要自带 config 树（T9.3/T10.3 先例）。
  - **上传取消**：chip 的 × 现在只丢 UI 状态，不 abort 进行中的 XHR（staged 行由 TTL 收尸，无正确性问题，只有流量浪费）；若要做真 abort，`FakeXHR` 面要先加 `abort()` 且端点侧无半途清理——留给有需求时。
  - **附件数上限的前端镜像**：`max_per_message` 只有服务端拒绝（400 具名），chip 行不做本地预拦——一次拒绝的往返比两份要同步的配置便宜；若将来 settings 面加了更多附件策略再回头看这条。

### M14 T14.7：render_history 图片规则 —— 决定与渲染分居，历史不重挂成构造事实

- **任务要求**：§9 T14.7 行——ADR-016 两条口径 + 清点段的落点：本次 user 消息按 `(created_at,id)` 取前 `max_images_per_message` 张进模态（能力门 `image_models`），落选与所有历史回合一律 `_file_tag` 文本行；带附件必附清点段（含已进模态的图片——像素不带名字和路径）；字节读取失败降级 + note 码、绝不 fail run；在世开局轮与重放共用同一渲染器（逐字节守卫）。验收：3 张界限与上传序、清单逐条去向、敌意文件名不逃出结构、顺序一致性、缺失降级、逐字节守卫。

- **实现口径**：
  - **决定与渲染分居两层**：`ImageDecision{attachment_id, part|reason}`（XOR 形状，`__post_init__` 钉死）与清单模板住 context.py（渲染词汇的既有作者）；装配层 `_opening_image_decisions` 做全部**事实判断**——能力门与上限读 run 出生快照（invariant #6）、选取序 `(created_at,id)`、字节读取、超限复检。context.py 的零 I/O AST 守卫因此一字未动：渲染器只渲染 handed decisions，从不伸手拿字节。
  - **历史不重挂是构造事实，不是纪律**：`render_history(rows, image_decisions=…)` 按 message id 键控；只有 submit 为开局行传入 decisions，任何其它渲染（下一 run 的历史、steer、resume 重建）拿不到键 ⇒ 自动落回 T4.1 的 `<file>` 文本形。"忘了不重挂"这种事故在形状上不可表达（T14.5 把开局轮并进同一渲染器正是为这一步铺路）。
  - **两个序，两个主人**：选取序 = 上传序（`(created_at,id)`，ADR-016 的"最先上传"）；清单与 parts 的排布序 = 消息 part 序（调用者意图，T14.5 已定）。用例专门构造"caller 把新图排前面"证明 cap=1 时进的仍是旧图、而清单首行仍是新图。
  - **降级矩阵齐**：`model_not_vision`（门关）/ `over_cap`（超张）/ `read_failed`（文件没了、路径失效、或**上传后长大超过 max_file_bytes**——workspace 可变是 ADR-016 的前提，复检挡住"staged 时 8 MiB、发送时 800 MiB"的 base64 炸弹）；三者各有清单 status 词与 `images_skipped:<reason>:<N>` dropped 码（进 notes 通道），外加 `user:image:undecided`（装配漏决定的 bug 哨兵——降级为 file 行而不是猜）。
  - **`_attr` 补 `<` 转义**：清单把用户文件名带进模型可见文本，引号转义只保属性结构、不保标签结构——敌意名里的字面 `</attachments>` 对"唯一的解析者（模型）"仍是结构。转义加在 `_attr`（属性转义唯一作者）⇒ `<file>`、清单、`<untrusted source=…>` 三处同时收紧；既有钉死字节不含 `<`，零回归。
  - **清单形态**：`<attachments count=N>` 头 + 每项 `- name=… media=… bytes=… path=… status=…` + 尾——含 injected 项（模型看得见像素、看不见地址，清单是它下轮调 `read_file` 的唯一地址来源）；path 用 workspace 相对形（文件工具收的就是这个）。
  - **开局渲染的 dropped 码进日志**（run 上下文的事实，不是失败）：`opening-turn attachment notes` 一条 INFO，带 codes 与 run_id——params_json 的 notes 通道属于 build()，开局渲染不经它，日志是诚实的落点。

- **验证**：全仓 hermetic `make test` **3132 passed, 1 skipped**（基线 3121；+11 = context 渲染 7 例 + assembly 端到端 4 例）。关键用例：`test_opening_row_renders_manifest_and_injected_images`（清单**逐字节**断言，含 injected/over_cap/file 三种 status 同场）；`test_history_rows_never_re_mount_images`（同一行无 decisions ⇒ `<file>` 三连 + 零 image parts）；`test_gated_images_reach_the_model_and_history_stays_text`（真 bytes 进 `image_parts`、base64 对账；**第二个 run** 的历史里同一行退回文本形、无清单——端到端的"构造事实"证明）；`test_the_cap_picks_by_upload_order_not_part_order`（两个序各自钉死）；`test_a_missing_file_degrades_and_the_run_still_happens`（run 照常 completed）；`test_a_hostile_filename_cannot_break_the_manifest_structure`（引号/换行/`</attachments>`/`<system>` 全灭）；`test_image_decision_is_xor_and_closed`；确定性双渲染相等。T14.5 的两处旧断言随形态改口（开局轮 content 从 `<file>` 行变清单——同一渲染器的输出演进，非行为回归）。覆盖率：context **99%**、assembly **95%**（§10 门过）。`make lint` 全绿（pyright 0 error）；config-check 0 error；gen-ts **550 行无漂移**（渲染层不进线协议，前端零改动——它的活是 T14.8）。

- **交下去的账**：
  - **T14.8（前端）**：转录要渲染 `image`/`file` part（payload 五键已在 `MessagePartView.payload` 里，缩略图走 `GET /threads/{id}/attachments/{aid}`）；清单文本只进模型不进 UI——UI 的事实源是 parts，不是渲染文本。
  - **T14.9（e2e）**：验收行"断言请求含 2 image parts"现在可写——`provider.seen` 的 `ModelRequest.messages[-1].image_parts` 直接断言（T14.6 已备好观测面）；出厂配置 `image_models=[]`，e2e 需要自带 config 树（T9.3 skill e2e 的先例）或断言降级形。
  - **steering 注入口**（`loop._inject_steers` 的 `ModelMessage.user(note.content)`）仍纯文本——steer 无附件是 §7 口径；若未来放开，decisions 键控形状已支持按 message id 扩展。
  - **`IMAGE_TOKEN_COST` 与清单文本的水位账**：清单每行约 30 token 级、图片每张 1024——T13.1 校准估算时这两项一起对表。

### M14 T14.6：ModelMessage 图片通道 —— 最小侵入的形状偏离

- **任务要求**：§9 T14.6 行——`ModelMessage.content` 改 parts 序列、`to_chat_messages` 加 list-parts 分支（仅有图才发数组、纯 text 维持 string）、data URL 形状、ScriptedModelClient 可断言、估算不按 base64 字符计。验收：纯文本 wire 逐字节回归、混合 parts JSON 形状（MockTransport 钉）、Scripted e2e 绿。

- **成形偏离（对本行计划文字）**：`content` **没有**改成 parts 序列——新增并列字段 `image_parts: tuple[ModelImagePart, ...] = ()`。理由：渲染器真正需要的形状是"一段文本 + N 张图"（文本仍是单一字符串、图是附加物），而 `.content` 是 loop、steering、估算、事件预览、几十条断言的共同读面——改它的类型是全仓波及的 breaking change，换来的表达力本片一行都用不上。"deliberate breaking change for whichever milestone needs real image input"（model.py 缺口注记原话）兑现的是**语义**（多模态进场），不必然是**那一种语法**。线格式与计划逐字一致。

- **实现口径**：
  - **`ModelImagePart` 的两条正则就是 data URL 的防注入**：`data_base64` 必须裸 base64（字母表 + ≤2 个 `=`，拒空白/拒非 base64 字符），`media_type` 必须 `image/<subtype>`（拒参数、拒引号、拒大小写伪造）——transport 把两个值**逐字符插进 URL 字符串**，形状门因此住在值旁边而不是 transport 里（与 `TOOL_NAME_PATTERN` 住 model.py 同一纪律）。
  - **仅 USER 轮可携图**，`__post_init__` 在角色分支之外先行拒绝：system 是我们的文本、assistant 是模型自己的产出（它不能凭空产字节）、tool result 走文本通道（MCP image 结果归 T11.3 归一成文本）。允许第二个字节来源等于教渲染层信两处。
  - **数组形只在有图时存在**：`content or None` 的老形状一字未动，既有全部 wire fixture（M4 钉的 chunk 录制、T4.2 的 MockTransport 逐字节比对）零改动通过——"兼容网关不会处理 list content"这个部署现实永远碰不到本服务的默认路径。**空 text 段省略**：有的 OpenAI 兼容网关拒空字符串 text part，纯图消息不需要它（有独立用例）。
  - **估算**：`IMAGE_TOKEN_COST = 1024`/张固定值，`estimate_message_tokens` 在 chars/4 之外加项——base64 是编码不是文本，按字符计会让"一张上传"直接触发压缩水位，且让估算依赖一个模型从不以字符形式阅读的表示。1024 是对 small-tile 档的中间值猜测，只喂水位（T13.1 用真实 usage 校准的位置不变），从不参与计费口径。
  - **model.py 底部"deliberate gaps"注记同步改口**：缺口从"无多模态"窄化为"仅 user 轮图片"，并写明刻意不做的三样（音频/视频/文档 parts、assistant 轮图片、provider-URL 图片——data URL 是 OpenAI 兼容面唯一共享的形状）。

- **验证**：全仓 hermetic `make test` **3121 passed, 1 skipped**（基线 3116；+5 = model 形状 1、openai_client 线格式 3、context 估算 1）。关键用例：`test_image_part_shape_and_role_rules`（5 种坏 base64 × 5 种坏 media_type × 3 个角色拒绝逐一点名）；`test_image_turns_take_the_list_shape_and_text_turns_stay_strings`（**逐字典断言**混合消息的数组形 + 纯文本消息维持字符串形——两半在同一次投影里互为对照）；`test_an_image_only_turn_omits_the_empty_text_part`；`test_an_image_request_reaches_the_wire`（录制 fixture 的 MockTransport 走真 SDK create()，断言线上 JSON 的 image_url 字段）；`test_image_estimates_are_per_part_not_per_base64_char`（100 字节与 4 MiB 的 base64 估算相等、每张恰 +1024）。`make lint` 全绿（pyright 0 error——修掉一处 `**kwargs` 异构展开的类型错，改逐条显式构造）；config-check 0 error；`make gen-ts-check` **无漂移 550 行**（`ModelRequest`/`ModelMessage` 是内部 DTO，不进 WIRE——本片零线改动，前端无感）。

- **交下去的账**：
  - **T14.7（渲染规则）**：`ModelImagePart` 的生产者是它——从 `workdir_path` 读字节、`base64.b64encode`、`media_type` 直接取行上值（T14.3 的嗅探标签在这里第三次兑现价值：渲染层不需要再判类型，`image/*` 前缀即资格）；能力门（`snapshot.provider.image_models`）与 ≤3 上限都住渲染器，transport 与估算已就位、不需要再动。
  - **ScriptedModelClient 断言面**：`requests` 持 `ModelRequest` 原样，测试直接读 `message.image_parts`——T14.9 的 e2e 断言"请求含 2 image parts"就是这条路径，不需要解线格式。
  - **steering 注入仍纯文本**：`loop._inject_steers` 的 `ModelMessage.user(note.content)` 无图——§7 维持 steer 不接附件的既定口径，本片不动；T14.7 若给 user 行引入 images 参数，确认 steer 路径不受波及即可（它本来就走同一渲染器）。

### M14 T14.5：消息消费附件 —— 顺序即契约，行即真相

- **任务要求**：§9 T14.5 行——body 定形 `[{attachment_id}]`（保序）、`submit` 撤 `UnsupportedFieldError` 换具名校验、消费 + 写 `image`/`file` parts、幂等重放不双写、`GET /messages` 透出、`/steer` 维持不接。验收：正常消费写 part、重放不双写、未知/已占/跨 thread/跨用户各有具名码。

- **本片的决定（T14.2 交下的"跨 repo 原子性"账在此定夺）**：**顺序 = 校验(6b) → append+parts(9) → consume(9a)**，而不是反过来，也不是同事务——
  - 每个失败窗口都被安排成**可恢复的一侧**：校验拒绝发生在使用之前（一行不写）；append 失败/重放命中发生在 consume 之前（ids 留 staged，TTL 自然过期——于是**不需要** `release` 补偿方法，"终态吸收"的 §6 语义原样保住，这是顺序选出来直接省掉的整个 API 面）；剩下唯一能让 consume 失败的是 append 与它之间 TTL sweep 抢走一条 24h 老上传——以 conflict 上抛，run 诚实退役，**消息行留在原地作为记录**，其引用由渲染层降级说明（T14.7 的 note 路径）。反向顺序则要么需要第二个终态写者（release），要么让"已被消费的 id"出现在一条从未写成的消息后面——用户无法重试的卡死。
  - **开局轮改由行渲染**：`ModelMessage.user(content)` 换成 `render_history([message]).messages`。纯文本逐字节等价（有既有 byte-pin 用例群背书，全仓 3116 绿即证），换来的是"在世轮次等于它自己的重放"从纪律变成**构造事实**——T14.7 的图片/清单规则只需要住在一个渲染器里。
  - **parts 顺序 = 调用者顺序**，不是上传顺序：用户在 body 里排的是意图序；上传序另有其主人（`list_for_thread` 的 `(created_at,id)`，T14.7 按它取前 N 张）。两个序各有各的消费者，不合并。
  - **`type=image/file` 的判据 = 嗅探过的 `media_type` 前缀**（T14.3 的标签在此成为分派键）：`image/*` 只可能来自 magic bytes，谎报的 claim 到不了这里。payload 五键照 §6，`artifact_id` 留空。
  - **`_file_tag` 兼容 `workdir_path`**：tag 的模型可见形状（`<file path=… name=… media_type=…/>`）一字不变，只是认了新键——**附件自落库那一刻就对模型可用（文本引用 + 可开路径）**，图片模态是 T14.6/7 在这同一条渲染线上加的另一半，不是"附件功能真正上线"的那一半。
  - **拒绝面的 reason 码表**：`invalid_attachment_ref`/`duplicate_attachment`（值策略，body 归一化时）、`unknown_attachment`/`attachment_wrong_thread`/`attachment_consumed`/`attachment_discarded`/`too_many_attachments`/`attachments_not_wired`（装配层，具名 details 齐全）——§7 的"400 走具名 reason"从 steer 的先例推广到 messages。`max_per_message` 读 **run 出生那一代的快照**（invariant #6；用例专门造了 `max_per_message=1` 的 snapshot 证明值来自快照而非常量）。
  - **seam 形状**：`RunAssembler(attachments=AttachmentRepo)` 可选注入，`None` + 非空引用 = 具名 400（"半接线是 bug"的 T10.2 读法）；主装配像其他 repo 一样在 `build_runtime` 里持一份。
  - **`UnsupportedFieldError` 失去最后一个生产者**：类与 `unsupported_field` 码留在注册表（发布过的码不回收——errors 模块的"加值允许、改名禁止"纪律），`test_errors.py` 钉死表因此不动。

- **验证**：全仓 hermetic `make test` **3116 passed, 1 skipped**（基线 3109；净 +7 = assembly 面 1→5 例、API 消费面 +3 例，其中 `test_attachments_are_422_until_m6` 与 `test_typescript_codegen` 的 `unsupported_field` 样本各改口为形状拒绝/具名 400，非删除）。承重用例：`test_attachments_are_consumed_parts_written_and_the_model_is_told`（parts 形状 `[text,image,file]` 按调用序、payload 对账、consume 双确认、开局轮 `<file>` 行**逐字节断言**——引用属性经 `_attr` 转义引号的形状也被钉住）；`test_a_replayed_message_does_not_double_consume`（重放 202 不是 409，一次请求一次 consume）；`test_attachment_refusals_write_nothing`（五种坏形各报自己的 reason、零行零消费、随后普通消息照常）；`test_a_consumed_attachment_cannot_enter_a_second_message`（吸收态对用户可读）；`test_an_assembler_without_the_ledger_refuses_attachments_loudly`。gen-ts：`AttachmentRef` 进 WIRE，api.ts 548→550 行，`gen-ts-check` 零漂移；`make lint` 全绿（pyright 0 error）；config-check 0 error。覆盖率：assembly **95%**、api/messages **100%**、context **99%**、api/attachments 93%（§10 门全过）。

- **交下去的账**：
  - **T14.7 挂点已就位**：开局轮与重放共用 `render_history` ⇒ 图片规则（≤3、能力门、清单段）只需改这一个函数；`parts` 里 `attachment_id` 是它反查 `list_for_thread` 排序键的现成钥匙。
  - **`ModelMessage.user(content)` 的其余调用者**（loop 的 steer 注入、spawn 的 brief）仍走纯文本构造——它们没有附件，本片中刻意不动；若 T14.7 给 user 消息引入 parts 形状，steering 那条"两侧同一渲染器"的守卫要顺带覆盖 steer 行（它已有自己的用例，届时核对）。
  - **CLI/脚本调用方**：`submit(attachments=...)` 的形参从 `Sequence[Mapping]` 改成 `Sequence[str]`——全仓无其他调用者（grep 证实），未来 CLI 发消息若要带附件，直接传 id 列。
  - **同 key 异 body 的边角**（replay 命中但 attachments 与原行不同）：返回原行原 run（§7 的幂等语义），新引用的 ids 留 staged 自过期——比"拒绝一个自称为重试的请求"更符合幂等的定义；若将来产品要收紧成 400，改动点在 step 3 之后、consume 之前，有一处即可。

### M14 T14.4：staged 清理与孤儿对账 —— 两趟清扫，一个不变式

- **任务要求**：§9 T14.4 行——开机 + 周期 housekeeping 调 `discard_expired` 清 TTL 未消费的附件（文件+行），删除失败只记日志不阻塞，复用 sandbox housekeeping 的循环形状；不建 per-user 磁盘配额。验收：TTL 回收、consumed 永不删、目录残片一并回收。

- **实现口径**：
  - **两趟而不是一个循环**：行驱动（`discard_expired` 的 CAS 决定哪些字节归本次删）与目录驱动（扫描磁盘找"没有可行"的目录）回答的是两个不同的问题——前者"谁的 TTL 到了"，后者"崩溃窗口/用户删除级联留下了什么"。合成一趟就需要"每目录反查行"的 N 次读，且把行状态机拖进文件系统遍历的错误处理里。
  - **新鲜孤儿豁免是进行中上传的护身符**：T14.3 的写序"先文件后行"意味着每个上传都存在"目录已存在、行还要几毫秒"的窗口。孤儿只有在**内容 mtime 也过了 TTL** 时才回收——不是拍一个短宽限期，而是复用同一个 TTL：一个真有未来的上传不会晚于几毫秒被记账，一个等了整个 TTL 还没有行的目录永远不会有行了。mtime 取"目录与其直接内容较新者"，因为半写目录的 dir-mtime 可能旧于字节本身，守卫绝不能基于比字节更旧的证据开火。
  - **discarded 行免等待重试**：行吸收（CAS 成功）先于删文件，所以"行已 discarded、文件还在"只可能是删失败——这类目录不需要新鲜度判断（TTL 已服完），下一趟直接 `rmtree`。这让删失败自愈而不是变成永久孤儿。
  - **consumed 永不删**（验收那条负例是承重墙）：它的字节是用户拥有的 workspace 内容、它的行是 T14.7 清单的原料；按 mtime 的"老化"规则一旦覆盖 consumed 就把 ADR-016"文件跟随编辑"的承诺改成了"文件会被没收"。
  - **`statuses_by_id()` 是第二个 principal-less 方法**，守卫名单点名收编并写明非泄漏边界：只回 `{id: status}`（无 owner/thread/字节信息），唯一读者是进程内对账。选"返回状态映射"而非"返回 id 集合"正是为了 discarded 重试那一半——集合答不了"这个目录能不能删"。
  - **布局常量单一作者**：`ATTACHMENTS_DIR_NAME` 归 `app/workspace/attachments.py`，T14.3 端点的路径拼接改引它——写侧与扫侧漂移意味着清扫永远看不见真文件，这条线不能靠"两处都记得改"。
  - **循环形状照抄 sandbox**（start 幂等 / stop 取消 / 间隔 `max(60, min(ttl/2, 3600))` / sweep 异常吞进日志），但**开机第一趟同步跑在 lifespan 里**（先于第一个请求）：上次进程遗留的孤儿在本次开机就该没了，不等到第一个 interval。测试用注入 `sleep` 驱动（sandbox 的 FakeClock 空转注释同样成立）。

- **验证**：全仓 hermetic `make test` **3109 passed, 1 skipped**（基线 3094；`test_workspace_attachments.py` **14 例** + `test_db_attachments.py` `statuses_by_id` +1）。关键用例：过期 staged 行+字节+私有目录三连清（`expired/bytes_removed` 计数如实）；**consumed 老迈不动**（文件在、行在、报告全零）；新鲜孤儿豁免；老化孤儿连目录整体回收；discarded 残file 免等待重试；删失败 `errors` 计数且**不上抛**（行已 discarded，下趟自愈）；空 thread/area 目录塌缩；散文件与无 area 用户不误伤；loop 吞掉一次 `OSError` 后仍存活（"第二次 sleep 被到达"为证据）；间隔三档 3600/60/60。`make lint` 全绿（pyright 0 error）；`app/workspace/attachments.py` **97%**（4 miss = walk 中途目录消失的竞态支路，确定性测试造不出，留账不硬造）；config-check 0 error；gen-ts 无漂移 548 行（本片零线改动）。

- **交下去的账**：
  - **T14.9 部署文档**：开机 sweep 是同步 I/O——DATA_DIR 在网络盘上时 boot 会被目录遍历拖慢，`docs/deploy.md` 该提一句（或将来把首趟挪进循环第一次 sleep，一行改动，届时按实测定）。
  - **mid-walk 竞态支路**（覆盖率那 4 行）：目录在 `iterdir` 与 `stat` 之间消失的 OSError 分支——要钉死它需要 FS 层注入缝隙，收益配不上复杂度，留作 T13.7 安全演练时可选项。
  - 磁盘预算（per-user 总量告警）仍未建，账在 §12 与 T13.4，不动。

### M14 T14.3：上传/读取通道 —— 字节进 workspace，行跟着事实走

- **任务要求**：§9 T14.3 行——multipart 上传端点（属主校验、超限具名 413、magic bytes 嗅探、消毒文件名、T3.5 写入纪律）+ 读取端点；`python-multipart` 转直接依赖。验收：超限、嗅探对/自报误导、跨用户 404、恶意文件名只落消毒值、GET 字节与落盘一致，各有用例。

- **实现口径**：
  - **流式复制 + 计数**：64 KiB chunk 循环里累加并即时判限，超限抛 413——限的含义是"我们的写入被封顶"，不是"框架缓冲之后再看一眼"。httpx/Multipart 的 spool 与 §12 无关：留在原地的事实只有 workspace 那份，它由这条线封顶。
  - **写序 = 文件先、行后，失败全部回滚字节**。行指空文件会骗清扫器（T14.4 按行删文件）与渲染（T14.7 按 path 读字节）；文件无行则是孤儿——两个方向不可对称，所以选**可回收的那个**（T14.4 的目录对账收孤儿）。413/400/stage 失败三条路径全部 `unlink + rmdir`（`_discard`，尽力而为）。
  - **id 由端点预先 mint**，`stage(attachment_id=)`（T14.2 留的形参）在此兑现：路径内嵌 id（`attachments/<thread>/<id>/<name>`），行与字节共享一个地址；"先有路径还是先有 id"的鸡与蛋就此拆掉。PRIMARY KEY 兜住自撞（IntegrityError 直抛不粉饰）。
  - **路径里没有用户字符串**：thread id 过 `user_id_segment` 再进路径（纵深，不信任 DB 里的历史形状）；文件名 `_safe_basename` 折叠为单段 `[A-Za-z0-9._-]`（反斜杠也算分隔符、前导点剥掉、空名退 `file`）。**display_name 是数据不是地址**：原样（剥控制字符、封顶）保存，让前端与模型清单认得出用户的文件。测试教训一条：multipart 解析器对 `filename` 的归约（反斜杠取 basename、正斜杠原样）不是本端点的契约，断言只钉"路径分量永不为 `.`/`..`"这一侧。
  - **类型判定不信自报**：四条 raster 签名（png/jpeg/gif/webp 的 RIFF+WEBP 双段）嗅中才给 `image/*`——那是 T14.7 模态唯一信任的标签，客户端谎报 `image/png` 的文本字节只能落 octet-stream。自报可信白名单刻意窄：`text/*`（还要过 NUL 检验）+ json/pdf/xml 三个结构化文档；SVG **刻意不在**任何名单（文本携带脚本能力，连标签都不给）。
  - **读取端点是数据面**：`Content-Disposition: attachment`（永不 inline 渲染存储类型，浏览器嗅探无从谈起）+ `Cache-Control: private, no-cache`（workspace 文件可变，ADR-016 的题中之义）；四种"查无此件"（无 thread / 无行 / 非属主 / 行在字节没了）同一 404 信封——§8.2 的 indistinguishability，最后那条正是 ADR-016 承诺"历史跟随文件"的读侧形状。
  - **进册三处**：`PayloadTooLargeError`（413 新码，`test_errors.py` 的钉死注册表 + RAISERS 参数化同步）；`WRITE_ROUTES` 写面清单（该守卫的全部意义就是新写路由必须**有意识地**进册）；`AttachmentView` 进 gen-ts（前端 T14.8 的客户端类型第一天就是最终形状——§7 当年留 `attachments` 字段的同一逻辑）。
  - **测试基建的坑记一笔**：`GET /auth/me` 是 CSRF 签发点（auth.py 的三处 `new_csrf_token` 之一），测试里"先查 /me 再写"会把 sign-in 时的 token 洗成 stale ⇒ 403 假故障；helper `who()` 现在每次从 cookie jar 重读。

- **验证**：全仓 hermetic `make test` **3094 passed, 1 skipped**（基线 3083；`test_api_attachments.py` **10 例** + `test_errors.py` RAISERS 参数 +1）。关键用例：超限 413 且 `list_for_thread == []` **与** attachments 目录为空（回滚双侧都要真）；四类 raster 签名逐一嗅探；谎报三连（PNG 字节报 text/plain ⇒ image/png；ZIP 报 text/plain ⇒ octet-stream；SVG 报 image/svg+xml ⇒ octet-stream）；恶意文件名五连（`../..`、Windows 路径、内部 `..`、dotfile、裸 `..`）断言到"路径分量永不为 `.`/`..` + 尾段全 `[A-Za-z0-9._-]`"；GET 字节/头往返一致；用户手删文件后 404 与陌生人同形；同字节两传两行（无去重，ADR-016）；无 CSRF ⇒ 403。`make lint` 全绿（ruff check/format、pyright **0 error**）；`make config-check` 0 error；`make gen-ts-check` **无漂移，548 行**（+10 = `AttachmentView`）。

- **交下去的账**：
  - **T14.4**：孤儿目录（"有文件无行"的崩溃窗口）靠"列 `attachments/<thread>/` − 列行"对账回收——本片只保证失败路径不留孤儿，不保证崩溃路径不留；`discard_expired` 的调用方删的是"记录里的 workdir_path 所在目录"整体。（**r3.83 兑现**：对账带新鲜度豁免——本片"失败路径零孤儿"仍是崩溃窗口之外的那一半。）
  - **T14.5**：消息消费时 `max_per_message` 才执行（本片不设每 thread staged 上限，洪水由 TTL + 每文件大小封顶，§12 的磁盘预算账仍在部署复算里）；`unsupported_field` 的 422 撤除在 assembly 层，`app/api/messages.py` 头部那段"until M6"的 docstring 届时一起改口。
  - **若将来给附件做在线预览**：现在的数据面姿态是"永不 inline"（disposition 写死）；放开那一天要连带改缓存与类型策略，那是新的安全评审，不是删一行 header。

### M14 T14.2：`attachment` 表 + repo —— 第 15 张表，M14 的账本

- **任务要求**：§9 T14.2 行——迁移新 `attachment` 表（列见 §6）+ `app/db/attachments.py`（`stage`/`consume` CAS/`get`/`list_for_thread`/`discard_expired`）；结构守卫把 status 值集在 DDL CHECK 与 repo 常量两侧钉成相等。验收：生命周期 CAS、`(created_at,id)` 排序稳定、过期清理不误伤 consumed。

- **实现口径**：
  - **0002 是新文件，不是改 0001**——迁移历史不可变是 T2.2 立过的门（gap/删除/重命名全炸），守卫测试随之从"空库→v1、applied=[0001]"重钉为"空库→v2、applied=[0001,0002]"（`to_version == 1` 的三处硬编码逐一改口：inventory、repeat-noop、pool 端到端）。
  - **DDL 里钉住的两条 repo 语义**：① 配对 CHECK `(status='consumed') = (consumed_at IS NOT NULL)`（interrupt.resolved_at 的先例——"何时被消费"只存在于 consumed 行上，别处出现它是伪事实）；② `sha256` **没有** UNIQUE——去重是 artifact store 的语义（内容寻址、全局共享），附件的语义是"这个用户这个 thread 的这份文件"；两个用户上传同字节必须都能落行（有用例钉住"同 sha 两行合法"）。
  - **`consume` 是单事务批量 CAS**，这是本片最重要的形状：T14.5 的一条消息消费它的整列附件，逐条提交会出现"前两条已 consumed、第三条失败"的半消费——用户的字节被一条错误响应扣住且无法重试。批量 + 回滚让"半消费"在形状上不可表示（有直接用例：第三条撞自己 ⇒ 前两条仍是 staged）。CAS 谓词 `status='staged'` 照抄 M8 的吸收态纪律：重复消费是 ConflictError（ loser 不改写赢家的 `consumed_at`，有用例），批内重复 id 在第二次经过时撞上自己的 consumed 行 ⇒ 同一场冲突，一个事务内可见。
  - **`stage` 收可选 `attachment_id`**：落盘路径内嵌 attachment id（`attachments/<thread>/<id>/<name>`），而写文件在记行**之前**（行指空文件是谎，孤儿文件是残片——前者更糟）；若 id 只能由 repo 生成，调用方就永远无法先算出路径。预取 id 把"一个 id 一个地址"还给调用方，PRIMARY KEY 兜住 replay 自己半写的 bug（IntegrityError 直抛，不粉饰）。
  - **读面只有一个顺序作者**：`list_for_thread` 升序 `(created_at, id)`——§6 那句"最先上传"的读法自此住在这条 SQL 里，T14.7 取前 N 张、T14.5 校验引用顺序都读它；越权 thread 一律空表（user_id 列直接谓词 + thread 谓词，§8.2 的 absent）。
  - **`discard_expired(cutoff)` 无 principal**，照抄 `InterruptRepo.expire_overdue` 的既有例外理由（清扫者不知道是谁的 composer 半途而废）；返回的记录带 `workdir_path`，交接形状定死为**先标记后删文件**（行吸收 discarded 后再不会有两个清扫者抢同一行；删文件失败只是日志，T14.4 落地）。lexicographic ISO 比较的一秒级不精确与 `expire_overdue` 同款成文（日级 TTL 上是噪声）。
  - **§8.2 防呆本片自带**：一条签名守卫枚举 repo 公开方法——除点名豁免的 `discard_expired` 外必须 principal-first 且无 `user_id` 形参；将来加无 principal 的方法必须显式进豁免名单。

- **验证**：全仓 hermetic `make test` **3083 passed, 1 skipped**（基线 3067；新文件 `test_db_attachments.py` **13 例** + `test_db_migrate.py` **净 +3**——status 值集相等、分区、闭合集/配对/无去重三拒一例；另 seed 与级联两例内部纳入第 15 张表，不加行数）。关键用例：`test_consume_batch_is_all_or_nothing`（回滚那半是本片的承重墙）、`test_consume_is_cas_and_absorbing`（赢家 `consumed_at` 不被败者改写 + 批内自撞）、`test_discard_expired_only_old_staged`（等值 cutoff 的包含边界、consumed 不误伤、absorbing 不重复认领）、`test_stage_honors_a_precalled_id_and_unique_catches_replay`、`test_stage_validates_the_shape_before_the_db`（15 种坏形：NUL/前后空白/大写 sha/bool size/绝对路径/`..` 段各点名）、`test_repo_method_signatures_are_principal_first_or_named_maintenance`。迁移守卫三向钉死：DDL CHECK == `ATTACHMENT_STATUSES`、分区不相交、`status='queued'` 插入被拒 + 配对 CHECK 两种伪形被拒。`app/db/attachments.py` **99% 语句覆盖**（138 语句 miss 1——`consume` 事务内 `rowcount != 1` 的防御分支，单写者下设计不可达，与既有 repo 的 assert 同类）。`make lint` 全绿（ruff check/format、pyright **0 error**）；`make config-check` 0 error（本片不动配置）；`make gen-ts-check` 无漂移 538 行（repo 层无线改动）。`docs/architecture.md` 表清单同步 15 张。

- **交下去的账**：
  - **T14.3（上传端点）**：写序定死为**文件先、行后**（`stage` 失败 ⇒ 删除刚写的文件；崩溃窗口留下"有文件无行"的孤儿 ⇒ 目录对账归 T14.4，本表的 discard 扫描救不了它）；`attachment_id` 由端点预先 mint；`display_name` 与落盘 basename 的消毒规则在端点层做（repo 只挡空/超长/NUL）。
  - **T14.4（清扫）**：`discard_expired` 返回记录后调用方负责删目录（含 `workdir_path` 所在 attachment 目录整体）；孤儿目录（无行的 `attachments/<thread>/<id>/`）需要"列目录 − 列行"的对账，这是它自己的一条用例；per-user 磁盘预算仍未建（§12 已记部署复核账）。（**r3.83 兑现**：两趟清扫 + 新鲜孤儿豁免 + discarded 免等待重试；磁盘预算仍留 T13.4 同族。）
  - **T14.5（消费）**：批量 `consume` 的异常语义就是端点的 400 映射表——`NotFoundError`→未知/跨用户（与不存在同形）、`ConflictError`→已被占；消息 part 写失败必须与 `consume` **同一个事务性期望**（跨 repo 的原子性做不到 ⇒ 顺序设计要补：先 consume+写 part 同事务不可行时，宁可 part 失败后把 consumed 行留在原地并在响应里如实报告，还是给 consume 加回滚补偿——T14.5 决定并写进记录）。
  - **T14.7（渲染）**：顺序读 `list_for_thread(staged/consumed 皆可)`，按 `(created_at,id)` 取前 N 张图片；`workdir_path` 是 `/work/` 拼接的唯一来源，别从 display_name 反推。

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
