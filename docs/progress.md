# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M5）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M4）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M5）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。
> r3.27 是 M3 期间提前的 T5.2 入口切片，属 M5 内容，随 M5 各节收入本文件。

- **2026-11-26 r3.27 / T5.2 入口切片（提前，🔵 未整项完成）**：`app/main.py` + `app/__main__.py` 重写 —— 让服务能起、能调既有 API（应用户指令把 T5.2 的"装配 + 入口"部分提前，M4 路由仍待）。`LazyApp` 惰性 ASGI 入口：import 廉价（满足 Makefile `dev` 守卫 `import app.main`），首个 scope（uvicorn 的 `lifespan.startup`）在活循环里 `await create_app()` 建真 app，之后所有 scope 转发（lifespan 握手照常 startup→complete / shutdown→complete 跑一次）。**build 是 single-flight（双检 `asyncio.Lock`）**：初版存协程 `await self._pending`，被并发 scope 二次 await → `cannot reuse already awaited coroutine`（`--reload` 下监听口先于 worker 建好、浏览器并行首请求即触发；已用并发 gather 复现+修复，factory 恰调用一次，回归用例钉死）。`build_runtime`（顺序即契约：configure_logging → load_env → mkdir data → migrate → `ConfigStore.bootstrap`（§8.7 信任边界在内）→ 共享 `RateLimiter` + `SessionService`/`RegistrationService` → `SighupReloader`（带 `AuditAction.RELOAD` 审计 sink 闭包，config 层不 import db）；bootstrap 失败**先关 DB 再抛**）。`_build_asgi`：healthz（在 /api/v1 外、无依赖）+ auth/capabilities 路由 + 中间件链 **CSRF→session→RequestContext**（`add_middleware` 头插 ⇒ 后加者外层；session 在 CSRF 外 ⇒ 未认证非安全请求先 401 后 403，§8.3 顺序；RequestContext 最外 ⇒ request-id 包住中间件拒绝）。`_lifespan` install SIGHUP（**非主线程 loop 时 try/except 降级为"无活重载"警告而非拒服务**，reload 是运维便利非正确性依赖）+ teardown（uninstall/drain/close）。`__main__.main()` 真跑 `uvicorn app.main:app`，bind 取 `LISTEN_ADDR`（与 config-check §8.11 闸同源）默认 loopback；**import 仍无副作用**（uvicorn 在函数内 import，config-check sentinel 不破）。`config_environ` 合并 `{**os.environ, **read_dotenv()}` 使 `.env`-only 的 `OPENAI_API_KEY` 也能被 config `${env:}` 展开（与 load_env 同源）。新增 `test_main_app.py`（注入 `EnvSettings` 绕开 load_env lru/进程环境：LazyApp 单建转发、真 app lifespan 启停关 DB、healthz 200、register/login/me/capabilities 端到端、cookie HttpOnly 不对称、无 session 401、脱敏断言、build_runtime 共享 limiter 断言）+ 改 `test_config_check.py` 的 `__main__` 哨兵测试（旧"拒跑打印 T5.2"契约作废 → 改断"import 廉价 + main() 调 uvicorn(app.main:app)"，monkeypatch uvicorn.run 不真起服务器）+ 修 `test_auth_api.py` 头注（"app.main 不存在"已过期）。真 uvicorn 冒烟全过（healthz/register 201/login 200 带双 cookie/me 200/capabilities 200 脱敏/无 token logout 403/无 session me 401/JSON 访问日志带 request-id）。**全套 884 passed**、`make lint`/`config-check` 全绿。剩余 T5.2（threads/runs/messages/stream 路由 + `client_msg_id` 幂等 + 202+run_id）待 M4 循环。
- **2026-11-29 r3.34 / T5.1 ✅**：`app/agent/sse.py` + `agent/events.py` 的 `Event` 信封 + `runner.py` 删 `EventLogBus` + `main.py` 改接 hub —— **SSE 是 `event_log` 的视图**：`EventHub` 只传**唤醒**，帧一律由读者按自己的 cursor 从库里读 ⇒ 在线送达的每一帧都先是一行已提交的记录（live ⊆ durable 是结构事实而非纪律），慢客户端没有 per-client 队列可丢、写者物理上无法等待读者，而 live 与 replay 走同一个循环（"流上与重放必须一致"不再是两条要分别守的承诺）。四条实现口径（delta 批量 / shape 事件即时 flush、supervisor 终态经该 run 的 recorder 落库以保证排在自家 delta 之后、流结束条件取自生产者事件序而非计时器、§8.6 redaction 单点在 append 前）见 §4。接手 T4.5 两条：① hub 顶上 `RunEventBus` 接缝并删除只落库的 `EventLogBus`（协议未动 ⇒ runner 发布点零改动，`main.py`/lifespan 改接）；② aborted 气泡规则**按开工前确认仍归 reducer**（T5.4 `web/lib/reduce.ts`），本层交付其前提并用测试内参考 fold 钉住两路一致。36 用例、`sse.py` 99%（唯一未覆盖行是一处防御分支）、八条变异自证各自让对应用例失败、全套 **1242 passed + 1 deselected(live)**、`make lint`（ruff/format/pyright 0 error）/`config-check`（0 error，2 条既有 warning）全绿、隐私 grep 干净。验证细节见 §2 T5.1 行。
- **2026-11-29 r3.36 / T5.2a ✅**：`app/agent/assembly.py` + `RunRepo.active_for` + `MessageRepo.find_by_client_msg_id` + `core/errors` 新增 `UnsupportedFieldError(422/unsupported_field)` + `RunManager.retire`/`TerminalBy.ASSEMBLY` + `main.py` 装配 —— **全仓第一处真的 `start()`**：`RunAssembler.submit` 是「建 run 行 → 落 message → 起 run」的唯一顺序，八步顺序写进 §4；`ProviderClients` 按**配置代际引用计数**持有 `ModelClient`（凭据在快照里 ⇒ 改 key 后 SIGHUP 即对新 run 生效、在跑的 run 继续用它出生那代，归零才 `aclose` —— 于是 ADR-011「reload 不中断在跑的 run」是结构事实而不是「保留 N 代」的启发式）。四条决定由用户选定（代际持有／同 thread 有 active run ⇒ 409／`attachments` 保留字段但非空即 422／三片逐片确认）。26 + 2 用例、九条变异自证、全套 **1270 passed + 1 deselected(live)**、`make lint`/`config-check` 全绿。验证细节见 §2 T5.2a 行。
- **2026-11-29 r3.37 / T5.2b ✅**：`app/api/{threads,messages,runs}.py` + `main.py` 挂载 + `build_runtime(client_factory=…)` 注入缝 + 三处新库读（`RunRepo.active_for`、`MessageRepo.find_by_client_msg_id`、`EventLogRepo.run_events`）+ `RunHandle.request_cancel` 的一条新不变量 ——
 **§7 的 REST 面接上**：`POST /threads`（经 `build_context` 用同一份快照求值，越界 400）、`GET /threads`（不透明 keyset cursor）、`GET /threads/{id}`（带 `active_run`）、`GET/POST /threads/{id}/messages`（202+run_id、幂等重放、409 busy、attachments 422）、`GET /runs/{id}(/events)`、`POST /runs/{id}/cancel`。
 两处口径由本片的变异自证逼出来：① `already_terminal` **取自行**而不是取行 manager 的说法（终态行写在 task 结束之前，重复 cancel 落在那个窗口就会说「还在取消」）；② `limit` 的守卫只在 `Query(ge/le)` 一处 —— 路由里再写一遍是永远不会触发的死码，变异体删掉它零测试失败正是证据。
 三片路由 100% 覆盖、`assembly.py` 96%，30 + 4 新用例（HTTP 走真 app，只注入 provider 工厂），`app.openapi()` 有守卫用例（T5.3 的生成物依赖它），全套 **1301 passed + 1 deselected(live)**、`make lint`/`config-check` 全绿。验证细节见 §2 T5.2b 行。
- **2026-11-29 r3.38 / T5.2c ✅ ⇒ T5.2 收官（M5 运行时接线完成）**：`app/api/stream.py` + `tests/unit/{conftest,http_app}.py` + 共享 HTTP harness 抽取 ——
 **§7 的 SSE 路由接上**：`GET /threads/{id}/stream` 直接 `StreamingResponse(hub.stream(...), media_type=SSE_MEDIA_TYPE, headers=dict(SSE_HEADERS))`，
 续读位置 `?after=` 压过 `Last-Event-ID`、畸形位置 400（不是"悄悄从 0 重来"）、`heartbeat_s` 留在装配期而非查询参数，
 未知 thread / 别人的 thread / run 不在该 thread 一律在 200 之前 404。
 测试侧一处必要的新装置：`httpx.ASGITransport` **缓冲整个响应体**，因此无限流既读不到增量也表达不了断连——
 改用进程内 ASGI 流客户端（中间件/路由/StreamingResponse/hub 全在路径内，只少了 TCP 分帧），
 于是「e2e POST→读流→终态」「挂断→以 `Last-Event-ID` 重连→无缺失（对比 event_log）」「挂断 ≠ 取消」第一次成为可执行断言。
 `stream.py` 100%、六类变异各自让对应用例红，全套 **1314 passed + 1 deselected(live)**、`make lint`/`config-check` 全绿。验证细节见 §2 T5.2c 行。

- **2026-11-29 r3.39 / T5.2 评审轮修正 ✅**：对已收官的 T5.2 四处口径修正 —— per-thread 提交闸（`_ThreadGate`，补上 check-then-act 缺的仲裁者）、两个会把 500 交到客户端的输入面改 4xx、消息长度上界 `MAX_CONTENT_CHARS=100_000` 且值策略归口装配层、竞速输家回拨 `thread.last_run_id`；两条未采纳项连同理由记录在案。详见 §2「T5.2 评审轮」行。全套 **1320 passed + 1 deselected(live)**、`make lint`/`config-check` 全绿。

