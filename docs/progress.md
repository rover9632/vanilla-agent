# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M17 工作区浏览页）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M11、M14–M16）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M17）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。
> M16 各节与 r3.105–r3.107 计划外记录已随 M17 开启入档，见 `progress-history.md`。

- **2026-12-23 r3.108**：**M17（工作区浏览页）插入计划**并即刻实施 T17.1（用户诉求：一个用户可直接访问自己工作空间的页面——即 §7 表里只有规格、从未落地的 `/workspaces/current` 一族）。定案进 `plan.md` §9 M17 节：范围=**只读**浏览/预览/下载 + 沙箱状态/重置（不做上传/编辑/重命名/删除，不做 SSE 实时刷新，手动刷新）；页面为独立顶层 `/workspace`（文件管理器式），不共享 chat Sidebar、与 `/chat` 互有 `<Link>`；状态源=沙箱活缝（DB `workspace` 表今天无写者，不读不写）；reset=停容器+清空 workspace 文件、**保留顶层 `attachments/`**（ADR-016 把附件生命周期交给 housekeeper 独占，消息历史每轮重读那些字节）；`/file` 恒 `Content-Disposition: attachment` + `nosniff`（HTML/SVG 永不内联渲染）；预览上限 512 KiB 代码常量、超限 413 不截断；列表按目录懒展开 + keyset 分页（≤200/页）；读路径 `ensure=False` 永不建目录；escape/缺失同一 404、错误零宿主路径（§8.6）。
- **2026-12-23 r3.109**：**T17.1 ✅**。`Sandbox` 协议加 `state()`/`stop()` + `SandboxState{state, container_ref}`（只带 substrate 事实：image/network/TTL 属部署配置，API 层从活快照读，缝里存副本=制造第二个作者）。fake 侧新增"容器台账" `_containers`：`release`=detach 与 `stop`=death 自此可分（此前 fake 只有会话账本，答不出"释放后容器仍活着"）；容量闸刻意维持数 `_live`（收紧成 docker 舰队视角不是本片的题）。docker 侧 `state`=`_discover` 标签账本读、`stop`=`_stop_remove`+reconcile 同款清账（网络档非 `none` 才 sweep）。见 §2 T17.1 行。