- **2026-11-29 r3.40 / T5.3 ✅ —— TS 类型生成落地（M5 的"前后端不再手抄"这条线接通）**：`scripts/gen_typescript.py` + `scripts/codegen/{package.json,package-lock.json,compile.mjs}` + 入库产物 `web/src/types/generated/api.ts`（296 行 / 33 个导出类型）+ `tests/unit/test_typescript_codegen.py`（13 例）+ `test_repo_hygiene.py` 四处断言 + `Makefile` 的 `gen-ts-check` 串进 `lint`。三条范围决定开工前由用户选定（错误信封纳入、payload 维持 `unknown`、单文件产物），见 §2「T5.3」行。全套 **1339 passed + 1 skipped(live)**、`make lint`（ruff / format / pyright 0 error / `config-check` / 新的 `gen-ts-check`）全绿；`make gen-ts` 两次运行字节一致，人为脏化产物与伪造信封必出键两条变异各自让对应用例红。

- **2026-11-30 r3.41 / T5.4 ✅**：`web/` 脚手架（Next.js App Router + TS strict + Tailwind v4，`create-next-app --empty` 生成后收敛）+ `lib/{api,sse,reduce}.ts` + `/login` + `/chat` 流式面板 + `scripts/dev_fake_provider.py` + `make web-*` 四目标。**前端不引 CORS**：浏览器→服务走 `next.config.ts` 的 rewrite 同源反代（`SameSite=Lax` 下跨源 fetch 压根不带 session cookie，§8.1），dev 一条 rewrite、部署一条反代（T13.6），形状相同。`reduce.ts` 落地 T4.5/T5.1 交下来的规则（终态帧无配对 `message.completed` ⇒ 该气泡 aborted）+ per-run 高水位去重 + 晚加入的流用 implicit 气泡续写；`sse.ts` 只发 `?after=` 不发 `Last-Event-ID`，并把 `retry:` 当连接态而非事件（规范下它压根不 dispatch）。72 vitest 用例、12 条变异自证全被杀、`tsc --noEmit` strict 0 error、eslint（react-hooks v6）0 error、`next build` 三路由静态预渲染、headless Chromium 在 dev 与生产构建各 15/15；**真浏览器另逼出两处修复**：`SSE_HEADERS` 加 `no-transform`（反代一压缩就一缓冲，curl 测不出）、`web/next.config.ts` 加 `allowedDevOrigins`（Next 16 dev 拒绝给 127.0.0.1 发客户端资源 ⇒ 页面渲染但永不 hydrate）；Python 全套不破、`make lint` 全绿；浏览器路径经 headless chromium 实跑登录→流式对话→刷新重挂→取消。验证细节见 §2 T5.4 行。
- **2026-11-30 r3.42 / T5.5 ✅ ⇒ M5 收官**：`web/` 补全 thread 侧栏（`lib/useThreads.ts`）+ 切换、markdown/代码块渲染（`react-markdown`+`remark-gfm`，`components/Markdown.tsx`）、`/capabilities` 侧栏（`components/CapabilitiesPanel.tsx`）、注册页 `/register`（`lib/authcopy.ts` 分状态文案）、错误态/重连提示（`lib/describe.ts` 单点 + re-attach），标题**纯前端派生**（`lib/titles.ts`，§7 无 rename 路由）。范围两条由用户选定开工前：**标题纯前端**（显示 `thread.title` 否则首条 user 消息截断 label）、**markdown 用 react-markdown 无语法高亮**。路由重构为 `/chat/[threadId]` 唯一视图 + `/chat/new` 保留哨兵段 + `/chat` 服务端 redirect；侧栏 active 行走 `lib/activeThread.ts`（`useSyncExternalStore`）不用 `usePathname`，导航一律 `<Link>`。**关键决定**：`next.config.ts` 关闭 `cacheComponents`/`partialPrefetching`——浏览器冒烟逼出其与「参数驱动、纯客户端取数」的 `[threadId]` 路由冲突（换参时 PPR 隐藏旧 `ChatPanel` 双挂载、run 终态期的新建导航 5/5 不发 RSC 请求），关掉即修且对本 app 零收益（无 `use cache`）。115 vitest（+43）、12 条变异自证全杀、headless Chromium 端到端 27/27（0 pageerror）、`make lint` 全绿含 `gen-ts-check` 无漂移（未动线格式模型）。验证细节见 §2 T5.5 行。
- **当前状态（2026-11-30）**：**M5 收官**——**T5.5 ✅**（thread 侧栏/切换/标题、markdown、capabilities 侧栏、注册页、错误/重连，见 r3.42 行）；**T5.4 ✅**（前端骨架 + 三条 lib + 登录页 + 流式面板 + 浏览器实跑，见 r3.41 行）；**T5.3 ✅**（线格式模型 → 一个生成的 TS 文件 + 漂移即失败 + 用真响应校验归一化，见 r3.40 行）；**T5.2 ✅ 收官**（入口切片 + a 装配层 + b REST 面 + c SSE 路由 + 评审轮；服务可起、可注册登录、可建 thread、可发消息起 run、可挂流、可 cancel）；**T5.1 ✅**（SSE 流门面，见 r3.34 行）。下一项 **T6.1**（`tools/base.py` + `registry.py`：由 snapshot 构建的注册表 + enable 位 + args 校验 + namespace 冲突检测）；开放问题见 `plan.md` §13.2。

## 2. 已完成 TODO 的实现与验证记录（M5）

### 提前落地：T5.2 服务入口切片（🔵 2026-11-26）

> 不是整项 T5.2 完成：仅"装配 + 入口 + 已完成的 `/auth/*`、`/capabilities`、`/healthz` 挂上"（应用户要求让服务能起、能调既有 API）。threads/runs/messages/stream 路由 + `client_msg_id` 幂等待 M4 循环。（后续 a/b/c 三片已于 2026-11-29 落地并收官，见下。）

- **任务要求（本切片）**：写主入口使服务可启动并暴露已完成的 API；`make dev` 守卫与 `config-check` 哨兵不破。

- **实现与验证记录**：**为什么是惰性代理而非模块级 `FastAPI()`**——Starlette 在首个 `__call__`（即 `lifespan.startup` scope）就 `build_middleware_stack()` 且**在 lifespan 主体之前**，故 lifespan 内 `add_middleware` 会抛（中间件栈已建）⇒ 所有中间件 + 服务必须在 build 期就存在；而 `ConfigStore.bootstrap` 是 async（config 文件 I/O 走 worker 线程），模块级 `create_app()` 在 import 时无活循环可 await；又 `make dev` 守卫 `python -c "import app.main"` 必须**不加载 env / 不开 DB** 就成功（import ≠ boot）。三难用 `LazyApp` 调和：`app = LazyApp(create_app)` import 廉价，首个 scope 在活循环里 `await create_app()` 建真 app，此后**每个 scope 都转发**给真 app ⇒ FastAPI 自身的 lifespan 握手（startup→complete、shutdown→complete）照常跑且只跑一次，shutdown 触发 teardown。**build 必须 single-flight 且不可重复 await 同一协程**：初版存 `self._pending = factory()` 再 `await self._pending`，被并发 scope 二次 await 即 `cannot reuse already awaited coroutine`——`--reload` 下监听口先于 worker 建好，浏览器并行首请求（`/`+favicon）正好命中这个窗口（已用 `asyncio.gather` 6 路并发复现）；改为双检 `asyncio.Lock`（fast path 无锁、锁内 double-check，仅首个进锁者调 `factory()`，其余读已建 `_app`），回归用例 `test_lazy_app_concurrent_scopes_during_build_are_single_flight` 钉死。**build_runtime 顺序即契约**：configure_logging → `load_env`（注入版供测试绕 lru/进程环境）→ `data_dir.mkdir`（migrate 要打开 db 文件，父目录须存在）→ `migrate_database`（sync，先于一切：schema 上不去后面白搭）→ `SqliteDatabase.open` → `ConfigStore.bootstrap`（§8.7 信任边界在 bootstrap 内，`allow_local=env.config_allow_local` 把开发机 checkout 的属主违规降级为 DEV MODE 警告）→ **bootstrap 任何异常先 `await db.close()` 再抛**（进程在中止，不得泄 writer 线程/executor）→ 共享一个 `RateLimiter`（§8.11 一名空间：register_*/login_* 共存）+ `SessionService`/`RegistrationService` → `SighupReloader`，其 **audit sink 是闭包** over `AuditRepo`（config 层永不 import db 层，T2.6 seam 在此接线；匿名 `AuditAction.RELOAD` 事件，含拒绝的 reload，detail 带 ok/版本/error_count）。**`_build_asgi` 中间件链**：`add_middleware` 头插 ⇒ 后加者外层；加序 CSRF→Session→RequestContext ⇒ 执行序 **RequestContext（最外）→ Session → CSRF → 路由**。session 在 CSRF 外层 = §8.3 顺序（未认证非安全请求先被 §7 门判 401，CSRF 的 403 只能落在已认证者身上，用例 `logout` 无 token 403、无 session me 401 双向钉）；RequestContext 最外 ⇒ request-id 绑定与 access 记录连中间件拒绝的请求也包住（§7 X-Request-ID，错误处理器读同一 contextvar 不重复盖）。healthz 在 `/api/v1` 外（LB 探针不知版本）且零依赖。**lifespan install SIGHUP 的线程现实**：`loop.add_signal_handler` 只主线程 POSIX 可用（uvicorn 正常态），嵌入/次线程 loop（部分测试框架）拿不到 ⇒ `try/except (RuntimeError,ValueError,NotImplementedError)` 降级为 warning 而非拒服务（reload 是运维便利非正确性依赖）；teardown `uninstall→drain→db.close` 对称。**`python -m app`**：`main()` 内 import uvicorn（import 模块本身仍无副作用，config-check sentinel `python -c "import app.__main__"` 不破）、bind 取 `LISTEN_ADDR`（与 config-check §8.11 闸同一变量，声明面与实际面不可漂移）默认 `127.0.0.1:8000`、畸形值回退不拒（权威校验在 config-check 非 runner）。`_config_environ` 合并 `{**os.environ, **read_dotenv(default_dotenv_path())}` 修一个真坑：load_env 经 pydantic-settings 读 `.env` 进 settings 对象但**不写进 `os.environ`**，而 config 层从 plain mapping 展开 `${env:OPENAI_API_KEY}`，不合并则"只写在 `.env` 的 key"展开失败。**测试**（`test_main_app.py`，注入 `EnvSettings(data_dir=tmp, config_dir=repo/config, config_allow_local=True, session_cookie_secure=False)` 绕开 lru/进程环境，env fixture 各自 tmp_path ⇒ 不串库）：LazyApp 单建 + 转发 http/lifespan 两 scope（用 fake 内层 app 隔离 DB/信号副作用）；真 app `app.router.lifespan_context(app)` 驱动 startup→serving→shutdown 断 `db.closed`；healthz 200；register→login→me 端到端且断 **session cookie HttpOnly / csrf cookie 不带 HttpOnly**（§8.3 不对称落地）；无 session me 401、未知路径 401（非 404，无路由枚举面）；capabilities 需 session + 原文扫不到 `.yaml`/`api_key`/`OPENAI`；`build_runtime` 断 `sessions._limiter is registration._limiter`（共享）+ `store.current.version>=1` + db 文件存在。**配套改两处既有测试**：`test_config_check.py` 的 `__main__` 哨兵测试原断"`python -m app` 拒跑、stderr 含 T5.2"——T5.2 已落地该契约作废，改为"subprocess `import app.__main__` 廉价（rc0 空 stdout）+ 进程内 monkeypatch `uvicorn.run` 断 `main()` 调 `uvicorn.run("app.main:app",…)` 不真起服务器"；`test_auth_api.py` 头注"app.main does not exist until T5.2"过期，改为"本文件刻意只装 auth 切片做隔离，整 app 装配另见 test_main_app"。**真 uvicorn 冒烟**（throwaway 端口 + tmp data + dummy key + CONFIG_ALLOW_LOCAL=1，跑完即清）：healthz 200 / register 201 / login 200 带 `vanilla_session`(HttpOnly)+`vanilla_csrf` 双 cookie / me 200 / capabilities 200（脱敏工具清单）/ **无 token logout → 403**（CSRF 门活）/ **无 session me → 401**（session 门活）/ 每请求一条结构化 JSON access 记录带 request_id。**全套 884 passed**；`make lint`（ruff/format/pyright 0 error）/`config-check`（0 error，2 条本机既有 warning）全绿；隐私 grep 干净（测试注入 key 为 `dummy/test-key-not-a-secret`，冒烟只用 `example.test`/loopback）。**移交/剩余**：T5.2 路由（threads CRUD、messages 202+run_id、stream SSE、runs/cancel、`client_msg_id` 幂等）待 M4 `agent/loop.py`+`runner.py` 就绪后在此 `api.include_router` 续挂；SIGHUP 在 uvicorn 主线程下真实生效（冒烟未触，需 `kill -HUP` 手测 version 递增）；graceful shutdown 的悬挂 run 回收（T4.5）与 retention（T13.5）后续接入此 lifespan。


### M5 SSE 运行时 + 前端骨架

- **2026-11-29 T5.1 ✅ —— `app/agent/sse.py`：EventHub / RunRecorder / SSE 编码（`event_log` 的读侧）**

  **两条范围开工前由用户选定**（不是实现中途改口）：**(a) aborted 气泡规则留在 reducer** ——
  plan 原文写"归 reducer"而验收列写"重放与 live 两路都能闭合气泡"，二者对"谁实现"欠定；
  选定按字面归 reducer（T5.4 `web/lib/reduce.ts`），本层交付使该规则站得住的**前提**：终态帧在两条路上按库序送达一次，
  并在测试里放一份参考 fold 把规则写成可执行的规格（服务端若替客户端补一行，`event_log` 就不再是那条流的全部真相）。
  **(b) 删除 `EventLogBus`** —— plan 的措辞是"替换"；留着等于留两条写终态事件的路径（`RunEventBus` 协议本身不动）。

  **核心决定：hub 送的是唤醒，不是事件。** 写者提交后 `signal`，读者拿自己的 cursor 从 `event_log` 读下一批。
  四条后果写进模块 docstring：① **live ⊆ durable 成为结构事实**（一帧不可能先于它的行存在），"断线→重连→无缺失"
  因此是对唯一副本的比较，而不是对两份真相的对账；② **一条投递路径**：新连接、重连、在线跟随是同一个循环，
  顺序 bug 同时是三个场景的 bug —— 比"三份都别写错"便宜；③ **没有丢弃策略可配，因为没有 per-client 缓冲**：
  `asyncio.Event.set()` 不阻塞、不会溢出、不丢数据，落后再多的读者下一次多读几行即可（T5.1 要求的"不阻塞 run"
  由此是构造性质而非策略；内存上界是 `limit`（每次读的行数），不是会静默扔掉用户答复的队列）；
  ④ fan-out 成本按 flush 而非按事件（delta 批量 ⇒ token 风暴按批量节奏唤醒）。
  代价如实记下：一个落后读者每次唤醒付一次 `SELECT`（读池，T2.1），N 个订阅者 ⇒ N 次读；
  M5 的每用户一两页不构成问题，若将来出现"百订阅者同 thread"再在同一 seam 换共享读。

  **写侧四条口径**：
  · **delta 批量，shape 事件立刻落库** —— `text/thinking/args` delta 走 T2.3 的 `每 N 个或 200ms`，
    其余（`message.*`/`tool_call.*`/终态）一律当场 flush。理由不是延迟而是**顺序与不搁浅**：
    否则一个重连中的客户端可能拿到 `run.cancelled` 排在它取消掉的那段文本**之前**，而进程带着缓冲死去会把正文丢在原地。
  · **supervisor 写的终态经该 run 的 `RunRecorder` 落库**（recorder 还在时）：`run.failed` 与该 run 攒下的 delta
    进同一次 `append_batched`，于是"自己的 delta 在前、终态在后"是写序而非读序。这正是 T4.5 拒绝做的事
    （supervisor 不读事件尾巴去猜），因为顺序事实的拥有者是产出序列的那一层。
  · **recorder 见到终态事件即自我注销**（写失败也注销，`finally`）：不留注册表泄漏；T5.2 的弃跑路径用 `aclose()`
    （先 flush 再注销），否则缓冲区就是客户端答复上的一个洞。
  · **`EventInput.ts` 由 recorder 盖**（走 `app.core.clock`）：在线帧与重放行必须逐字节相同，且 FakeClock 才能排序断言。
  写失败**故意向 loop 传播**（真相流写不下去就是运行不完整），而 `notify` 不可能失败。

  **§8.6 redaction 只有一个点**：`redact_payload` 走叶子（`redact_secrets` 与日志/audit 同一套模式），在 append 之前。
  因为读侧就是库，"写前脱敏"顺带就是"线上脱敏"—— 若把内存里的 payload 直接推给订阅者，泄的正是库小心没存的东西。
  结构化遍历而非"序列化→正则→再解析"：payload 是客户端要渲染的文档，对 JSON 文本跑正则会误伤模型口述里**长得像**密钥的内容，
  却不会漏掉任何真正的秘密。JSON 表达不了的值强制降级为文本（bytes 解码而非 base64 —— 工具二进制输出的 base64 正是 §8.6 不想上流的东西，
  该发的是 artifact 引用），理由是"调用方的方便"不该在终态行已写完之后把一个 run 变成失败。

  **流的结束条件取自生产者的事件序，不取自计时器**：`run.finished` 即止；failed/cancelled 之后 §7 的 `error` 才是最后一帧
  （`loop._finish` 与 `RunManager._publish_terminal` 两个生产者都这么发），在终态帧就掐断会把原因从线上切掉。
  连接建立时 run 已终态 ⇒ 读空即止（否则刷新过一次页面的客户端挂着一个永远不会有人写的连接）。
  唯一能留连接打开的情形是"`error` 行没写进去"，而那同时是一个记录已经坏了的 run —— 用计时器掩盖它更糟。

  **其余落在同一处**：`: ping` 是注释帧，**不是事件**（没有 cursor，也不入库；§4 的 `heartbeat` 类型留给真正需要耐久的心跳）；
  `Event` 信封住 `agent/events.py`（§4 的归属），但 `events.py` 仍不 import `app.db` —— 行的转换在 `sse.py`，
  它是唯一同时看得见两侧的地方；一行读不懂（未知 `type`、坏 `ts`）⇒ **跳过并记 cursor 日志**而非终止所有客户端的流
  （行比代码长寿，retention 是 T13.5 的）；`SSE_HEADERS`/`retry:` 帧随编码器提供，§7 的响应头契约因此与格式同处，T5.2 不会漏；
  `subscribe` 在已关闭的 hub 上给出一个"生来就过期"的订阅（读者的流自己结束，而不是挂在没人再 notify 的 hub 上）；
  `hub.close()` 挂在 lifespan teardown，**先于** `db.close()`（DB 关了还去读缺的正是无法回答的读）。
  本模块无 HTTP（FastAPI 不进这个文件 ⇒ 重放用例不需要服务器），无跨进程 fan-out（ADR-014；读侧已经写成"从库读"，
  真要跨进程只需把唤醒换成轮询 `MAX(id)`）。

  **验证**（`tests/unit/test_agent_sse.py`，36 用例；真 SQLite + 真 loop + 真 supervisor，无 FastAPI/无 monkeypatch）：
  验收列逐条 —— 断线→重连→无缺失（把 loop 停在一次 emit 内、断开读者、以最后 cursor 重连，
  并集与 `event_log` 的 ui 行**逐项相等**且无重无缺）；live 与 replay 逐事件相等（cursor/seq/payload 全等）；
  supervisor-only 终态的**开机回收**与**崩溃兜底**两种形状在两条路上 fold 出同一个 `aborted` 气泡；
  从不读的消费者不能阻止 run 完成（且它事后再读一条不少）。其余：`Last-Event-ID` 起点、`?run_id=` 视图
  （迟到者走完整库序但过滤掉别人的行）、thread/owner 隔离（§8.2 空读非 oracle）、internal 可见性分叉、
  两 run 同 thread 的 cursor 单调 + `(run_id,seq)` 唯一 + 每 run `seq` 无洞、页面小于库仍全量交付、
  帧格式与 `data:` 不可伪造边界、心跳无 id 且零行、run 结束后流自行结束、已终态不空挂、hub 关闭结束在线流、
  误用守卫（空 id / `heartbeat_s<=0` / `limit<1`）、`RunEventBus` 与 `EventSink` 两个协议接缝的签名对齐断言
  （参数名与默认值都算 —— loop 用关键字调用）。
  `sse.py` **99%**（唯一未覆盖行是 `_release_subscription` 的防御分支：注册表被清空后仍去注销，当前不变量下不可达）；
  评审后回写 §4/§7 的三条口径（不是风格问题，是契约）：**写面只有一个** —— 外部发布走一次性
  `RunRecorder`，否则 supervisor 路径上的 redaction / 时钟 / 批量 / 释放规则会与 loop 路径各自漂移；
  **「run 行已终态」不足以判定流该结束** —— 判据是本层的 recorder 注册表（writer 活着就在册，写过终态即注销）；
  **`EventHub.close()` 先 flush 在册 recorder 再关流** —— 那是最后一次保证能写库的时刻。
  连带清掉两处因本次改动而变陈旧的叙述：`docs/architecture.md` 仍把 `EventLogBus` 写成现行实现、
  `app/main.py` 的装配注释仍说 fan-out「将来」换进同一接缝。
  八条变异自证：**断开 recorder 路由** → 搁浅/乱序用例红、**去掉写侧 redaction** → 秘密上 wire 用例红、
  **在终态帧掐流** → 四条 §7/error 相关用例红、**从不按边界 flush** → 三条红、
  **丢弃 `EventBatcher.append` 的 count-trigger 返回值**（边界事件恰好把批次写满时行落库了却不唤醒读者，
  在线客户端要等下一次心跳才发现答复已经耐久 —— 用例把 `heartbeat_s` 故意调到极大，唤醒是唯一可能的来源）、
  **`close()` 不清缓冲**、**仅凭 run 行判定流该结束**（两个生产者都是先落行再发帧 ⇒ 恰好在那个窗口连上的流
  一帧终态都没收到就结束）、**`retry:` 帧先于参数校验**（配置错的间隔变成「一个帧然后沉默」的 200，
  客户端会当成断连无限重连）→ 各让对应用例红。
  配套：`test_agent_events.py` 增 5 条信封守卫（键集与顺序、JSON 稳定形状含 `source_run_id: null`、
  `seq`/`cursor` 两轴独立、frozen + extra=forbid、未来 wire name 不静默解码）；
  `test_agent_runner.py` 的"终态事件耐久"用例改走真 hub（同一接缝，断言未变）。
  全套 **1242 passed + 1 deselected(live)**；`make lint`（ruff / ruff-format / pyright 0 error）、`make test`、
  `config-check`（0 error，2 条既有 warning）全绿；隐私 grep 干净（用例值均为 `sk-…`/`@example.test` 假值）。