- **2026-12-23 r3.110**：**T17.2 ✅**。图片 magic 表与嗅探头从 `api/attachments.py` 提为 `app/workspace/media.py`（`IMAGE_SIGNATURES`/`sniff_image_media_type`/`SNIFF_HEAD_BYTES` 逐字节照搬 + 新 `guess_media_type` 保守扩展名表）；attachments 改 import，行为不变（既有 sniff 用例零改动全绿）；client claim 白名单刻意留在上传侧（workspace 无 claim 可权衡）。见 §2 T17.2 行。
- **2026-12-23 r3.121**：**T17.11 ✅ —— M17 收官**。architecture §7 与 plan §7 的 `/workspaces/current` 行按落地口径改写为五行（状态源=活缝、files keyset、preview 证据定 kind + 413 不截断、file 恒 attachment+nosniff、reset 保留 `attachments/` 与零 DB 写）；全门禁绿（lint/hermetic/web-check/docker 81 例）；doc 隐私 grep 零命中。
- **2026-12-23 r3.120**：**计划外条目 —— 浏览页/侧栏 UI 微调（用户直接指令，两笔提交）**。① workspace 左栏 `18rem→30rem`、截断名加 `title` 悬停（长文件名可读性）；② chat 侧栏导航重排：`New chat`（✎）与 `Open workspace`（▤，原页脚 "Workspace files" 挪位改名）成整宽平贴双按钮块置于线程列表上方，平贴侧栏底色 hover 加深、内容左对齐、字号 `text-sm`（比 13px 会话标题略大），品牌名调至 `text-base`，头部只留品牌+waiting 徽章、页脚回归 email+sign out。（状态条 ready 态 refresh 摘除随 T17.10 提交，见其记录。）落点：`app/workspace/page.tsx`、`Sidebar.tsx`、`WorkspaceFileTree.tsx`；`make web-check` 每笔全绿。
- **2026-12-23 r3.119**：**计划外条目 —— `_discover` 的 `--quiet`×`--format` 互斥 bug（用户手测抓到）**。用户报告"容器在跑但页面显示 stopped"：实测 `docker ps --quiet --format …` 时 docker **忽略 format 只回 ID**（stderr 一行 WARNING），`_discover` 于是把每个容器的 state 解析成空串 → 一律映射 `stopped`。该 bug 自 T6.4 潜伏：`ensure` 的复用分支对非 running 做 `docker start`（对运行中容器是幂等 no-op），行为无差；`reconcile` 走 json 格式的 `_managed_ps` 不受累；T17.1 的 hermetic 桩测钉的是"回 `id state` 格式"的**假设**而非 argv 契约，真 daemon e2e 又尚未跑过。修复=`_discover` 摘掉 `--quiet`（format 本就限定了输出）；回归钉两层：hermetic argv 契约用例（断言 discovery argv 含 `--format` 且**不含** `--quiet`/`-q`——桩测永远抓不到这类"两个都对、合起来错"的配对 bug，只能钉配对本身）+ 真 daemon `test_state_and_stop_round_trip` 实测绿。见 §2 同名记录。
- **2026-12-23 r3.118**：**T17.10 ✅**。Reset 对话框 + 结果流：`ResetWorkspaceDialog`（presentational，五相位渲染；确认卡点名"清什么/停什么/留什么"、sending 全控件禁用+scrim 不可关、done 卡引用服务端 `removed_entries`/`container`/`kept` 原文、failed 卡可直返 confirming 重试）；页面持有 `nextResetPhase` 相位与**唯一一次 POST**（confirm 按钮触发、非 effect），成功后 status+tree 双刷；头部加 `reset…` 按钮。状态机补一条转移：`failed --ask--> confirming`（确认已给过一次，再走一遍是戏）。见 §2 T17.10 行。
- **2026-12-23 r3.117**：**T17.9 ✅**。预览面板：`useWorkspacePreview`（**按 path 键控**的结果/失败存储——换选时旧路径的迟到响应永不涂新面板）、`WorkspacePreviewPane`（`classifyPreview` 六类各达唯一渲染器：markdown→`<Markdown>`、code→`CodeBlock`、text→`<pre>`、image→`<img src=workspaceFileUrl>`、html·svg→web-asset 下载卡、binary→下载卡、413→超限卡；失败=红条+retry；空文件是空视图不是失败）。见 §2 T17.9 行。
- **2026-12-23 r3.116**：**T17.8 ✅**。文件树面板：`useWorkspaceTree`（每目录 attempt 戳、展开态**派生**自 URL∪用户 toggle 而非 effect 同步——两条 react-hooks 规则逼出的正确形状，成文在模块头）、`WorkspaceFileTree`（递归 presentational：dir=toggle 按钮、file=`<Link href="?path=">`+⬇、symlink/other=inert）、页面接 `useSearchParams`（Suspense 包裹）、头部 Refresh=status+树双刷、窄屏单栏按 `?path=` 切换、`← files` 清串。见 §2 T17.8 行。
- **2026-12-23 r3.115**：**T17.7 ✅**。前端地基：顶层 `/workspace` 页（自有 chrome，session 门 + unreachable 屏同 root 指路页；`← Chat` 与 Sidebar 页脚 `Workspace files` 双向 `<Link>`）、`lib/api.ts` 五包装（`getWorkspaceState`/`listWorkspaceFiles`/`getWorkspacePreview`/`resetWorkspace` + 纯串 `workspaceFileUrl`）、纯模块 `lib/wstree.ts`（折叠分页/深链祖先/classifyPreview 分诊/formatSize/reset 状态机/sandboxTone）、`useWorkspaceState`（克隆 useCapabilities 的 stamped-race 形状）、`WorkspaceStatusBar`。两栏占位待 T17.8/T17.9 填。见 §2 T17.7 行。
- **2026-12-23 r3.114**：**T17.6 ✅**。`POST /workspaces/current/reset` 落地（`WorkspaceResetView` 入 WIRE，`api.ts` +6 行）：stop 先行（活容器可在清扫中途重建文件），基底故障不挡扫（`container=unknown` 而文件照清）；`_wipe_dir_except` 纯 walker——symlink 删链本身（`os.unlink` 永不跟随末段）、目录自底向上 rmdir、深度帽 64 处**整枝停手**（未知形状上部分拆除比诚实拒绝更糟）；顶层保留 `attachments/`（行与字节都归 housekeeper，ADR-016），零 DB 写；`WRITE_ROUTES` 入册（运行时事实写、名不含禁词，守卫原样通过）。见 §2 T17.6 行。
- **2026-12-23 r3.113**：**T17.5 ✅**。`GET …/preview` + `GET …/file` 落地（`WorkspacePreview` 入 WIRE，`api.ts` +9 行）：kind 判定证据优先——magic 定 image（尺寸/名不限，字节走 `/file` 常数内存）、head NUL/UTF-8 解码失败定 binary、其余 text（`utf-8-sig` 剥 BOM，整份或 413 绝不截断）；`/file` 恒 `attachment` + `nosniff` + `private, no-cache`（HTML/SVG 无内联路径）；S_ISREG 门在 open 之前（fifo=挂死即拒绝，400 挡下）；读盘经 `asyncio.to_thread`（fs.py/artifacts.py 同形，ASYNC230）。见 §2 T17.5 行。
- **2026-12-23 r3.112**：**T17.4 ✅**。`GET /workspaces/current/files` 落地（`WorkspaceFileEntry`/`WorkspaceFilePage` 入 WIRE，`api.ts` +14 行）：门=fs 工具 `list_dir` 同一扇门（`resolve(include_root=True)`）；caller 拼写先 `posixpath.normpath` 规范化，echo 与子路径同一规范形（UI map key 不分叉）；坏 cursor 解码**先于一切早退**（空目录也不能吞掉"截断 URL"信号，测试钉住）；缺失→404 家族、既有文件→400（自己的字节没有 oracle 要藏）。见 §2 T17.4 行。
- **2026-12-23 r3.111**：**T17.3 ✅**。新 `app/api/workspaces.py`（工厂 `build_router(data_dir, get_sandbox, get_limits)`，§7 状态端点 `WorkspaceStateView` 落地并挂 main.py）；状态读**活缝**、配置事实读活快照（与 reload 姿态同源）；`build_runtime`/`create_app` 增测试专用 `sandbox` 注入参（`client_factory` 同理成文；注入的 double 经 isinstance 收窄自动退出 docker-only 的 reload/reconcile/housekeeping）。见 §2 T17.3 行。