- **2026-11-29 T5.2a ✅ —— `app/agent/assembly.py`：ProviderClients + RunAssembler（第一处真的 `start()`）**

  **四条决定开工前由用户选定**（不是实现中途改口）：**(a) provider client 按快照代际持有** ——
  plan T4.2 的移交语写的是「lifespan 里建一次并共享」，而不变量#6 说「reload 只影响新 run」：
  provider 的 `api_key`/`base_url` 就在快照里，两者在「改了 key 后 SIGHUP」这个场景下互相矛盾。
  选定代际持有 ⇒ §5 的卖点对凭据同样成立。（具体机制比当初描述更强一档：不是「保留当前+上一代」的
  启发式而是**引用计数**，于是"在跑的 run 被换掉 client"这件事没有窗口可寻；已回写 ADR-011。）
  **(b) 同 thread 已有 active run ⇒ 409**（`/steer` 属 M8，per-user 配额属 T13.4，三件事不重叠）；
  **(c) `attachments` 留在请求 schema 但非空即 422**（T5.3 生成的客户端类型第一天就是最终形状；
  「收下但丢掉」会让库里那条消息与用户发出去的东西不一致）；**(d) T5.2 剩余拆 a/b/c 三片逐片确认**。

  **顺序即契约（八步，§4 有完整清单）**，三处顺序是被具体失败逼出来的：
  · **幂等重放的读必须在并发闸之前** —— 顺序反了就是"你这次提交被你自己上一次提交挡住了"的自指 409，
    而双击/超时重试恰恰最常发生在前一个 run 还在跑的时候（变异自证：交换两步 → 两条用例红）。
  · **history 的读与"读不下就拒"必须在建行之前** —— 过长 thread 是客户端可见的条件（compaction 属 T13.x），
    先建行再退它，等于在 run 列表里留一条用来解释拒绝的行；本层的 `_retire` 只在"行已经存在"的两种情形里用
    （start 被拒、竞速失败）。
  · **run 行的 `model`/`config_version` 取自同一个 `ContextBuilder.params`** —— 取 `settings.provider.model_name`
    在单模型配置下与取解析值**完全同值**，于是一整类装配 bug 只在"thread 选了 allowed_models 里的另一个模型"
    时才现形（这条用例就是为此写的：变异后症状正是 `failed/internal_error` + `exception_type=ValueError`，
    即 loop 的 `_require_consistent` 拒了行与快照不同代）。

  **写面的形状**：`MessageRepo.find_by_client_msg_id` 是**快路**而非仲裁者 —— 所有写都走单写者连接（T2.1），
  `append` 的"读-后-插"在同一事务里不可能被并发插队，真正的约束是 `idx_message_client_msg` 唯一索引；
  因此竞速的输家走的是 `append` 回 `created=False` 这条分支（测试用 `TooBlind`/`RaceLost` 两个双具把两次前置读
  按并发时序作答，其余全走真库）。输家的行落 `cancelled` + `error_code='duplicate_client_msg_id'`：
  **不是 `internal_error`**（那会把客户端的双击写成我们的 bug），也不是"留在 pending 等下次开机回收"
  （本机已知的事实不该等重启再说一遍）。为此 T4.5 补了 `RunManager.retire()` —— 它就是 `_record`，
  吸收态、shield 写、只在真的写了行时发终态事件，一行都不重复实现，另加 `TerminalBy.ASSEMBLY`。

  **资源归还与 run 同生死**：`ClientLease` 挂在 `RunHandle.task` 的 done-callback 上（§7 的 202 不 await run，
  所以任何"等 run 结束再归还"的写法都会把请求挂住），回调里只 `create_task` 调度、不 await ——
  与 runner 自己的孤儿兜底 finalizer 同形。两处 `settle()`（assembler / clients）存在的理由是同一个**时序坑**：
  done-callback 是被调度而非已运行，不先让出一轮 loop 就会「settle 完 → 回调才创建清理任务 → 库已关 →
  最后一次 flush 撞 closed database」。`release()` 幂等，且**按对象身份**回收（同版本重建后的新 client
  不会被上一代的陈旧 lease 扣掉引用）。客户端没有 `aclose`（`ScriptedModelClient` 就不持有连接）⇒ 直接丢；
  `aclose` 抛错只记日志，不挡下一代池的释放。

  **HTTP 侧的形状（留给 b/c 的接口）**：`core/errors` 新增 `UnsupportedFieldError`（422 / `unsupported_field`）
  —— 与框架合成的 `validation_failed` 共用状态、各占一个 code，正是"一 code 一状态"那条不变量的合法一侧；
  注册表守卫用例已同步。`ContextError`（刻意是 `ValueError`，`core.errors` 是封闭注册表）在**装配层**翻译成
  `InvalidRequestError` + `details.context_code`，`POST /threads` 与 `POST /messages` 因此共用同一份映射。
  `submit()` 对 start 被拒的回答是 **202 + 一个可 stream 的 run_id**（行已记终态、`error` 事件已发）而不是 500：
  异常进日志当证据，行与流当记录 —— 复述 T4.5 那句"行是记录、异常是证据"。

  **验证**：`tests/unit/test_agent_assembly.py` 26 用例 + `test_db_repos.py` 2 条新库读用例；真 SQLite、真 loop、
  真 supervisor、真 hub，只有 provider 是假的。parked run 一律用 `ScriptedTurn(hang_after=1)`（唯一能让
  "run 正在跑"成为确定事实的手法），测试侧把 `finish`（等自然终态）与 `stop`（经 supervisor 取消）**分成两个 helper** ——
  合成为一个就会写出"自己取消完再断言它成功"那种假过的用例（实测踩过并改掉）。九条变异自证：
  每次新建池、归零不关、忽略代际键、闸在重放之前、行取 provider 缺省、start 被拒不退行、竞速不退行、
  去掉 attachments 闸、history 移到建行之后 —— 各自让对应用例红。全套 **1270 passed + 1 deselected(live)**，
  `make lint`（ruff / format / pyright 0 error）、`config-check`（0 error，2 条既有 warning）全绿，隐私 grep 干净。
  **移交 b/c**：路由只需 `assembler.submit(...)`（202 + `{run_id, replayed}`）、`hub.stream(...)`（c 片）、
  `runner.cancel(...)`（已就位）；`Runtime` 已带 `assembler`/`clients`，lifespan 收尾顺序为
  `assembler.settle() → events.close() → clients.aclose() → db.close()`（T13.5 在其前面插 `runner.drain()`）。