## 2. 已完成 TODO 的实现与验证记录（M17）

### M17 T17.11：文档收口 + 全门禁 —— M17 收官

- **任务要求**：§9 T17.11 行——architecture/plan §7 端点行按落地口径改写、勾选计数、progress 记录、隐私 grep、全门禁。
- **文档改写**：两处 `GET/POST /workspaces/current(...)` 单行 → 五行，口径要点全部成文——状态源=沙箱活缝（DB `workspace` 表无写者，不读不写）、files 的 keyset 游标与 404 家族、preview 的"证据定 kind + 413 不截断"、file 的"恒 attachment + nosniff = 服务源无内联渲染路径"、reset 的"stop 先行 + `attachments/` 保留（ADR-016）+ 幂等零 DB 写 + 并发重建的已知边界"。§7 表自此与实际路由逐字对齐（r3.108 之前那行是设计占位，语义已在实现中演进——旧句"reset 只清容器与临时状态"随本次改写退役）。
- **门禁结果（收口时点全绿）**：`make lint`（ruff/pyright 0 error、config-check 0 error + 既有 2 warning、gen-ts 无漂移 589 行）；`make test` hermetic exit 0；`make web-check`（vitest 399 例 19 文件、eslint、`next build`）；**`make test-docker` 81 例全绿**（真 daemon；此前 `TestReconcile` 两例的环境性失败随在线受管容器被 idle TTL 回收而消失——容量按 label 全局计数是 ADR-005 设计，跑 docker 套前确保无残留受管容器这条纪律在册）。doc 隐私 grep 零命中（无宿主路径/用户 id/容器 id/镜像仓库地址）。
- **M17 里程碑状态**：T17.1–T17.11 全部 ✅（95/109）；计划外两条在册（r3.119 `_discover` 修复、r3.120 UI 微调）。开 M12 时按维护规则 3 把本里程碑各节移入 `progress-history.md`。

### r3.119 计划外：`_discover` 摘 `--quiet` —— 运行中的沙箱不再被报成 stopped

- **病因**（用户手测报告：容器在跑、页面 stopped）：docker CLI 的 `--quiet` 与 `--format` **互斥且 quiet 赢**（仅 stderr 警告），`_discover` 的输出解析 `partition(" ")` 拿到空 state，`state()` 的 `"running" if status == "running" else "stopped"` 于是恒走 stopped 分支。
- **为什么潜伏到 M17**：三个消费者里两个免疫——`ensure` 对"非 running"的动作是 `docker start`（运行中容器上幂等 no-op，结果无差）；`reconcile` 走 `_managed_ps`（json、无 quiet）。只有 `state()` 把这个词**放到页面上**，谎言才可见。测试侧：hermetic 桩返回的是"我们以为 docker 会给的格式"，e2e 的 round-trip 用例（能抓住）在 T17.1 时留给 `make test-docker`，未跑。
- **修复**：`_discover` 的 argv 摘掉 `--quiet`（`--format "{{.ID}} {{.State}}"` 本就限定输出列）；docstring 成文互斥事实与潜伏史。`_gate_capacity` 的 `--quiet`（无 format、只数行）**不动**——那里 quiet 是正确用法。
- **回归两层**：① hermetic argv 契约（`test_discovery_argv_never_pairs_quiet_with_format`）：桩测抓不到"各自都对、配对才错"的 bug，钉的就是配对本身；② 真 daemon `test_state_and_stop_round_trip` 实测绿（absent→ensure→**running**→release 仍 running→stop→absent）。全量 e2e 中 `TestReconcile` 两例失败经 stash 对照验证为**环境性**（在线服务的受管容器占全局容量槽，ADR-005 按 label 全局计数；与 M16 T16.2 首轮同型），非本改动引入。
- **教训入册**：对"外部 CLI 的 flag 语义"的桩测钉的是假设不是事实——凡 argv 配对有互斥/覆盖关系的，契约要钉在 argv 本身；真 daemon 用例是这类 bug 的唯一终审，M17 收尾（T17.11）必须跑 `make test-docker`。

### M17 T17.10：Reset 对话框 —— 同意是对事实清单，不是对"重置"一词

- **任务要求**：§9 T17.10 行——确认模态（文案点名清什么、`attachments/` 保留）、单次发送、结果呈现、成功后全量刷新。
- **实现**（`web/`）：
  - **`ResetWorkspaceDialog`**（presentational；相位机在 `wstree.ts`、API 调用与刷新在页面）：`idle` 渲染 null；`confirming` 卡片三条事实——删根下全部文件（不可恢复）、停沙箱容器（在飞工作终止；运行中会话可能事后重建文件=已知边界原文）、**留 `attachments/`**（上传附件与消息历史指向的文件不伤）；`sending` 两个按钮 disabled + scrim onClick 摘除（DOM 与状态机双保险的单次发送）；`done` 引用服务端数字原文（`removed_entries`/`container`/`kept.join(", ")`——kept 用服务端的词不用本地副本）；`failed` 具名错误 + `try again`（**failed --ask--> confirming** 直返：确认给过一次，再弹一遍是戏；done 不允许 ask 重入，需重新开对话框）。
  - **页面接线**：`resetPhase/resetResult/resetError` 三个 state；`confirmReset` 从 confirm 按钮触发（永不在 effect 里发 POST——双发防线是状态机+DOM，不是标志位）；成功回调里 `status.retry()` + `tree.refresh()` 双刷（结果卡背后树与沙箱徽章同时翻新）；头部 `reset…` 按钮 ask 前清空上次 result/error。
- **验证**：`reset-dialog.test.tsx` 静态标记 6 例（idle 零渲染、confirming 三事实齐、sending 恰两处 disabled、done 引用 42/stopped/attachments、failed 具名与兜底文案）；`wstree.test.ts` 状态机补 failed→confirming 与 done 拒绝 ask 两条。`make web-check` 全绿（vitest 399 例 19 文件、eslint 0、`next build` 通过）。手测真页面（真删一轮 + 附件存活）留用户，与 M17 收尾冒烟清单合并（T17.11）。

### M17 T17.9：预览面板 —— 六类分诊各达唯一渲染器

- **任务要求**：§9 T17.9 行——markdown/code/image 分诊渲染，html·svg·binary·超限走下载卡片。
- **实现**（`web/`）：
  - **`useWorkspacePreview`**：与 `useWorkspaceState` 的 stamped 形状不同处在于**键控对象**——result/failure 各携带自己那次 fetch 的 path，只有 `path === 当前选中` 才算 live：换选是本页的常态事件，旧路径的迟到响应必须永不涂新面板（effect teardown 的 `live` 旗标管反方向：卸载即哑）。失败存 `ApiFailure.status`——413 不是要道歉的失败，是"这文件超预算"的事实，分类器要靠它落超限卡。
  - **`WorkspacePreviewPane`**：头部只显具名类型字段（basename/size/mtime/download——workspace 相对路径留在 URL 里，画布上不出现，与树同一拼写纪律）；主体按 `classifyPreview` 分派六路，**没有一路把文件内容注入 markup**：markdown 走 `<Markdown>`（react-markdown 无 `rehype-raw`，文件里的 `<img onerror>`/`<script>` 以文本呈现——测试用对抗性正文钉住）；code 走既有 `CodeBlock`（扩展名作语言签）；纯文本 `<pre>`；image `<img src={workspaceFileUrl}>`（cookie-authed、attachment 字节在 `<img>` 里正常渲染，MessageRow 先例；`<Image>` 不适用成文注释——原字节预览不要优化器回合）；html/svg 走 **web-asset 下载卡（连源码视图都不给）**、binary 走普通下载卡、413 走超限卡；其余=红条+retry。空文件=空视图（text-class 判定看 `view.data !== null` 而非 text 真值——`""` 是合法内容不是失败）。
  - **页面**：右栏占位替换为 `<WorkspacePreviewPane path={selected} view={preview}/>`，窄屏"← files"保留。
- **验证**：`workspace-preview-pane.test.tsx` 静态标记 9 例（头部三件+下载 URL、markdown 解析且对抗正文零注入、code 语label、**空文件不混入失败条**、image 指 `/file`、413→超限卡、binary vs html·svg 两种下载卡文案分家、失败红条+retry、loading `aria-busy`）。`make web-check` 全绿（vitest 392 例 18 文件、eslint 0、`next build` 通过）。

### M17 T17.8：文件树面板 —— 展开态派生自 URL，fetch 编排带戳

- **任务要求**：§9 T17.8 行——懒展开、load-more、三联、深链预展开、下载入口、窄屏切换。
- **实现**（`web/`）：
  - **`useWorkspaceTree`**：每目录一个 attempt 戳（`attempts.current[dir]`），晚到的 fold/mark 只在自己仍是最新尝试时才落账（useChat/useCapabilities 的同款守卫，按目录并行所以要一份/dir）。三个形状决定都由 react-hooks 编译期规则逼出并成文在模块头：**展开态是派生**（`mergeExpanded(expandAncestors(selected), toggled)`——URL 是输入不是要镜像的状态，effect 不再写 expanded）；**所有 setState 走微任务/回调**（连 markLoading 都挪进 `Promise.resolve().then`，同步 setState in effect 是被禁的形态）；种子 effect 只 `load` 未问过的目录（`undefined`=never asked），随 `dirs` 重跑但收敛。`refresh` 重刷 root+全部展开目录，`retry` 单目录重取、不动展开。
  - **`WorkspaceFileTree`**（presentational 递归）：dir 行 = toggle `<button aria-expanded>`（展开是本地态，不进 URL）；file 行 = `<Link href="/workspace?path=…">`（导航=Link 教义，prefetch/中键免费）+ `download` 属性锚点走 `workspaceFileUrl`；**symlink/other 行 inert**（目标串服务端从不发、链接字节不由树行发起）。三联按 Sidebar 家样式：loading 保留旧行加 `aria-busy`、failed=旧行+红条 retry、空=root 说"nothing here yet — files the agent works on land here"子目录说"empty"。`next_cursor` 行 = load-more 按钮（loading 中不重复出现）。选中行高亮 `bg-stone-200`。
  - **页面接线**：`useSearchParams` 读 `?path=`（Suspense 包裹——静态壳不能在无界 searchParams 读取下生成，fallback 就是门本来的一帧 loading）；头部 refresh = status.retry + tree.refresh 双刷；Reset 按钮刻意**缺席**到 T17.10（没有确认对话框的破坏性按钮=半个决定都不该上屏）；窄屏按 `selected` 切树/预览单栏，预览列暂显"文件名 + download"（分诊在 T17.9 填）。