- **2026-11-29 T5.2b ✅ —— `app/api/{threads,messages,runs}.py`：§7 的 REST 面接上**

  **一片真 app，不是一堆桩**：HTTP 用例走 `create_app(env=…, client_factory=…)`（`build_runtime` 新增的注入缝，
  与既有 `env`/`environ` 同一条理由——测试要能起全栈而不必花钱联网），于是 session 门、CSRF、错误处理器、
  `RunManager`、`EventHub` 全在被测路径上。`Runtime` 是 frozen dataclass（设计如此），所以要"让 manager 撒谎"时
  另起一个 standalone router 切片（`app/api/__init__.py` 记的旧惯例），而不是往 Runtime 上塞属性。

  **两个由变异自证逼出来的口径**：
  · **`already_terminal` 取自行，不取行 `RunManager.cancel` 的返回**。supervisor 先写终态行、后结束 task，
    中间那几毫秒里 manager 仍能"打断"一个已经结束的 run；照抄它就会答出 `status=cancelled` 与
    `already_terminal=false` 互相打脸。改成行优先后，用例用一个谎报 `already_terminal=false` 的 manager 双具
    **确定性**钉住，而不是靠时序去撞那扇窗。同一窗口的另一半补在 `RunHandle.request_cancel`：已写下 report 的
    handle 不再算可被打断——`interrupted` 从此只描述"本次调用打断了谁"，与行的事实分家，响应两个都给并写清语义。
  · **`limit` 的守卫只留 `Query(ge=1, le=MAX_PAGE)` 一处**。我最初在 handler 里又写了一份边界检查，
    变异实验把守卫拆掉后**没有任何用例变红**——框架层先答 422，那份检查永远不会执行；两个数字将来必然漂移，
    于是删掉重复守卫，改加一条"越界即 422 `validation_failed`"的用例把真正的 owner 钉住。

  **两种坏输入两个 code**（客户端真用得上这条区分）：形状不对 → 422 `validation_failed`（框架合成）；
  形状对本 build 拒做 → 400 `invalid_request`（空正文、`title` 超长、坏 cursor）或 422 `unsupported_field`
  （`attachments` 非空，M6 前）。`ContextError` 的翻译在 `build_context` 做一次，`POST /threads` 与
  `POST /messages` 共用——否则会出现"建的时候答应、第一条消息就拒"的最坏次序。

  **分页三种形状各有所指**：thread 列表用 `(updated_at, id)` keyset，cursor 是 base64url 不透明串（满页才给
  `next_cursor`；坏 cursor 答 400 而不是"悄悄回到第一页"，否则截断的 URL 会让客户端看到无法解释的重复）；
  message 历史按 thread 局 `seq`；run 的 events 按 **run 局** `seq`（§7 的 trace inspector，与 SSE 的 thread
  cursor 是两个轴；`EventLogRepo.run_events` 是 T2.3 显式让给 API owner 的那处）。events 页额外带 `run_status`：
  面板问"读完了吗"需要行与事件一起答，两次读互相打脸的可能不该留给客户端处理。

  **视图取舍**（都写进模块 docstring）：不回 `user_id`/`workspace_id`/预算列/`params_json`；
  `ThreadView.temperature` 存**请求值**而非解析值（§4 三态：null=跟着 settings.yaml），`model` 存**解析值**
  （列 NOT NULL ⇒ thread 天然钉住模型）；`/threads/{id}` 带 `active_run`，谓词与 409 共用同一个
  `RunRepo.active_for`，客户端不必靠撞 409 来发现"有 run 在跑"。

  **验证**：30 用例（HTTP）+ 4 条新库读用例 + 上一片的回归全绿；`app/api/{threads,messages,runs}.py` **100%**、
  `assembly.py` 96%（未覆盖是终态退休失败的日志支路、`aclose` 抛错的清理支路，以及 `settle()` 的循环体——
  实测清理任务总在 `settle()` 复查之前就跑完，那个循环是防御）。`app.openapi()` 有守卫用例（六条新路径、
  `Event` 九键、`EventType` 枚举非空且点分），T5.3 的生成物直接依赖它。
  全套 **1301 passed + 1 deselected(live)**、`make lint`（ruff / format / pyright 0 error）、`config-check`
  （0 error，2 条既有 warning）全绿，隐私 grep 干净。
  **一处诚实的空白**：`ORDER BY updated_at DESC, id DESC` 的 `id` tie-break 是**等价变异**——现有索引
  `idx_thread_user_updated` 让 SQLite 对相同 `updated_at` 反向扫索引、恰好给出 id 降序，所以删掉它当前没有
  任何用例变红；保留它是因为这个保证来自查询计划而不是契约（T13.5 若动 retention 索引就会翻脸）。
  **移交 c**：`/threads/{id}/stream` 只需把 `hub.stream(...)` 包进
  `StreamingResponse(media_type=SSE_MEDIA_TYPE, headers=dict(SSE_HEADERS))`；e2e（POST→读流→终态）亦归 c。

- **2026-11-29 T5.2c ✅ —— `app/api/stream.py`：§7 的 SSE 路由与真流测试装置（T5.2 收官）**

  **路由本身刻意薄**：T5.1 的 `hub.stream(...)` 已经产出完整帧、已经自己收尾 run 局流、已经在"连上来时 run 已结束"时读完即止；
  本片只加 §7 外围的三件事——鉴权后的归属查、续读位置、响应头。三条口径写进模块 docstring：
  ① **所有拒绝发生在 200 之前**（流是一个永不结束的 200，一旦开始就没法改状态码；未知 thread、别人的 thread、
  run 不属于该 thread 都答 404，且"同 owner 但 thread 不符"与"不存在"同码，不让状态码泄露别人 run 的存在性 §8.2）；
  ② **`?after=` 压过 `Last-Event-ID`**（显式意图胜过浏览器自动重放的记忆值，优先级写死而不是留给谁先读）；
  ③ **`heartbeat_s` 不是查询参数**：能让客户端挑间隔就能放大 ping，它留作装配值（T13.5 若要进 settings 再改）。
  畸形 `Last-Event-ID` 是 400 而非"从 0 重来"——后者会让追加帧的客户端显示重复正文且无从解释，而这个头只会带本服务器发过的值。

  **一处不得不造的装置**：`httpx.ASGITransport.handle_async_request` 等整个 app 调用返回后才造 Response，
  所以对一条无限流它**读不到增量、也表达不了断连**——本仓其他 HTTP 测试都靠它（同一个 loop 内跑 SqliteDatabase），
  但流测试不能。于是自写进程内 ASGI 客户端 `tests/unit/http_app.Stream`：自己造 scope/receive/send，
  中间件栈、路由、`StreamingResponse`、hub 生成器全在路径内，只少了 TCP 分帧；
  关键是 `close()` 真的投递 `http.disconnect`，于是 §7 的"断开 ≠ 取消"第一次成为可执行断言而不是推论。
  配套把三个 API 测试模块的 harness 抽成 `http_app.py`（双具/助手）+ `conftest.py`（fixtures），
  不再各写一份 app 装配。装置本身也咬过一口：`Stream` 若在断言失败前没 `close()`，
  app 调用会永远等在 disconnect 上、把 fixture teardown 一起挂死——因此 `LIVE_STREAMS` 注册表 +
  teardown 先收流再关 DB（这个坑值得记：测试装置的清理路径必须无条件执行）。

  **验收**：`stream.py` 100%。逐条钉住——run 局流自行收尾且帧序等于 `GET /runs/{id}/events`；
  每帧 `id:` == 信封 `cursor`、`event:` == 信封 `type`（`Last-Event-ID` 有意义的前提）；
  挂断→以 `Last-Event-ID` 重连→与全量 ui 日志无缺无重（挂断那一刻那段 delta 还攒在 recorder 里，
  重连从库里赢回来：这正是 T5.1"送唤醒不送事件"买的东西）；挂断后 run 照旧跑到终态；
  thread 局流空闲发 `: ping`（无 `id:`，不动游标）并接住**后**一个 run 的帧；`?after=` 压过头；四种归属错误都在 200 之前 401/404。
  六类变异：头压过查询（红）、去掉游标校验（红）、去掉 run/thread 匹配（红）、去掉 thread 查（红）、
  去掉 SSE 头（红）、`end_at_terminal=False`（**等价变异**：run 局流仍会经"行终态 + recorder 已注销"收尾，
  两条关闭路径各自充分——记录在案，不假装被唯一路径钉住）。
  全套 **1314 passed + 1 deselected(live)**；`make lint`（ruff / format / pyright 0 error）、
  `config-check`（0 error，2 条既有 warning）全绿，隐私 grep 干净。
  **T5.2 收官**：§7 的用户面 REST + SSE 全部接通。移交 T5.3/T5.4 —— `Event`/`EventType`/
  `ThreadView`/`RunView`/`RunAccepted`/`CancelRunResponse`/`MessageView` 等模型就是生成物；
  `SSE_HEADERS`/`retry:`/`: ping` 与"按 `(run_id,seq)` 去重 + aborted 气泡收尾"是前端 `lib/sse.ts`/`lib/reduce.ts` 要照的规格。

- **2026-11-29 T5.2 评审轮：四处口径修正（只修重要的，用户选定）**

  **① per-thread 闸需要仲裁者（真 bug）**：`submit()` 的"同 thread 已有 active run"是
  check-then-act —— 读 `active_for` 与写 run 行之间有若干 await，没有任何索引或锁裁决，
  于是两个并发提交（双击、两个标签页，且没有 `client_msg_id`）可以都通过检查、都起 run，
  两段对话交错进同一条 thread 的历史（不变量#1 是 per-run 的，管不到这里）。
  幂等那条路有唯一索引当仲裁者，这条没有 ⇒ 补 `_ThreadGate`：每 thread 一把 `asyncio.Lock`，
  覆盖闸读到 `start()` 的全程；条目在最后一个提交离开时移除，所以字典跟踪的是并发提交数而不是
  见过的 thread 数。**刻意不用**"每 thread 至多一条 active run"的部分唯一索引：T10.2 的子 run
  与父 run 同 thread 并存是计划已选的架构，"一次一条"是本入口的规则而非 schema 事实；
  ADR-014 单节点下进程内锁是完备的，将来若真多进程，这个闸连同它的理由一起搬进数据库。
  用例把两个提交**同时停在闸读里**（`SlowGuard` 双具 + 事件门），断言第二个提交在第一个持有锁时
  到不了闸、释放后两次读都在、只有一条 run 被监督、且闸没有泄漏条目。
  这条用例最初用固定 sleep 等第一个提交到位，在整机负载下会假失败 ⇒ 改成轮询 + 截止期。

  **② 两个能把 500 交到客户端手里的输入**：`client_msg_id=" "` 是 truthy，会一路走到库层的
  `ValueError`（不是 `AppError`）⇒ 变成 `server_internal`；`Last-Event-ID` 用 `str.isdigit()` 校验，
  而它对 `"²"` 也为真、`int()` 却抛 ⇒ 同样是 500。分别改为**去空白后为空即视同没有 key**、
  **游标只认 ASCII 数字正则**（`"١٢"` 这类也拒：游标只可能是本服务器发过的值）。
  另补一条"带空白的头值仍照常续读"——容忍填充与拒绝胡写是同一条规则的两半。

  **③ 消息长度必须有界**：`content` 是新面上唯一无界的用户输入（`title` 200、key 128 都有界），
  而它会被原样存下、并被**之后每一次**请求重新读进历史 ⇒ 一个 50 MB 的 turn 会永久拖垮那条 thread
  （compaction 属 T13.x，它答的是"对话太长"，不是"单条太大"）。定 `MAX_CONTENT_CHARS = 100_000`
  （约几倍于单轮常见上下文，宽松但挡住病态值）。**值策略的归属同时收口**：长度与空白的判定放在
  装配层（每个调用方共用的缝，含将来的 CLI 与 T8 恢复），请求 schema 只管形状 ——
  于是"形状不对 → 框架 422 `validation_failed`，形状对但拒做 → 400 `invalid_request`
  带 `field`/`max`/`given`"这条分工只有一个实现处；`client_msg_id` 的 `max_length` 因此从
  pydantic 模型里移走（原先它答 422，现在答 400，用例已改）。

  **④ 竞速输家会把 `thread.last_run_id` 留在自己身上**：建行那一步（§4 的 ⑧）已经把指针指向输家，
  随后 ⑨ 才发现赢家 ⇒ 详情视图与 202 响应互相打脸。退掉输家之后把指针指回赢家（尽力而为，
  改不动只记日志 —— 已经定了的答复比一个指针重要）。

  **未采纳的两条**（记录理由，不是遗漏）：`POST /threads` 为了校验 model/mode 构造了完整
  `ContextBuilder`（六段 system prompt + token 估算）却只取 `params` —— 是浪费但不是错误，
  省它要在 `agent/context.py` 开一个 public resolver，属于 T13.x 的效率轮；
  `main.py` 给 runs 路由新建了一个 `EventLogRepo` 而 hub 已暴露 `runtime.events.repo` —— 纯风格，
  repo 是无状态包装，共享句柄才是共享的那部分。

  变异自证：拆掉闸（并发用例红）、去掉 content 上界（两条红）、去掉 key 去空白（红）、
  去掉指针修复（竞速用例红）。全套 **1320 passed + 1 deselected(live)**，
  `make lint`（ruff / format / pyright 0 error）、`config-check` 全绿。

- **2026-11-29 T5.3 ✅ —— `scripts/gen_typescript.py`：线格式模型 → 客户端类型（ADR-013）**

  **任务要求**：pydantic JSON Schema → json-schema-to-typescript，`make gen-ts` 生成、漂移即失败
  （§10 静态行列它、§11 指明产物落 `web/src/types/generated`）。`Makefile` 里那条"未落地时如实报错"
  的守卫从此变成真命令。

  **三条范围决定（开工前确认，不是实现中途改口）**：① **错误信封纳入** —— `_envelope()` 是手写的
  dict 而不是 pydantic 模型，但它是客户端最离不开的形状；`ApiErrorCode` 全集由 `AppError` 子类内省得出
  （`__init_subclass__` 强制每个子类声明 `code` ⇒ 加一个错误类就自动扩 union），信封本体在生成器里写
  schema，代价是**必须被测**：真 handler 的 401/403/400/404/422 响应逐个 `jsonschema` 校验过
  `ApiErrorEnvelope`。② **payload 维持 `Record<string, unknown>`** —— 生产端今天就是 `dict[str, Any]`，
  在这里发明字段等于把契约从 `app/agent/` 搬到生成器；T6.8/M8 给 payload 建模后本表自动跟进。
  ③ **产物是一个文件**而不是按模块切若干 —— 分片会让 `Event`（SSE 帧与 `/runs/{id}/events` 共用同一个
  信封）在两个文件里各声明一次。

  **三条归一化，都是关于字节的断言**（守卫用例用 boot 真 app 的响应校验它们，而不是相信注释）：
  ① 响应类型每个键必出 —— pydantic 的 `required` 描述的是**入参**，而 `model_dump_json` 写全部字段，
  `Event` 的 docstring 本来就把"`source_run_id: null` 而非缺键"写成契约；标成可选等于逼 reducer 处理一个
  永不出现的 `undefined`。② 声明了 `properties` 的对象一律闭合 —— 否则 json-schema-to-typescript 给每个
  interface 挂一条 `[k: string]: unknown`，请求侧失去多余字段检查、响应侧允许凭空取字段；
  `dict[str, Any]` 成员没有 `properties`，因而不受影响（这也是它保持 `unknown` 的机制）。
  ③ `description`/`title` 不进客户端 —— 否则改一句措辞会伪装成线格式漂移，而那条信号正是整个门槛的价值。
  ③ 的递归只在 schema 位置剥离：`title` 既是 JSON Schema 注解又是 `threads` 的真实列名、`description`
  又是三个 capability 模型的字段名，所以专门有一条用例断言"每个 `model_fields` 都到达 schema"。

  **两处工具链判断**：Node 侧只落在 `scripts/codegen/`（不进 `web/`：T5.4 的 `npm ci` 不该为一次代码生成
  拉依赖，脚手架初始化也不该撞上一个已存在的 `package.json`），版本精确 pin + lockfile 入库 +
  `node_modules` 由 `.gitignore` 排除并被 hygiene 的三层各自看住；生成的文本最后过一遍 prettier 默认配置 ——
  json-schema-to-typescript 内部硬编码 `printWidth: 120` 而 prettier 默认 80，不补这一步，T5.4 第一次全仓
  `format` 就会脏掉这个文件、让 `lint` 因一个与线格式毫无关系的原因变红。缺依赖时 `gen-ts` / `--check`
  报错并指名 `npm ci --prefix scripts/codegen`，**不静默跳过**（跳过等于取消这条护栏）。

  **完整性靠守卫而不是靠记得**：`app/api` 里定义的每个 `BaseModel`、每条路由声明的 `response_model`
  （含 `list[...]` 解包）都必须在 `WIRE` 里 —— 否则"新端点没有类型"在文本漂移里根本看不见（文件没变 ⇒ 绿）。
  唯一豁免 `/healthz`（§7 的存活探针不是前端要 import 的契约），且豁免本身也被断言仍然成立，防止它长成后门。

  **验证**：`make gen-ts` 两次运行 md5 一致；`--check` 对人为追加的 interface 给出统一 diff 并 exit 1（实测）；
  13 条守卫用例绿，两条变异（从 `WIRE` 删 `ThreadView`、给信封塞一个必出的 `details`）分别让 1 条与 3 条用例红。
  全套 **1339 passed + 1 skipped(live)**，`make lint`（ruff / format / pyright 0 error / `config-check` /
  新增的 `gen-ts-check`）全绿。

  **交给 T5.4 的三件事**：产物已是 prettier-clean，格式化不需要 ignore（eslint 侧仍视 T5.4 的规则集而定）；
  想要具名 `RunStatus` 的正确做法是在 `app/api/runs.py` 声明一个 `Literal` 别名给 `RunView.status` 用，
  而不是让生成器给匿名 union 起名（那是发明生产端没有的名字）；`EventType`/`ApiErrorCode` 是类型 union 而非
  runtime 常量，reducer 若要穷尽校验需自带 `const` 表 —— 或者届时让生产端导出真正的枚举再重新生成。