- **验证**：`workspace-file-tree.test.tsx` 静态标记 6 例（三种 kind 的 affordance、展开嵌套、failed 保旧行+红条、empty≠failed≠loading 三不相混、load-more 出现、选中高亮 + **无宿主路径可从渲染出现**）；`mergeExpanded` 并入 `wstree.test.ts`（链接祖先默认开、用户 toggle 双向覆盖、根不可折叠）。`make web-check` 全绿（vitest 383 例 17 文件、eslint/tsc/prettier、`next build` 通过）。深链落位手测留用户。

### M17 T17.7：前端地基 —— `/workspace` 页、api 包装、纯逻辑模块

- **任务要求**：§9 T17.7 行——顶层独立页 + 双向链接 + api.ts 五包装 + 纯模块 `wstree.ts` + `useWorkspaceState` + 状态条。
- **实现**（`web/`）：
  - **页面** `src/app/workspace/page.tsx`（`"use client"`，无 layout）：`useSession` 门——`anonymous` 经 `router.replace("/login")` 跳登录（**不用** `window.location.assign`：eslint `no-location-assign` + 与 root 指路页/Sidebar 登出同源，且 T5.5 记的 `router.push` 楔死只针对换 thread 撞终态帧爆发，这里无流可撞），`unreachable` 给诚实的"服务不可达"屏（不把"读不到"演成"你没有文件"）。头部自有 chrome：`← Chat` + Workspace 标题、session email + sign out（失败则留在原地不假装登出，同 Sidebar 规则）。`md+` 双栏 grid（`30rem 1fr`），左右各一 `aria-label` 的 section，T17.8/T17.9 填。
  - **双向链接**：页内 `← Chat`；`Sidebar.tsx` 页脚加 `Workspace files` `<Link>`（`onClick={close}` 顺带收移动抽屉）。
  - **api 层** `lib/api.ts`：`getWorkspaceState`/`listWorkspaceFiles(query)`/`getWorkspacePreview(path)`/`resetWorkspace`（POST 走 CSRF 头）+ 纯串 `workspaceFileUrl(path)`（`attachmentUrl` 同族，恒 `encodeURIComponent`）。返回类型全部引 generated `Workspace*`（零手写字面、零 cast）。
  - **纯模块** `lib/wstree.ts`（vitest 靶）：`childPath`（root 子项无前缀 `./`，与服务回显同源）、`expandAncestors`（深链→应展开的目录集，root 恒在）、`foldPage`/`markLoading`/`markFailed`（按目录折叠：append 拼条目、replace 覆盖；loading/failed 保留既有行不空白）、`classifyPreview`（413→`too-large`、image→`image`、binary→`download`、text 按扩展分 `markdown`/`code`/`text`，**html/htm/svg→`download`**——连源码视图都不给、杜绝任何内联渲染路径）、`fileExtension`（末段末点，dotfile 不算扩展）、`formatSize`（null→em dash 不是假 0）、`nextResetPhase`+`shouldSendReset`（idle→confirming→sending→done/failed 的确认态机，**sending 不可取消**杜绝双发）、`sandboxTone`（running=sky / absent·stopped=stone / disabled·unknown=amber 的着色决策，住纯层不住 JSX）。
  - **hook** `useWorkspaceState`：逐字对齐 `useCapabilities` 的 stamped-attempt 形状（enabled 门、每挂载一次 fetch、retry 为唯一去陈旧手段、无轮询——状态无推流，Refresh 才是诚实动词）。
  - **状态条** `WorkspaceStatusBar`：presentational + 具名字段（同 CapabilitiesPanel，服务端省略的字段客户端也不重造），failed 给 retry 三联，degraded（disabled/unknown）附一句"文件不受影响"。
- **验证**：`wstree.test.ts` 28 例 + `api.test.ts` 追加 workspace 传输块（URL/编码/查询/CSRF 头）；`make web-check` 全绿（eslint 0 warn、tsc strict 通过、vitest 全量、`next build` 出 `/workspace` 静态路由）。前端-only，未动后端/线格式，gen-ts 零漂移。

### M17 T17.6：`POST /workspaces/current/reset` —— stop 先行，链不伤的诚实清扫

- **任务要求**：§9 T17.6 行——stop 容器 + 清文件（保留 `attachments/`）、幂等 200、WRITE_ROUTES 入册。
- **实现**（`app/api/workspaces.py`）：
  - **次序即设计**：`state()`→`stop()` 走在清扫之前（活容器的 shell 能在清扫中途重建文件；先停则重建窗口只剩 host 侧 fs 工具，而那需要活跃 run——取消是 run 面的职责，本页不做协调点，成文为已知边界）。`SandboxError` 只降级报告（`container=unknown`），**文件清扫不依赖 docker 回答**；未接线→`disabled`；state 说 absent→`absent`（不谎报"停了个容器"）。
  - **纯 walker**：`_wipe_dir_except(root, RESET_KEEP)` 顶层跳过 `attachments/`，其余 `_remove_entry`——symlink `os.unlink` 链本身（目标内外皆不碰：末段永不跟随，与 `resolve_entry_within` 同一教义）；真目录先递归再 rmdir（子项失败→ENOTEMPTY→目录留下、计数诚实）；`FileNotFoundError` 静默（与 agent 并发删除不是故障）、其余 OSError 计数不谎报；深度 ≥64 **整枝停手**（返回 0，不部分拆除）。扫过的路径组件永不含符号链接 ⇒ 词法路径=真实路径，包含性由构造成立。`removed_entries` 只数成功删除。
  - `kept=["attachments"]` 随响应回显（对话框文案有出处）；零 DB 写（attachment 行、workspace 表都不动——housekeeper 独占附件生命周期，ADR-016）；缺根 no-op 且不建目录；`to_thread` 包住清扫（ASYNC230 同前）。
  - 守卫：`WRITE_ROUTES += "POST /workspaces/current/reset"`（注释同 staged-upload 读法：运行时事实写，禁词零命中）；`WorkspaceResetView` 入 WIRE。
- **验证**：`test_api_workspaces.py` 新增 6 例（真上传流附件 reset 后 GET 仍 200 且字节同、根只剩 `attachments`、二次 reset `removed_entries=0`；**外指链删除而目标完好**=决定性安全用例；深度帽下整树无损且计数 0；FakeSandbox absent→不谎报 / ensure 后→`stopped`+`stopped_users` 记账+状态端点转 absent；`_Down.state()` 抛异常→`unknown` 而文件照清且 `stop()` 未被追呼；缺 CSRF→403、无根 reset 不建目录）。全仓 hermetic exit 0；`make lint` 全绿（gen-ts 无漂移 589 行）。测试期一处真修：`_user_id` 读 `/auth/me` 会轮换 CSRF cookie，helper 随之刷新 token（attachments 的 `who()` 同款注释）。

### M17 T17.5：`GET …/preview` + `GET …/file` —— 证据定 kind，attachment 无例外

- **任务要求**：§9 T17.5 行——预览分诊（text/image/binary + 413 帽）与原始字节下载（恒 attachment + nosniff）。
- **实现**（`app/api/workspaces.py`）：
  - **共用的文件门 `_file_target`**：`resolve`（root 不算文件、逃逸/畸形→404 家族）→ **`lstat` 拿元数据 + `S_ISREG` 闸**。ISREG 不是繁文：目录/fifo/socket 都会过 `resolve`，少了这道闸 `open()` 一个命名管道会**等写端挂死**——一个挂起的请求就是本 400 拒绝变出来的拒绝服务。缺→404、既存非文件→400 的分工与列表端点同源。
  - **kind 判定证据优先、读序省内存**：一次 `to_thread` 读 `head`（32B）→ magic 命中即 `image`（**不受尺寸帽与文件名影响**，其字节走 `/file` 常数内存流）、head 含 NUL 即 `binary`（多兆二进制只付 32B 不缓冲）、否则再读到 **cap+1** 为止（"超限"由真读到的字节裁定，不信可被并发写改过的 stat）。`>cap`→413 `payload_too_large` + `details.max_bytes/size`；整份 `utf-8-sig` 严格解码（剥 BOM），失败→`binary`；成功→`text`，未列扩展名的已证文本 `media_type` 写 `text/plain`（字节定 kind 之后名字不再说话）。
  - **`/file` 恒 `Content-Disposition: attachment`**（图片/文本也一样）+ `nosniff` + `private, no-cache`：响应带 session cookie 从 API 源发出，`.html`/`.svg` 内联渲染=自家源上的存储型 XSS（§8.6 受众规则）。`<img src>` 吃 attachment 无碍（前端 `attachmentUrl()` 先例），所以预览安全、且不需要一个要守的 `inline` 模式。`media_type`：magic 图片优先、否则扩展名表、兜底 octet；filename 取 basename（unicode 经 Starlette RFC 5987 `filename*=`）。无 `response_model`（流式路由，codegen 完整性守卫按 `response_model is None` 跳过）。
  - 读盘经 `asyncio.to_thread`（fs.py/artifacts.py 的 disk-in-thread 同形，ASYNC230 把事件循环保住）。
- **验证**：`test_api_workspaces.py` 新增 11 例（text 全量+mtime ISO、BOM 剥离+无名 text→`text/plain`、magic png **600KiB 仍 image 不 413**、NUL head 与 GBK 双双 binary、600KiB text→413 `payload_too_large` 报 `max_bytes/size`、目录/**fifo**/绝对/NUL/外指链/root/空串 八形分家 400 vs 404 且宿主路径零出现、根内链读目标但 echo 调用路径、file 的 html 头三件套+字节一致、magic 压扩展名、unicode `filename*=utf-8''…`）。全仓 hermetic exit 0；`make lint` 全绿（gen-ts 无漂移 583 行）。