- **2026-11-30 T5.4 ✅ —— `web/`：Next.js 骨架 + `lib/{api,sse,reduce}.ts` + 登录页 + 流式面板**

  **任务要求**：`web/` 脚手架（Next.js App Router + TS + Tailwind）、`lib/api.ts`（CSRF/session）、登录页、
  `lib/sse.ts` 自解帧、`lib/reduce.ts` 事件→UI state（按 `(run_id,seq)` 去重）、聊天面板流式渲染。
  验收：`npm run build`；reducer 有 vitest；浏览器登录 + 流式对话可用。

  **四条开工前决定（用户选定）**：① **脚手架由 `create-next-app --empty` 生成再收敛** —— 配置形状（Next 16 用
  `@tailwindcss/turbopack` 的 turbopack rule 而非 postcss、`cacheComponents`、eslint flat config）由工具对当前版本负责，
  示例页与样板全删；只保留自有文件。② **浏览器→服务走同源 rewrite 反代，不给服务加 CORS** ——
  session cookie 是 `SameSite=Lax`（§8.1），:3000 直连 :8000 的 `fetch` **根本不带 cookie**，症状是"登录后仍然 401"；
  而错误的修法是 CORS + `SameSite=None`，那会削弱 §8.3 的 CSRF 姿态去迁就开发方便。dev 一条 rewrite、
  部署一条反代（T13.6），形状一致，`lib/api.ts` 因此**没有** baseUrl 可写错。③ **整片一次做完**（不再像 T5.2 切 a/b/c）。
  ④ **前端门槛独立成 `make web-*`，不并进 `lint`** —— `make lint` 的消费者（编辑器、CI 的 Python 阶段）不该因为
  没跑过 `npm ci` 而变红；是否串起来留给 M13。缺依赖时指名 `make web-install`，与 gen-ts 的"不静默跳过"同口径。

  **三层各管一件事**：
  - `api.ts` 只讲传输。`FetchLike` 注入缝（与 `build_runtime(client_factory=…)` 同理由：无服务可测）；
    §7 信封与"没有信封"的三种场合合成一个 `ApiFailure`：`network_error`（status 0）、`http_error`
    （Starlette 自己的 `{"detail": …}`，生成类型的头注就写了这一对）、`malformed_response`（200 但不是 JSON ——
    报出来比返回 `undefined` 让渲染器在别处炸诚实）。`unauthenticated` 同时看 status 与 code：**401 与 `unauthenticated`
    是同一个用户可见事件，而 403 `permission_denied`（CSRF 门）不是** —— 把已登录者踢回登录页会丢他的草稿。
    CSRF 值只在 cookie 存在时回显 ⇒ §8.3 的 login/register 豁免不是一段特例分支，而是同一条规则的自然结果。
  - `sse.ts` 分两层，因为它们各自坏法不同：`SseDecoder` 是纯状态机（跨 chunk 的 CRLF、一行三帧、多行 `data:`、
    冒号后只剥一个空格、NUL 的 `id` 按规范忽略、未知字段忽略），`openEventStream` 是 reconnect 策略。四条口径：
    **(a)** 只发 `?after=`，从不发 `Last-Event-ID` ⇒ §7"显式意图压过浏览器记住的"变成**空话**而不是依赖；
    **(b)** `retry:` 是**连接态不是事件** —— `sse.py` 把它写成独立一帧且不带 `data:`，按规范不 dispatch，
    所以解帧器必须额外暴露 `retryMs`，否则服务器的重连建议永远读不到（这条是被测试逼出来的）；
    **(c)** 读不懂的帧**照旧推进 cursor** 并只报一次 `onProtocolIssue`：那一行是耐久的、重放永远同样读不懂，
    不推进就是每次重连重新撞上同一帧的自我 DoS；**(d)** 结束判据取事件序不取计时器（终态 + run 绑定 ⇒ 止），
    外加 3×心跳的静默看门狗 —— 被反代掐掉的半死 socket 不会自己报错，没有它就是无限"正在输入"。
  - `reduce.ts` 是纯 fold（无网络、无时钟、不改旧对象），三条规则各对应一处别处补不了的账：
    per-run 高水位去重（单写者 ⇒ `seq` 单调，于是 `(run_id,seq)` 去重是 O(1) 而不是一个只增不减的已见集合）、
    **终态帧后仍 open 的气泡一律 aborted**（T4.5/T5.1 明确交下来的：supervisor-only 终态没有配对的
    `message.completed`，不在这里补就永远挂着）、晚加入的流以 implicit 气泡续写（`?after=` 落在
    `message.started` 之上是正常态不是异常）。`usage` 取**替换**不取累加（§4 的绝对总量）；
    未知事件类型**计数不丢**（M6+ 的词汇今天就会出现在同一条流上，旧客户端不该因此白屏）。

  **面板的两条接缝**：transcript = 历史 ∪ 活 fold，按 **message id** 去重（`message.completed`  payload 带的就是行 id，
  "已在屏上"因此是精确问题而不是计时运气）；重读历史只在**终态帧之后** —— §4 先落 run/message 行再发终态事件，
  早读会漏最后一行，按计时器轮询只是把同一个竞态改了个名字。刷新重挂走 `GET /threads/{id}` 的 `active_run`
  （§7 特意带这个字段就是为了让客户端不必猜）。

  **一处 dev 侧的连带决定**：`scripts/dev_fake_provider.py` 用 `client_factory` 缝起**真 app + `ScriptedModelClient`**
  （`make dev FAKE_PROVIDER=1`）：lifespan / 中间件 / loop / `event_log` / SSE 全是生产那一套，只有模型是脚本。
  `${env:OPENAI_API_KEY}` 在进 config 之前被固定占位符覆盖 ⇒ 这条路径不可能花钱；
  `session_cookie_secure` 默认关 —— 否则 http 下浏览器永不回传 cookie，症状又是"登录成功之后一路 401"，
  与 ② 是同一个坑的两种表现。Playwright 只在一次性脚本里用（`§10` 把冒烟自动化留给 M13 决定），不进仓库依赖。

  **门槛（`make web-check`，全部实测）**：`eslint`（Next 16 flat config + react-hooks v6 规则集，
  `--max-warnings 0`）0 error / `tsc --noEmit` strict 0 error / `prettier --check` 全绿（生成的
  `api.ts` 也在范围内且 `--write` 后 `unchanged` —— T5.3 那句"产物已是 prettier-clean"第一次被另一端验证）/
  `vitest run` **72 例** / `next build` 三路由静态预渲染。**Python 侧 1350 passed + 1 deselected(live)**
  （只动了 hygiene：把 T5.4 的入库面 `web/{package.json,package-lock.json,next.config.ts,…}` 与被忽略面
  `web/coverage/`、`web/.env.local` 各钉一侧）、`make lint` 全绿、`gen-ts-check` 无漂移（本片没改线格式模型）。
  **prettier 落在 web/ 自己的 devDependencies 里并与 `scripts/codegen` 同版本（3.10.1）** —— 两端版本一不同步，
  `gen-ts-check` 就会因格式化差异报漂移，那条信号的价值恰在于"只有线格式变化才让它红"。

  **变异自证 12 条全被杀**（每条只改一处、跑完即从备份还原该文件）：dedupe 守卫（3 例红）、aborted 收尾（3）、
  implicit 气泡（4）、`usage` 取替换（1）、未知事件类型计数（1）、`?after=` 续读位（3）、`retry:` 作为连接态（2）、
  CRLF 作为一体消耗（1 —— 正是这条逼出一个新用例：把 chunk 边界放在 `\r` 与 `\n` **之间**，
  原有一条放在其后，因而对这个变异不敏感）、空 `data` 不 dispatch（10）、403 ≠ 未认证（1）、
  安全方法不带 CSRF 头（2）、abort 不当成断线（1）。
  口径：**变异报"存活"先当作对被测代码的指控，再当作工具的故障** —— 确认补丁确实落进文件（锚点命中、
  改动可见）之后才回去加用例；CRLF 那条就是这么从"假存活"变成"真缺一条把 chunk 边界放在 CR 与 LF 之间
  的用例"的。

  **HTTP 级实测**（`make dev FAKE_PROVIDER=1`，全部经 :3000 反代而不是直连 :8000 —— 直连测不到那条 rewrite）：
  register 201 → login 200 带 `vanilla_session`+`vanilla_csrf` 双 cookie → me 200 → `POST /threads` 201 →
  `POST /messages` 202+run_id（带 `X-CSRF-Token`）→ SSE 帧逐条到达（相对服务器写入滞后 13–255ms，
  每 5 帧一次台阶 = T5.1 的 delta 批量节律）；`POST /runs/{id}/cancel` 200 后流上依次是
  `message.completed`→`run.cancelled`→`error`（§4 的序），`seq` 1–21 而 **seq 2 缺席**（`run.status` 是
  internal 可见性，不进 ui 流）；`Last-Event-ID: 84` 从 **85** 起、`?after=90` 压过该头、畸形头 **400**
  （不是"悄悄从 0 重来"）；`/runs/{id}/events?after_seq=18` 按 run 内 seq 分页并带 `run_status`。
  **但这组数字当时不足以证明"流没被缓冲"** —— 见下。

  **真浏览器跑出来的两条修复**（headless Chromium，Playwright 只在 /tmp 的一次性脚本里用：§10 把
  自动化浏览器冒烟留给 M13 决定，不进仓库依赖）。验收线是"浏览器登录 + 流式对话可用"，
  15 项检查在 **dev(:3000) 与生产构建(:3001) 各 15/15 通过**：冷浏览器 `/`→`/login`、表单登录到 `/chat`、
  双 cookie 且 **session bearer 在 `document.cookie` 里不可见而 CSRF 值可见**（§8.3 的不对称）、
  回答**分帧上屏**（同一次回答采到 9 个不同长度 + 流式光标 `▍` 出现过）、组装出的文本与 provider 产出逐字相等、
  第二轮追加而非替换、**run 进行中刷新后经 `active_run` 重挂并把回答补完（3 条答案齐）**、cancel 关掉气泡并给出理由
  （屏上出现 `interrupted (cancelled)`）、sign-out 后 `/auth/me` 401、全程 0 个 pageerror。
  两条都是**只有浏览器才会暴露、curl 永远看不见**的故障，各自改一处：

  1. **`SSE_HEADERS` 加 `no-transform`**（`app/agent/sse.py`，两条既有断言同步改）——浏览器一律带
     `Accept-Encoding: gzip`，反代一旦压缩就必须缓冲，SSE 静默退化成"run 结束才一次送达"；curl 不带
     `Accept-Encoding` 因而全绿，这正是上面那组滞后数字的盲区。加了 `no-transform` 之后同一条浏览器
     fetch 立刻变成 chunk#1 @340ms、此后每 ~300ms 一批（= 批量节律），dev 与生产构建同一行为。
  2. **`allowedDevOrigins: ["localhost", "127.0.0.1"]`**（`web/next.config.ts`）——Next 16 dev 拒绝为
     非自有源提供客户端资源，而 `127.0.0.1` 与 dev server 绑定的 `localhost` 不同源：页面照常渲染（服务端
     HTML）却**永不 hydrate**，所有交互静默失效（探针：生产 `defaultPrevented=true`/有 React fiber，
     dev 两者皆 false），唯一线索是一条被拒的 HMR socket。

### M5 T5.5：前端补全（thread 侧栏 + markdown + capabilities + 注册页）