### M17 T17.4：`GET /workspaces/current/files` —— 按目录懒分页，一扇门两种拒绝

- **任务要求**：§9 T17.4 行——一级列表 + keyset 游标 + 包含性/排序 + 统一错误形状。
- **实现**（`app/api/workspaces.py`）：
  - `WorkspaceFileEntry{name,path,kind,size,mtime}` + `WorkspaceFilePage{path,entries,next_cursor}`；常量 `LIST_DEFAULT_PAGE=100`/`LIST_MAX_PAGE=200`（代码常量非配置，fs.py 同姿态）。
  - **排序**：`_KIND_ORDER` dir→symlink→file→other，组内 case-insensitive name + 精确 name 决胜（全序——大小写孪生跨页边界不许任翻）；`_entry_kind` symlink 判定在前（链到目录也是 symlink 条目，不静默跟随）；size/mtime 用 `stat(follow_symlinks=False)`，dir 无 size，链的 size 是 lstat 自身字节。
  - **游标**：`base64url(kind\x00name.lower\x00name)`——NUL 分隔因文件名可含 `|`（threads.py 的 `|` 分隔在文件名下会静默落错页）；解码**在任何早退之前**（否则空根早退会吞掉坏 cursor=截断 URL 静默重启走查）；满页恒给 cursor、短页不给（threads.py 同一停止合同）；解码失败→400 `invalid_request` + `details.field="cursor"`。
  - **错误分家**：escape/畸形/缺失→同一 404（消息固定、字段名不回显路径值）；既有文件（或 fifo）→400 `invalid_request`（自己的目录内 absent-vs-file 没有要藏的 oracle）；scandir OSError→errno 进日志、404 出 body（§8.6）；`path="."` 且根未 provision→200 空页。
  - caller 拼写先 `posixpath.normpath` 规范化再进门：echo/子路径同一规范形；normpath 造不出原串没有的逃逸。
- **验证**：`test_api_workspaces.py` 新增 9 例（未 provision 空页且不建目录、排序+kind+size+mtime ISO+**宿主路径泄漏探针**（`str(env.data_dir)`/link target 不得出现在响应文本）、`./notes/` 规范化、7 条目按 2/页 全量走查恰一次（含 AB.md/Ab.md 大小写孪生跨页）、limit=5 恰满页→cursor→空页收尾、limit 0/300→422 `validation_failed`、坏 cursor 两形→400、`../etc`·绝对·NUL·缺失·外指链五形同一 404 且消息唯一、指文件/指链→400）。全仓 hermetic exit 0；`make lint` 全绿（gen-ts 无漂移 574 行）。

### M17 T17.3：`GET /workspaces/current` —— 状态读活缝，配置读快照

- **任务要求**：§9 T17.3 行——路由骨架 + 状态端点 + WIRE/gen-ts + 单测；`None`→`disabled`、`SandboxError`→`unknown` 均 200，读零副作用。
- **实现**：
  - 新 `app/api/workspaces.py`：`WorkspaceStateView{sandbox: 5 态 Literal, image, network_mode, container_ref?, idle_ttl_s, max_live_containers, root_exists}`。两分权威——**presence 来自缝**（`Sandbox.state()`，`Runtime.sandbox` 是 `object | None` 的鸭型字段，消费端在 main.py 一处 `cast(Sandbox | None, …)` 收窄），**image/network/TTL/容量来自活配置快照**（`get_limits=lambda: runtime.store.current.settings.sandbox`，attachments 先例；SIGHUP 后下一请求即见新数——文档口径 docs/sandbox.md §5"新容器才吃新 image/network"写进字段注）。`resolve_sandbox_image(cfg.image_tag)` 与运行侧同源。
  - 降级两态都是 200：`get_sandbox()` 为 `None`→`disabled`（declared-off 与探针失败降级共享同一答案，与 `_build_sandbox` 的日志分级不同——视图不装失败）；`state()` 抛 `SandboxError`→`unknown`，**docker 原话不进 body**（断言"secret"不出现在响应文本）。
  - `root_exists` 纯读 `paths.root.is_dir()`；全程 `ensure=False`。main.py 挂载在 attachments 块后；`build_runtime`/`create_app` 加 `sandbox: object | None = None` 注入参并成文（生产不传；注入时 `sandbox_probe=None`、reload 钩子按 `isinstance(DockerSandbox)` 收窄——与 lifespan 的 reconcile 守卫同型）。
  - WIRE：`WorkspaceStateView` 注册（codegen 完整性守卫按 booted 路由枚举自动咬合）；`make gen-ts` 出 `api.ts` +10 行（closed union、可空 ref 形状）。本片无新 POST，`WRITE_ROUTES` 不动。
- **验证**：新 `tests/unit/test_api_workspaces.py` 5 例（off→`disabled` 且 `data_dir/workspaces` 不存在=零写副作用、匿名 401、注入 FakeSandbox 的 absent→ensure→`running`+`fake-<uid>` ref、release 后视图仍 `running`（release≠death 走到 HTTP 面）、`_Broken.state()` 抛 `SandboxDaemonError`→`unknown` 且错误文本不入 body；配置字段只钉类型与区间不钉运维值，§10 规则）；全仓 hermetic 套 exit 0；`make lint` 全绿（ruff、pyright `app/` 0 error、config-check 0 error、gen-ts 无漂移 560 行）。