- **任务要求**：`/capabilities` 侧栏（脱敏口径在前端成立）、thread 列表/切换/标题、markdown + 代码块渲染、错误态与重连提示、注册页。验收：手动 + vitest 渲染用例；断言侧栏 DOM 不含 `.yaml` 路径与 sha256 串。

- **范围决定（开工前用户选定）**：① **标题纯前端**——§7 的线格式没有 rename 路由（只有 `POST /threads` 建时可带 title），故不引服务器端点；`lib/titles.ts` 优先 `thread.title`，为空取首条 user 消息截断成 label，缓存是 module 级 in-memory（随 tab 死，与 T5.4 的 `sessionStorage` 同源理由：派生标题是首条消息的渲染，非凭据）。② **markdown 用 `react-markdown` + `remark-gfm`、无语法高亮**——`react-markdown` 默认不渲染原始 HTML（需 `rehype-raw`，刻意不装）⇒ 无 `dangerouslySetInnerHTML` 路径，模型产出的 `<script>`/`onerror` 被转义为可见文本；无 `rehype-raw` 也堵死 prompt-injection 经 markdown 落 DOM 事件处理器的路。`remark-gfm` 因模型常产表格/删除线。

- **实现口径**：
  - 渲染分两条码路：**assistant 走 `Markdown`，user 走纯文本 `whitespace-pre-wrap`**——模型是这段对话的 markdown 作者，把用户粘贴回灌解析器会把他的 `# 注释` 升级成标题。CodeBlock 的 copy 文本用 `lib/codetext.ts`（抽出来才能单测：静态 markup 里 copy 内容只在点击时才出现）。
  - 侧栏 `components/CapabilitiesPanel.tsx` 是 presentational，props 只有 `CapabilitiesResponse`，**逐字段渲染、绝不 `JSON.stringify` 或 spread 未知字段**——`capabilities.test.tsx` 放了一份带 `config_source_sha256`/`settings_path`/`mcp_command` 多余字段的 fixture（模拟"未来服务器多吐了字段"），断言这些都不进 DOM，另断言无 `.yaml`/32+ hex/`sha256`。
  - 错误态：`lib/describe.ts` 把 `network_error`/`malformed_response` 翻成人话（多处复用），注册页 `lib/authcopy.ts` 按 409/429/403/400 分文案（409 直接引导去登录——那是用户的下一步）。StatusLine 在 `stream==="failed"` 时给 re-attach 按钮（`useChat.retry()`：重读 thread + history、有 `active_run` 才重挂），把"reload 才能追平"变成原地动作。

- **路由重构与一处 Next 16 实测坑**：T5.4 把打开的 thread 存 `sessionStorage`，T5.5 改**路由即 thread**（`/chat/<id>`）。实现中发现：本 app 唯一的 `[threadId]` 路由是"参数驱动、内容纯客户端取数"，而 `create-next-app` 默认开的 `cacheComponents`/`partialPrefetching` 会在这种路由换参时做 PPR——浏览器冒烟实测：`/chat/A → /chat/B` 或 `→ 新建` 时，Next 把新树渲染进一个隐藏容器而旧的 `ChatPanel` **残留**（DOM 里两个 `main`，第二个 `useChat` 在跑），且**在 run 终态帧更新期间**发起的导航有时根本不发 RSC 请求（headless 5/5 复现：点 "+ new thread" 无反应）。两条假设都被证伪：① 移除 client layout 里的 `usePathname` 不解决；② 关 `partialPrefetching` 不解决。决定性对照：同会话内「先 replace 到新 thread、run settle、再 push 回静态 `/chat` 父段」必卡，而「动态段之间」正常。最终处置：**(a) `next.config.ts` 关闭 `cacheComponents`/`partialPrefetching`**（对本 app 零收益——无 `use cache`、数据全走 `/api/v1`；换来 `/chat/[threadId]` 变普通动态路由，PPR 假死消失）；**(b) "新建 thread" 用保留哨兵段 `/chat/new` 而非静态父 `/chat`**，`/chat` 退化为服务端 `redirect("/chat/new")`（冷访问兜底，绝不做客户端目标）；**(c) 侧栏 active 行高亮走 `lib/activeThread.ts` 模块 store（`useSyncExternalStore`）不用 `usePathname`**，让 client layout 不订阅 router URL 数据；**(d) 导航一律 `<Link>` 不用命令式 `router.push`**（走 Next 自己的 prefetch/transition 管线，也顺带白拿 cmd/中键新标签）。

- **验证**：`make web-test` **115 passed**（+43 新用例：`titles` 16 含词边界截断/in-flight 去重/abort/限并发、`time`、`authcopy`、`codetext`、`markdown` 含 XSS/`javascript:`/gfm 表格/partial-fence 流式、`capabilities` 含脱敏与空态）；渲染断言全走 `react-dom/server` 的 `renderToStaticMarkup` ⇒ **无需 jsdom**（vitest 仍是 `environment: node`，只把初始 markup 当字符串断言）。`tsc --noEmit` 0 error、eslint 0 error（react-hooks v6）、prettier 干净、`next build`：`/chat/[threadId]` 为 ƒ Dynamic、其余静态。**变异自证 12 条全被杀**（首条 user 角色过滤、派生词边界、in-flight 去重、abort 守卫、cached 跳过、approval badge、link rel、409 文案、周界、`threadLabel` 优先级、copyText 去尾换行、`[object Object]` 泄漏——每条只改一处、跑完还原）。**headless Chromium 端到端 27/27、0 JS pageerror**：冷 `/`→`/login`、`/register` 建号→"account created"→登、重复注册→409 文案、登录→`/chat/new`、发消息→URL 变 `/chat/<uuid>`、markdown 的 h1/bold/列表/围栏代码+copy/外链 `rel` 全渲染、原始 HTML 不外泄、侧栏 thread 行显示**派生标题**、capabilities 渲染 tools 且 DOM 无 `.yaml`/hex/`sha256`、第二问追加（两个 answer）、新建第二 thread、侧栏切回第一 thread（历史正确、无串台）、**run 中途 reload 经 `active_run` 重挂补完**、死链 `/chat/<bogus>` 诚实报错、登出后 `/auth/me` 401。Python 侧未动，`make lint` 全绿且 `gen-ts-check` 无漂移（本片不改线格式模型）。

### M5 T5.5 跟进：crypto 非安全上下文修复 + 对话区 UI 收尾

- **crypto.randomUUID 修复（独立提交）**：`lib/api.ts` 的 `newClientMsgId` 直接调 `crypto.randomUUID()`——该方法只在安全上下文存在，经局域网 IP 明文 HTTP 打开时为 `undefined`，发送在请求发出前就抛、聊天框不显示任何消息（浏览器冒烟只跑 `127.0.0.1` 安全上下文，漏掉了）。改为回退链 `randomUUID → getRandomValues 组 UUIDv4 → Math.random 兜底`；+4 vitest 覆盖三分支，并以 `http://LAN-IP` 实测确认 `randomUUID` 缺失下发送仍能起 run。

- **对话区 UI 收尾（用户手动提交 T5.5 后提出）**：侧栏已承载身份/新建/登出，故
  1. 删除 `ChatPanel` 顶部 header（thread 标题/`new thread`/`sign out` 按钮随之移除，`headerError`/`threadLabel`/`user`/`signOut` 依赖一并清；`main` 加 `pt-12 md:pt-0` 给移动端 ☰ 触发器让位）。
  2. `MessageRow` 不再显示 `you`/`assistant` 角色标签——**user 右对齐气泡、`max-w-[66%]`**，assistant 全宽 markdown，system/tool 保留角色标签（"保持不变"），status note 仍显示。
  3. `send`/`stop` 按钮移进输入卡片右下角（textarea `resize-none` + `pb-12` 让位）。
  4. 侧栏 `+ new thread` → `+ New chat`。
  5. 输入框：去掉上方那条 `border-t` 隔离线（卡片自身边框已够）；send/stop 按钮缩为 `text-xs py-1` 浮在卡片右下、`pr-20` 给按钮让出横向空间。textarea 定为**固定两行高**（`rows={2}`、`h-14`、`overflow-y-auto`）——超过两行只在框内滚动，不再随输入增高（headless 实测：填 12 行文本框高恒 56px、scrollH 289>clientH 56）。
  6. 对话滚动条移到页面最右：`main` 改全宽（去掉 `mx-auto max-w-3xl`），滚动容器 `min-h-0 flex-1 overflow-y-auto` 撑满主区右缘，`max-w-3xl` 居中只作用在**内层**内容容器上（滚动区与 composer 各包一层 `mx-auto max-w-3xl`）——于是滚动条贴页面右边、与居中消息之间留出约 172px 间隙，不再贴着消息（headless 实测 scroller 右缘=视口宽 1400、消息列右缘 1228）。
  7. **自动滚到最新**：`ChatPanel` 持 scroller ref + `pinnedRef`，`useEffect([rows])` 在钉底时 `scrollTop=scrollHeight`（`rows` 随每个流式 delta 变，故跟随输出无需计时器）；`onScroll` 据「距底 < 80px」更新钉底位——用户上滚重读历史时钉位释放，流式不再把人拽回底部；发送与切 thread 无条件重钉（是用户主动行为，要看新内容）。headless 实测：溢出后发送→视图跳到底（top=max=962）；流式中上滚→视图留顶（top=0 而 max=1382）且回答照常完成。
  8. `next.config.ts` 加 `devIndicators: false`：去掉 `next dev` 左下角的黑色 "N" 徽标（框架生成物体验的附属件，非本产品要交付的东西；dev 报错仍走终端与浏览器 console）。**注意：config 变更需重启 dev server 才生效**——已跑着的 dev 进程不会热加载 `next.config.ts`。
  +4 `messagerow.test.tsx`（右对齐/max-w/无 you-assistant 标签/system 保留标签/note 显示）。`make web-check` 123 passed、tsc/eslint/prettier 干净、`next build` 通过；headless 实测确认 header 消失、user 贴右且宽 ≤2/3、send 在输入框内、"New chat" 就位。