### M17 T17.2：`app/workspace/media.py` —— 图片判定单一作者

- **任务要求**：§9 T17.2 行——attachments 私有的图片 sniff 表提为共享模块，`guess_media_type` 供 T17.5 下载命名/预览展示用；attachments 改 import 且行为逐字节不变。
- **实现**：
  - 新 `app/workspace/media.py`：`IMAGE_SIGNATURES`（png/jpeg/gif87a/gif89a）+ `sniff_image_media_type`（webp 的 RIFF@0/WEBP@8 容器检查照旧随行）+ `SNIFF_HEAD_BYTES=32` + `OCTET_STREAM` + `guess_media_type`（大小写不敏感后缀表，md/txt/csv/json/jsonl/yaml/toml/py/sh/js/css/html/xml/svg/sql 等；未列/无后缀→octet-stream）。**SVG 无 magic、永不入 sniff 表**（text with script capacity）；扩展名表只是命名（Content-Disposition/预览展示），不授权任何渲染——图片标签的唯一权威是 magic bytes。`.ts`→`text/plain`（agent workspace 里几乎总是 TypeScript；MPEG 读法经 attachment disposition 无害，注释成文）。
  - `api/attachments.py`：删私有表与 `_sniff`，`_media_type` 与上传循环改调共享名；`_TRUSTED_CLAIMS`/`_FALLBACK_MEDIA_TYPE` 留在上传侧（claim 信任策略是上传自己的口径，workspace 场景无 client claim）。
- **验证**：新 `tests/unit/test_workspace_media.py` 11 例（四栅格+webp、SVG 永不嗅出、签名仅认 offset 0、短头安全、代表名/大小写/未列→octet、头长覆盖全签名表）；`test_api_attachments.py` 既有 10 例零改动绿（回归网）；全仓 hermetic 套 exit 0；ruff/pyright 干净（全仓 grep 确认旧符号零残留）。

### M17 T17.1：沙箱缝 `state()`/`stop()` —— release 与 stop 自此是两件事

- **任务要求**：§9 T17.1 行——协议加两个生命周期方法与 `SandboxState`，docker/fake 双实现，fake 钉住 ADR-005 的"release=会话离开、stop=容器死亡"语义。
- **实现**：
  - `app/sandbox/base.py`：`SandboxState{state: absent|running|stopped, container_ref}`（frozen；`container_ref` 与 `SandboxInfo.container_ref` 同规——只展示/比较、永不解析）；协议 docstring 补两条生命周期规则（state 不建物不收割、absent 是正常答案、基底故障上抛 `SandboxDaemonError`；stop 连清 reconcile 会扫的账、absent→no-op）。
  - `app/sandbox/fake.py`：`_containers`（存在过的容器）与 `_live`（会话持有）分账，`_stopped` 观察表 + `stopped_users()`；`state` 读 `_containers`（live-or-absent 两态，exited 无内存类比——成文，真机差异归 docker 用例）；`stop` 双账本齐清、absent 不记录（幂等断言读 `stopped_users` 而非调用数）；`exec`-after-`stop` 与 after-release 同样拒绝。
  - `app/sandbox/docker.py`：`state()` 走既有 `_discover`（多行取最新，running/非 running 映射）；`stop()` 持锁（并发 ensure 不能收养正在拆除的容器）→`_stop_remove`→`_tracked`/`_live` 清账→仅网络档非 `none` 时 `_sweep_networks(boot=False)`（`none` 下没有网络对象，不白付两次 docker 调用）。
- **刻意不修**：fake 容量闸仍数 `_live` 而非 `_containers`（docker 语义按运行容器全局计数，收紧它是行为变更、牵动既有驱逐用例——不是本片的问题）；ensure-after-release 在 fake 里仍报 `created=True`（既有近似，本片注释成文）。
- **验证**：`tests/unit/test_sandbox_fake.py` 新 `TestStateAndStop` 8 例（absent→running、release≠death、state 纯读不建 ensure 计数、stop 幂等且 absent 零记录、exec-after-stop 拒、stop→ensure 重建）；`tests/unit/test_sandbox_docker.py` 新 `_StubDocker`（脚本化 `_docker`/`_sweep_networks`）+ `TestStateAndStop` 7 例（单次 ps 读、running/exited/created 映射、daemon 故障上抛、stop argv 序列 `ps→stop --time 5→rm`、账本清、NONE 档不 sweep、INTERNAL 档 sweep 一次、无容器时也 shed 陈旧 `_live`）；`tests/docker/test_sandbox_docker_e2e.py` 新 `test_state_and_stop_round_trip`（真 daemon：absent→ensure→running→release 后仍 running→stop 后 absent→再 stop no-op）；协议 isinstance 守卫（base/docker/fake 三处）随方法齐备自然绿。全仓 hermetic `pytest -m 'not live and not docker'` exit 0（含新增 15 例）；仓库根 `make lint` 全绿（ruff/pyright 0 error、config-check 0 error + 既有 2 warning、gen-ts 无漂移）；docker-gated e2e 留 `make test-docker`（T17.6/T17.11 一并真机跑）。
