# vanilla-agent 进度日志 · 历史存档（M0–M11、M14–M16）

> 已收官里程碑的**计划修订索引**（§1）与 **TODO 实现/验证记录**（§2），承接 `docs/plan.md` §9/§14 移出的内容。
> **本文件冻结**：日常进度不修改它；只在新里程碑开启时，把 `docs/progress.md` 中收官里程碑的整节移入此处（索引按日期序插入、记录节按原节序追加）。维护规则详见 `progress.md` 头部。
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（r1–r3.107）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。
> r3.27（T5.2 服务入口切片）属 M5 内容，随 M5 各节移入 `progress.md`。

- **2026-11-17 r1**：初版规划，13 里程碑 / 69 TODO。四项选型：官方 mcp SDK、多用户 + 会话、Docker 沙箱隔离、前端 v1 = 聊天 + 审批（ADR-001…014）。
- **2026-11-20 r2**：装配面（skills / tools / subagents / MCP / plugins / permissions / hooks）全部改为仓库配置文件（ADR-015、§5）；DB 表 25→14（§6）；新增 M1 配置层；删除权限 `always` 档、`session` 授权改为进程内 TTL（ADR-009、§4）；里程碑 14 个。
- **2026-11-20 r2.1**（文档自审）：鉴权豁免改为显式白名单（§7）；CSRF 豁免登录/注册并明确 token 签发点（§8.3、T3.4）；`EventType` 改为合法 StrEnum 写法（§4）；删除无消费者的 `SESSION_SECRET`（§11）；部署形态定为 service 跑宿主机（§8.4、T13.6）；`.gitignore` 与依赖下限修正并入 T0.1；"空 `tests/` 时 pytest 退出码 5"写进验证门槛（T0.1/T0.4）。
- **2026-11-20 T0.1a ✅**：`.gitignore` 加固 + 依赖下限收紧到实际解析版本。验证见 T0.1a 行。
- **2026-11-20 r2.3 / T0.1b ✅**：新增 `pydantic-settings` / `pyyaml` / `mcp` 与 dev 工具链；补 `pytest-asyncio` 配置。验证见 T0.1b 行。
- **2026-11-20 r2.4**：撤销 T0.1c —— mcp 的 client 包在模块级 import server 代码树，import 级约束不可执行。结论落在 ADR-007 与 §12。
- **2026-11-20 r3**：六项开放问题定案（§13.1 D1–D6）。provider 仅 `base_url`/`api_key`/`model_name` + 通用参数、不接 Azure（ADR-001）；凭据全局一把（§8.10）；**开放注册且无 admin 角色**（ADR-004、§6、§7、§8.2、§8.11）；`session` 授权维持 thread 内（D4）；容器网络三档可配（D5）；配置变更维持"建议片段"（D6）。运维动作改走 shell（SIGHUP + CLI），用户侧新增脱敏 `GET /capabilities`。
- **2026-11-20 r3.1（D8）**：沙箱网络**缺省档定为 `none`**（§5、§8.4、T1.5 / T6.3 / T6.4 / T6.6 / T13.7③）。连带三条要求：镜像预烘焙工具链、网络失败可读化、必须有一条"全程无网冒烟"。§13 重组为 13.1 / 13.2 / 13.3。
- **2026-11-20 r3.2**：清除本文中的部署环境指纹与决策过程叙述，§14 重写为本变更索引；相应规则写入 CLAUDE.md。
- **2026-11-20 r3.3 / T0.2 ✅**：`app/core/env.py` 部署面 env 收口（白名单 + fail-fast + 路径锚定 `REPO_ROOT` + `.env` 装载）。验证见 T0.2 行。
- **2026-11-22 r3.4 / T0.3 ✅**：M0 基础设施四件套 `app/core/{ids,clock,errors,logging}.py`（UUIDv7 单调 id / 可注入时钟 / AppError 层级与 HTTP 信封 handler / 结构化 JSON 日志 + request id + secret 脱敏）。验证见 T0.3 行。衍生事项已并入 T0.4（`.gitignore` 补 coverage 产物）。
- **2026-11-22 r3.5 / T0.4 ✅**：仓库根 `Makefile`（lint/test/dev/config-check/sandbox-build/gen-ts，未来目标带守卫）+ `tests/unit/test_repo_hygiene.py` 三层卫生断言 + `.gitignore` 补 coverage 产物。验证见 T0.4 行。
- **2026-11-22 r3.6**：静态类型门 **mypy → pyright**（用户定案）：dev 依赖替换、`[tool.pyright]`（standard 模式，include=app+tests）、Makefile lint 目标跟随；现库两目录 0 错误。理由与复现性注意见 §10 静态行。历史 TODO 验证栏中的 mypy 记录不改写（那是当时实际执行的命令）。
- **2026-11-23 r3.7 / T0.5 ✅（M0 收官）**：`docs/architecture.md` 成文并通过人工评审 —— plan 之外的稳定系统描述（形态/不变量/配置面/事件与 API 协议/安全姿态/边界契约），头部定义与 plan 的 drift 规则。M1 起：契约变更先改 plan，再同步 architecture.md。
- **2026-11-23 r3.8 / T1.1 ✅**：`app/config/schema.py` 配置层字段词汇表（六文件根模型 + skill/agent frontmatter；strict+forbid+frozen；`*Input` 枚举别名；SecretStr；闭集工具目录与硬上限常量；决策性默认值 D8/§8.10/§8.11/ADR-007/009/010 落点）。验证细节见 T1.1 行。遗留评审点一条：`permissions.allowed_modes` 缺省不含 `bypass`（本项自订，同 D8 姿态）。
- **2026-11-23 r3.9 / T1.2 ✅**：`app/config/loader.py` + `app/config/issue.py` —— 读/展开/校验/收集四段流水线，`ConfigIssue` 一次报全（§4 四字段原样，`issue.py` 独立模块、snapshot 再导出）；`${env:}` 单遍展开 + `${file:}` 指名拒绝 + 空值拒绝且不回显；`plugins[].path`/command hook `target` 词法收束在 config 目录内；SafeLoader + 重复键拒绝；`LoadedConfig.sources` 携 sha256 供 T1.3 快照。六套 `tests/fixtures/configs/` 目录 + 30 用例，全套 326 passed、config 覆盖 99%。验证细节见 T1.2 行。
- **2026-11-23 r3.10 / T1.3 ✅**：`app/config/snapshot.py` —— `ConfigSnapshot`（frozen，version/loaded_at(clock)/sources sha256/六模型/存活 warnings，`validate()` 收两条 cross-file mode 冲突）+ `ConfigStore`（无锁读 `current`；写路径全过锁；`swap()` 全绿才原子替换且强制 version 恰好 +1；`reload()` 失败保留旧快照、异常收进 `ReloadReport`；`bootstrap()` fail-fast）。`ConfigIssue` 由 snapshot re-export（类对象唯一住 issue.py）。`CONFIG_PERMISSIVE` 消费点移交 T1.8。18 用例、全套 344、config 层覆盖 99%（仅 loader 通用 OSError 防御 3 行未覆盖）。验证细节见 T1.3 行。
- **2026-11-23 r3.11 / T1.4 ✅**：`app/config/merge.py` + loader 的 `*.local.yaml` 覆盖层（`load_local_overlays`/`OverlayBundle`，与 roster 共用摄取管线）——权限规则/hooks/MCP server 并集 + 逐条 `Origin` 溯源；四类同名冲突跨源 error（同源重复合法）；未注册 error、disabled warning；`PluginContribution` 类型级禁 policy/default_mode；local 整文档替换、gate 关时 warning 不静默；`ConfigSnapshot` 增 origins 且 `__post_init__` 强制对齐。`CONFIG_ALLOW_LOCAL` 接线 → T1.8；contributions 生产者 → T12.5；skills/agents 目录扫描并入冲突空间 → T9.2/T10.1。18 用例、全套 363、config 覆盖 99%。验证细节见 T1.4 行。
- **2026-11-24 r3.12 / T1.5 ✅**：`config/` 初版九文件（六根 YAML + 示例 skill `summarize-file` + 示例 agent `reader` + README 职责/改动清单）；缺省姿态显式钉死：`network_mode: none`（D8）、写类工具关、http_fetch deny-all、`disallow_bypass: true`、allowed_modes 无 bypass、`${env:}` 引用仅 `OPENAI_API_KEY`（D2）。`tests/unit/test_shipped_config.py` 对真实目录跑完整管线（8 用例，零 findings 装配）。"make config-check 通过"按 T0.4 设计现为 SKIP，T1.6 落地自动转硬门槛；§8.11 非 loopback 报 error 为 T1.6 项。全套 371 passed。验证细节见 T1.5 行。
- **2026-11-24 r3.13 / T1.6 ✅**：`app/config/check.py` + `python -m app.config check|dump` CLI + `app/__main__.py` 哨兵（`make config-check` 自此为硬门槛，Makefile 零改动）。分层：核心管线复用（audit 模式占位符填充未设 env 引用 + warning 点名）→ 明文密钥逐行扫描（含 *.local.yaml 与注释；sk-/PEM/JWT 全类型、长 base64 仅 YAML；`config-check:ignore` 本行逃生）→ 引用完整性（skill 只可引用已启用工具/注册 server；`mcp__<srv>__*` 通配按字面 server 段校验；agent model/mode 边界前移；plugin 目录/hook 脚本存在性）→ §8.11 监听闸门（open+非 loopback=error、未声明=warning）→ §8.10b 定值 warning → config/ 未知文件 warning → `.env` 近似 typo error（**T0.2 遗留项 5 关闭**）。core/env 增 `LISTEN_ADDR`（白名单 10→11，§11 同步）、`read_dotenv`、`default_dotenv_path` 公开。29 用例、全套 405；仓库真实 config/ 通过（0 error + open 注册可见性 warning）。验证细节见 T1.6 行。
- **2026-11-24 r3.14 / T1.7 ✅**：`app/config/trust.py` —— §8.7 信任边界一检测器两口径：`ConfigStore.bootstrap/reload` 错误即拒绝（dev 开关降级为 DEV MODE 响亮 warning、无第二跳过开关），config-check 聚合单条 warning（开发机 lint 不炸、部署面可见）。检测：config/ 全条目 world-writable/属主==服务 uid；command hook 另加存在/可执行/元字符。README「信任边界」节同步标红开发启动要求（CONFIG_ALLOW_LOCAL=1）。9 用例、全套 414、trust 93%、config 层 91%。验证细节见 T1.7 行。
- **2026-11-25 r3.15 / T1.8 ✅（M1 收官）**：装配面出口齐——`report` CLI（审计+合并视图+sources）、`/capabilities` 与 `/mcp/status` 只读端点（红线由响应模型构造性成立+原文正则扫零命中；`TOOL_METADATA` 为 T6.1 迁移锚、skills/agents 每请求扫盘为 T9/T10 快照索引前的 UI 预览——两处临时性均在 docstring 声明）、`SighupReloader`（合并、响亮日志、drain/pending；信号是唯一 reload 触发器，§7 无 HTTP 端点兑现）、无-admin 源码守卫用例。16 用例、全套 430、app/api 100%。验证细节见 T1.8 行。
- **2026-11-25 r3.16 / T2.1 ✅**：`app/db/sqlite.py` —— SQLite 连接工厂 + asyncio 访问层：pragma 集 fail-fast（含 WAL 实成验证与版本下限守卫）、写单线程 executor（事务=单个 executor job，构造上不可交错）、`mode=ro` 连接池读并发（整回调一个快照事务）、`write(fn)` 与 `transaction()` 两个事务面、取消安全的收尾等待与同任务嵌套防呆。21 用例、全套 451、app/db 91%。验证细节见 T2.1 行。
- **2026-11-25 r3.17 / T2.2 ✅**：`app/db/migrate.py` + `migrations/0001_init.sql` —— 14 张运行时事实表（STRICT、列级 CHECK 闭集取自 §4/§6 字面值、级联图以"抹除用户=抹除其数据"为轴而 audit_log SET NULL 留存）；`schema_version(version, applied_at, name)` 由 runner 自建；逐文件显式事务（`complete_statement` 拆句，不用会隐式 COMMIT 的 `executescript`）、幂等重跑、历史不可变（gap/删除/重命名/乱序/重号全是点名错误）、文件内事务控制语句拒绝、`migrate_database()` 为 T5.2 lifespan 钩子（先迁移后开池）。20 用例、全套 471、migrate 100%。验证细节见 T2.2 行。
- **2026-11-25 r3.18 / T2.3 ✅**：`app/db/event_log.py` —— `append→EventRef(cursor,seq)`（seq 事务内 `MAX(seq)+1` 按 run 计，写连接串行⇒无竞争）、`replay(thread, after_cursor, limit, visibility)` 游标分页、`EventBatcher` 拉式批量（每 N 个或 200ms 合并成**一个写事务**；"合并"=事务合并而非 delta 内容拼接，拼接留待 M4/M5 payload 定型且会破坏每 delta 游标粒度——决策写入 docstring）。15 用例、全套 485、event_log 100%。验证细节见 T2.3 行。
- **2026-11-25 r3.19 / T2.4 ✅**：六组 repo（threads/messages(+part)/runs/tool_calls/usage/compactions）+ `app/core/principal.py`。§8.2 防呆落成 API 形状：所有方法第一参数 `Principal`、**无 user_id 参数**；无 user_id 列的表（message_part/tool_call/event_log/compaction）经父表 JOIN 强制谓词；越权读=`None`/`[]`，越权写=`NotFoundError`（与"不存在"不可区分）。**T2.3 的 `event_log` repo 在集成中被抓到越权读洞（replay 只按 thread_id 查）——已回填 principal 参数**，`EventBatcher` 构造时持有 principal。集成验证：建 thread→写消息→跑 run→读回顺序一致（message seq、part id、tool_call 序、thread.last_run_id、usage totals）；`client_msg_id` 幂等去重返回同一行。21 新用例、全套 506、app/db 96%（event_log/usage/migrate 100%）。验证细节见 T2.4 行。
- **2026-11-25 r3.20 / T2.5 ✅**：`app/db/artifacts.py` —— 内容寻址 artifact 存储：sha256 UQ 全局去重（首写溯源）、`<DATA_DIR>/artifacts/<sha[0:2]>/<sha>` 原子落盘（tmp+replace，文件先行 DB 随后，dedup 命中自愈缺失文件）、大小上限（put 前置 / put_file 流式中）、stdlib magic+NUL/UTF8 判定（无 libmagic）、§8.2 经引用链 scoped get。15 用例、全套 521、artifacts 100%。验证细节见 T2.5 行。
- **2026-11-25 r3.21 / T2.6 ✅（M2 收官）**：`app/db/audit.py` —— `AuditAction` 闭集枚举（plan 七项 + 五个已规划消费者前向声明：T3.3 CLI 两件、§8.11(c) 异常用量、T13.4 两道闸门）；`AuditRepo.record/list`（principal 可空=匿名事件、detail 过 §8.6 redactor 后才落库）+ `record_sync/list_sync` shell 支路（跨用户读只在 CLI，HTTP 面无此能力）；**append-only 结构性成立**（模块无 UPDATE/DELETE 语句、repo 无 delete/purge/update 方法，双守卫用例）；**无 HTTP 写入路径**=import 边界守卫（app/api 零引用）+ 路由装饰器静态扫描（无 audit 形路径）。10 用例、全套 531、audit 100%。验证细节见 T2.6 行。
- **2026-11-25 r3.22 / T3.1 ✅（M3 开工）**：`app/auth/passwords.py` + `app/auth/__init__.py` —— stdlib `hashlib.scrypt(N=2**15, r=16, p=1, dklen=32)`（64 MiB），**参数串进 `users.pw_alg`、`hex(salt)$hex(dk)` 进 `users.pw_hash`**，行自描述⇒升级只需改 `DEFAULT_PARAMS` 一处 + 登录成功时重写；`hmac.compare_digest` 比较；`maxmem` 显式抬高（OpenSSL 默认 32 MiB 上限低于本代价，否则每次哈希都炸）；未知账号走 `verify_missing_user()` 同样付一次 KDF（防时序枚举，T3.2 必调）。错误分两类且**刻意不是 `AppError` 子类**（core 的注册表测试枚举全部 AppError，crypto 模块不该靠 import 顺序决定它）：`PasswordInputError`(ValueError，写侧拒空/超 1024 字符/孤立代理对) / `PasswordDataError`(RuntimeError，库内材料坏⇒与"口令错"在日志里区分)，由 auth service 映射 HTTP。§8.1 与 architecture.md §8 同步成文。90 用例、全套 623、passwords 100%。验证细节见 T3.1 行。

- **2026-11-25 r3.23 / T3.2 ✅**：`app/auth/{sessions,deps}.py` + `app/api/auth.py` + `app/db/{users,sessions}.py` —— cookie session 全链：`secrets.token_urlsafe(32)` / DB 存 sha256 / **吊销=删行**（无 revoked 标志可遗忘）；滑动两条阈值（剩余 ≤ TTL/2 才续期并重下发 cookie、`last_seen_at` 1h 粒度）⇒ 每个请求最多一次读；**`status='active'` 谓词在 session 解析查询的 JOIN 里**⇒禁用即刻掐断在世 session；未知/口令错/已禁用三者同一条 401 文案且都付一次 scrypt（防时序枚举），未知账号与已禁用都不碰本人凭据行；登录的 `last_login_at`+参数升级+session 插入**一个事务**；改口令需当前口令 + 吊销其余 session（保留当前）+ `password_changed` 审计；`AuditAction` 增 `login_failed`（匿名行）/`password_changed`。§7 鉴权为**全局中间件 + 显式 (方法,路径) 豁免表**（配错 fail-closed），`AuthedPrincipal`/`AuthedSession` 依赖再兜一层。§8.2 的 pre-auth 例外在 `app/db/{users,sessions}.py` 文档化并有用例钉住边界；`users.status`/配额**无任何异步写路径**（只有 CLI sync 片段，守卫用例）。96 用例、全套 719、六个新模块 100%。验证细节见 T3.2 行。
- **2026-11-25 r3.24 / T3.3 ✅**：`app/core/ratelimit.py` + `app/auth/registration.py` + `POST /auth/register`（`app/api/auth.py`）+ `scripts/{_ops,list_users,disable_user,set_user_quota}.py` + `AuditAction` 增 `user_registered`/`user_enabled` —— 开放注册的判定顺序即安全性质：`open` 开关 → `register_attempt` 桶（畸形请求也计数、先于 scrypt 消耗）→ 邮箱形状/口令强度（下限 12 写在代码，非配置）→ `register_day` 桶（只 check）→ 唯一性预检 → 哈希落库 → **才** `record(day)` → 审计；故「超限 429 且不落库」结构性成立。限速器是进程内单调时钟滑窗（重启即清、多进程放大），定位=§8.11 的刹车而非 Q9 的墙；无对端地址时共用一个桶（更严）且不污染 `users.register_ip`。运维 CLI 三面：`list_users`（只读连接、列白名单投影、`--status` 过滤在 LIMIT 之前）、`disable_user`（幂等且 no-op 不写审计；**不删 session 行**，靠 T3.2 的 `status='active'` JOIN 掐断，`--enable` 可无感恢复）、`set_user_quota`（≥1/≥0 由 schema 同源校验）；两个写脚本把改列与 `record_sync` 放进同一个 `BEGIN IMMEDIATE` 事务；三者共用 `scripts/_ops.py`，给了 `--database` 就完全不读部署环境（应急禁用不需要 provider key）。`UserRepo` 增 sync 面 `get_sync`/`get_by_email_sync`；`build_router` 改为必填 `registration` + `get_policy` 可调用（每请求读快照 ⇒ reload 即生效，且 app/auth 不 import app.config）。scripts/ 纳入 `make lint`。25 个 CLI 子进程用例（真 `sys.executable`、真库、退出码）；96+ 新用例、全套 812 passed；registration/ratelimit/api/auth/db 侧全部 100%。验证细节见 T3.3 行。
- **2026-11-26 r3.25 / T3.4 ✅**：`app/auth/csrf.py` + `app/auth/sessions.py`（登录限速两桶）+ `app/core/ratelimit.py`（`forget`）+ `LoginConfig`（`schema.py`/`config/settings.yaml`）+ CSRF 签发点（`app/api/auth.py` 的 login/register/me，logout 清除）—— CSRF double-submit：`CsrfMiddleware` 纯 ASGI，非安全方法外一律要求 `X-CSRF-Token` 与 `vanilla_csrf` cookie 等值（`compare_digest`，空/空显式拒），豁免 `login/register`（§8.3 防新浏览器死锁）；**`vanilla_csrf` 故意不带 HttpOnly**（前端要读它回填 header），与 HttpOnly 的 session cookie 分开命名防"顺手加 HttpOnly"死锁所有认证 POST。token 签发点 = login/register 成功响应 + `GET /auth/me`（首屏必调，给 predates-T3.4 的 session 也补发），logout 清除。**中间件顺序 session→CSRF→route 做成装配事实**：Starlette 后加者外层，故测试里先 `add_middleware(CsrfMiddleware)` 再 `add_middleware(SessionAuthMiddleware)` ⇒ session 外层先跑 ⇒ `POST /auth/password` 无 session 得 401（§7 拒绝）而非 403（CSRF），用例专门钉这个方向。登录限速两桶（`login_email` 连续失败、成功即 `forget` 清零；`login_ip` 滑窗失败计数、成功不洗白防 NAT 洗白）经 `RateLimiter.check` 先于任何 scrypt/DB 读拦截（与注册同姿态：bound 64 MiB 的 KDF 与 `login_failed` 审计速率），失败路径经单一 `_login_failure` helper 消耗两桶+审计+抛 401（NoReturn，pyright 据此收敛 `user` 收窄），500（凭据损坏）**不**消耗桶。参数落 `settings.login`（与 registration 分桶，可 reload 改），`LoginPolicy` 跨过 app.api→app.auth 边界为 plain data（`login_policy(settings)` 是唯一映射点，seam 用例钉真实 `Settings()` 默认）；`SessionService.login(policy=None)` 关掉限速（service 层驱动 crypto/session 的用例用，生产必填）。`RateLimiter.forget(bucket,key)` 新增（含非空校验）。5 条验收逐条 ✓（新客户端 login/register 不被 CSRF 挡、带 token POST 成功缺 token 403、password 无 session 401、连续 5 失败锁定且第 6 次连正确口令也 429、注册超日限 429 不落库）；全套 **839 passed**；`csrf/sessions/api.auth/ratelimit/schema` 五模块均 **100%**；`make lint`（ruff/format/pyright 0 error）/`config-check`（0 error，2 条本机既有 warning）全绿；隐私 grep 干净。验证细节见 T3.4 行。
- **2026-11-26 r3.26 / T3.5 ✅（M3 收官）**：`app/workspace/{__init__,paths}.py` —— host 侧 per-user workspace 路径安全（ADR-006/§8.4）。布局 `data/workspaces/<user_id>/`、目录 `0o700`（`mkdir` mode 被 umask 掩 ⇒ 显式 `chmod` 定值）、文件 `0o600`。两层防御刻意不同：**(1) realpath 包含**（`resolve_within`）——候选经当前所有 symlink 解析后必须落在解析后的 root 内，故 `../..` 穿越与 symlink 指向外部是**同一条件**（"真实位置越界"），无 token 黑名单；落在内的 `..`（`a/../b`）**允许**（用户选定：判的是 resolved 结果不是字符串）；`resolve == root` 本身 → `InvalidPath`（root 是目录不是文件目标）。**(2) 写时 `O_NOFOLLOW`**（`open_for_write`）——open 的是 **lexical 名**（非 realpath 后的），因为 realpath 已摊平末段 symlink、open resolved 位置会"穿链写"；open 词法名 + O_NOFOLLOW 让内核在 open 当下拒绝末段是链接（连指向内部的链接也拒，`UnsafeWriteError`），补上 check 与 write 之间的 TOCTOU。域错误是 `WorkspacePathError(ValueError)` 家族（`InvalidPath`/`PathEscape`/`UnsafeWrite`），**不是 AppError 子类**（同 T3.1 crypto 教训：不进 HTTP 注册表、由将来说 HTTP 的工具层映射）。`user_id_segment` 把 id 当单段校验（拒 `/ \ .. . NUL`，UUID 实例归一）防畸形 id 自己变成 `../../`。35 用例逐条覆盖三验收 + 跨用户不可达 + 穿链写 + 中间目录 symlink（指内允许/指外拒）+ chmod 失败容忍 + 非 ELOOP 透传；paths.py **100%**；全套 **874 passed**；`make lint`/`config-check` 全绿；隐私 grep 干净。**M3 收官**；下一项 **M4 / T4.1**。
- **2026-11-27 r3.28 / T4.1 ✅（M4 开工）**：`app/agent/{__init__,model}.py` —— 模型接缝（provider-neutral）+ fold 装配 + `ScriptedModelClient`。§4 契约块已展开成实现口径（含调用约定 `stream = await client.stream(req)`），两处范围由用户选定：装配（delta→一轮）归 T4.1 的 fold（故 T4.2 退化为纯 chunk→delta 翻译、不持累积状态），状态机**不在本项**（`db/runs.py` 的两处 `TODO(T4.1)` 改指 T4.4，并在 T4.4 验证列显式列出 `cancelling` 去留与 SQL CHECK 对齐）。48 用例、全套 **932 passed**、`app/agent/model.py` **100%**、`make lint`（ruff/format/pyright 0 error）/`config-check`（0 error，2 条既有 warning）全绿、隐私 grep 干净。验证细节见 T4.1 行。
- **2026-11-27 r3.29 / T4.2 ✅**：`app/agent/openai_client.py` + `tests/fixtures/chunks/*.jsonl` + `httpx2`（dev 依赖）+ `make test-live` —— openai SDK → seam 事件的归一化层。三条由**实测**而非设计决定的口径：① SDK 在流式路径**不校验也不统一地强转**（`delta.content: 5` 原样是 int，`usage.prompt_tokens: "12"` 却被强转成 int）⇒ 字段读取全部类型检查、present-but-nonsense 报 `ProviderError` 且只带**字段路径**，畸形用例必须经 SDK 自己的解析器断言（手工 `model_construct` 的对象会撒谎）；② `None` 在这个 SDK **不等于省略**（会发 JSON `null`），只有 `openai.omit` 才不落 key ⇒ T4.1 的"None=无意见"在此翻译为 omit，且空 `tools` 必须"不发这个字段"（API 拒空数组）；③ provider 把 usage 发在 `finish_reason` **之后** ⇒ `Stop` 推迟到流干才发（其余事件照旧逐条流式）。另外：重试归 SDK（`cfg.retries`，实测 400 不重试 / 429 共 3 次）；上游文本不进信封（`str(APIStatusError)` 会回显我们的 prompt，§8.5）；没见到 finish_reason 即截断 ⇒ `ProviderError` 而非伪造 `Stop`；deprecated `function_call` 协议**报错而非忽略**（否则会当成"模型用散文答完了"）；SDK 自带 `httpx2` fork ⇒ app 层不 import 任何 http 客户端，测试经 `httpx2.MockTransport` 注入。48 用例、`openai_client.py` **100%**、全套 **979 passed + 1 skipped**、`make lint` 全绿；`make test` 加 `-m 'not live'` 使默认门结构上跑不到真实调用。验证细节见 T4.2 行。
- **2026-11-27 r3.30 / 修复 ✅**：`${env:}` 的展开源统一到 `app.core.env.config_environ`（dotenv 打底、进程环境覆盖其上、`dotenv_path=None` 关闭）——`app/main.py`（启动/reload）、`app/config/__main__.py`（CLI 预检）、T4.2 的 live 冒烟三处同源，`app/main.py` 不再自带合并。修掉 `make test-live` 看不见 `.env` 里 key 的问题（实测同一份 `config/`：`os.environ` 报 1 error 且 `settings=None`，合并后 0 error 且 key 解析成功），并纠正 T5.2 切片里**反向的优先级**（原先 dotenv 盖进程环境，与 `load_env`/CLI 不一致 ⇒ 陈旧 `.env` 会悄悄顶掉轮换后的 key）。5 新用例；全套 **984 passed + 1 skipped**；`make lint`/`config-check` 全绿。详见 §2「修复：`${env:}` 展开源统一」。
- **2026-11-27 r3.31 / T4.3 ✅**：`app/agent/context.py` + `ProviderConfig` 三态 scalar + `config/settings.yaml` 注释 —— ContextBuilder 从快照装配 `ModelRequest`：六段可寻址 system prompt（persona/环境/权限模式/tool catalog 摘要/skills 索引/untrusted 声明）、**拒 vs 滤**两条规则（model 与 permission_mode 越界 ⇒ `ContextError(code=…)` 拒；被关的 tool/skill ⇒ 消失 + note）、历史渲染（`thinking` 不回灌、一行可展开多条、`tool_result` 渲染时套 `<untrusted>` 且**内容里的本 tag 被中和**、缺字段按 code 丢弃）、chars/4 + 每消息开销的单调估算（三段分列，只用于水位；预算仍按 provider usage）。四条范围开工前由用户选定：persona 住代码（voice ≠ capability，`persona=` 是 T10.1 注入口）、tools/skills 是注入式接缝（T6.1/T9.2 填充）、不自建工具描述表、`provider.temperature/top_p` 升格为可空（`null`=不发该参数）。零 I/O 由 AST 守卫钉住（不 import `platform`/`os`/`app.db`/`app.tools`，无 `open(`）。82 用例、`context.py` **100%**、全套 **1067 passed + 1 skipped**、`make lint`（ruff/format/pyright 0 error）/`config-check`（0 error，2 条既有 warning）全绿、隐私 grep 干净。验证细节见 T4.3 行。
- **2026-11-27 r3.32 / T4.4 ✅**：`app/agent/{loop,events}.py` + `0001_init.sql` 的 run.status CHECK 就地收紧 + `runs.py` 状态机定稿 —— 主循环（纯函数 + 全量依赖注入）。
  **状态机定稿：6 态、没有 `cancelling`**：取消是 `run.cancel_requested` 位，`status='running' AND cancel_requested=1` 表达的正是"已请求取消、正在收尾"，且比合并成单一状态多保留"从哪个状态进入收尾"；崩溃后卡在 cancelling 的 run 与卡在 running 的需要同一种对账 ⇒ 多一个状态换不到新信息。
  **对齐 CHECK 的方式由实测决定**：本想按 plan 原话"改枚举走新迁移"，实测否掉 —— SQLite 不能 ALTER CHECK，标准重建配方（建表→copy→drop→rename）要求 `PRAGMA foreign_keys=OFF`，而**该 pragma 在事务内是 no-op**，`migrate.py` 的契约恰是每文件包一对 `BEGIN…COMMIT`；在事务内、FK 开启时 `DROP TABLE run` 会静默执行子表的 `ON DELETE CASCADE`（实测：event_log 行数从 1 变 0、无异常）。既然库内除 `schema_version` 外全是 0 行且尚未部署，**就地收紧 0001 + 删库重建**，并把"两侧相等"从散文升级为结构守卫：迁移测试解析 DDL 的 CHECK 值集合断 `== RUN_STATUSES`、断插入 `cancelling` 被 `IntegrityError` 拒。
  **取消的两张脸**都在 loop 收敛：`/cancel` 只置位（§7），每 turn 边界轮询；`task.cancel()` 让 `CancelledError` 从模型流抛出 ⇒ 终态写盘走 `asyncio.shield`（第二次 cancel 打断本 await，但写本身作为孤儿 task 在单写者 executor 上完成），记为 `cancelled` 并**正常返回不重抛**（重抛会让 T4.5 的 crash 分支把用户的取消盖成 `failed`）；被取消那轮绝不落 assistant 行。
  **错误分类 11 行**每行都有用例：`provider_error`/`model_stream_error`/`empty_response`/`response_truncated`/`content_filtered`/`max_turns_exceeded`/`wall_clock_exceeded`/ContextError 自带码/`internal_error`（先落终态**再重抛**保 traceback）/`cancelled`/`completed`。三条口径：截断与内容审查**不是成功**；空轮直接失败不重发（SDK 已重试过传输）；bug 不被洗成"模型的一种结局"。
  **写侧唯一**（不变量#1）：assistant 行（text/thinking/tool_call parts，`thinking` 入库但不回灌）、每个 tool result 一行 `role='tool'`、`usage` 台账 + run 行计数、`turn_count`、状态、事件；用户行归端点。tool result 的 `<untrusted>` 包裹在 loop 与 `render_history` 两侧共用同一个 `wrap_untrusted` ⇒ **在世轮次与重放历史逐字节相同**（守卫用例）。轮次预算从行上的 `turn_count` 起算（T8 恢复同一条 run 行）。
  56（loop）+ 29（事件词汇表守卫）+ 3（迁移守卫）+ 2（repo 守卫）用例，`app/agent` 六模块与 `app/db/runs.py` **100%**，全套 **1158 passed + 1 skipped**，`make lint`/`config-check` 全绿，隐私 grep 干净。
- **2026-11-27 r3.33 / T4.5 ✅**：`app/agent/runner.py` + `RunRepo.reclaim_active` + `app/main.py` 的 lifespan 回收调用点 —— 进程内 run 监督：**loop 是"一次运行"，runner 是持有者**（`run_turns` 是过程，不持状态；registry、cancel、崩溃兜底、开机对账归这里）。
  **四条职责各对应一个具名的失败**：① 一条 run 行在本进程只有一个 live task（不变量#1；registry 槽位在第一个 await **之前**同步占住，所以并发 start 不可能都通过）；② `cancel()` = 先写耐久位（§7 的事实，"没有 task 的 pending 行"也要留下）+ 翻进程内 token + **立即 `task.cancel()`**（用户选定；位够不到卡在 provider 流里的那一个 await，流只有一个 await，边界永远轮询不到）；③ 崩溃兜底**先读行**：已终态一个字都不改（吸收态），`RunReport.status/error_code` 一律取**行的值**而非报告者的判断；④ 开机把三个 active 态一律落 `failed/process_restarted`（用户选定；`awaiting_input` 的收窄——有 pending interrupt 才保留——写进 T8.1 行）。
  **两条由实现逼出来的口径**：终态写不进（DB 死了）⇒ 记日志 + `status=None` + 交给下次开机回收，**绝不重抛**（endpoint 返回 202 且刻意不 await run task，没人认领的异常只会变成 asyncio 噪音；`CancelledError` 是唯一继续传播的，`DrainReport` 靠它区分被打断的 run）；终态事件只在**本层真的写了行**时才发（重复的 `run.failed` 是矛盾不是确认），并且 supervisor 不读事件尾巴去猜有没有开着的 message 气泡 ⇒ 规则归 T5.1 的 reducer：**终态 run 事件若无配对 `message.completed`，气泡按 aborted 收尾**。
  **接缝的形状**：`RunSpec`（identity + LoopDeps + history）由建 run 行的调用方装配 ⇒ 本层永不读配置（它就是配置层当初预留的 `RunContext`）；`deps.cancel` 被**组合而非替换**（token → 调用方探针 → 缺省读 `run.cancel_requested`），所以绕过 manager 直接写位的调用方仍会在下个边界被看到；终态事件走注入的 `RunEventBus`（run-addressable，与 loop 的 `EventSink` 不同形），`EventLogBus` 是耐久实现、T5.1 的 EventHub 换在同一接缝。
  **全仓唯一没有 principal 的库写**是 `reclaim_active`（先例 `AuditRepo.record(principal=None)`）：一条事务的 compare-and-set（`UPDATE … WHERE status IN RUN_ACTIVE`，被抢先终态的行既不改也不返回），本进程在跑的 run 按 id 排除；事件按各行**自己的 user** 追加；有用例扫 `app/api/**` 钉死它不可从 HTTP 到达。
  42 用例、`runner.py` 与 `db/runs.py` **100%**、全套 **1201 passed + 1 deselected(live)**、`make lint`（ruff/format/pyright 0 error）/`config-check`（0 error，2 条既有 warning）全绿、隐私 grep 干净。**M4 收官**；验证细节见 §2 T4.5 行。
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
- **截至2026-12-02 / T6.1-T6.9 ✅ ⇒ M6 收官**: 略

- **2026-12-03 r3.52**：`app/permissions/` 落地 pattern 语法与匹配器：`deny > ask > allow` 效果优先、复合目标（bash 链/`move_file` 两侧）候选拆分、坏语法装载期拒绝；§13.2 遗留的两处 `default_mode` 双写已收口——settings.yaml 只留 `allowed_modes`，默认值单一真相归 permissions.yaml）。

- **2026-12-03 r3.53**：`app/permissions/modes.py` 落地模式合成：policy 闸 → 规则并集（operator ∪ `mode_presets[mode]`，preset 用合成 provenance 标签）→ plan 地板（副作用 kind 无条件 deny）→ bypass 降级（deny 仍硬）→ 属性表；`write_file`/`edit_file` 重归因 `destructive=False`（destructive 从此 = 毁数据），acceptEdits 的"编辑预批"界线改为纯属性表达。见 §2 T7.2 行。

- **2026-12-03 r3.54**：`app/permissions/engine.py` 落地并**接进生产**——`PermissionEngine` 实现 dispatcher 的 `ToolGate`，每条 run 由快照+线程模式构造注入；`GateDecision.effect` 加 `ask`（M8 前终局拒绝，行 `denied` + `permission_effect='ask'`，不加新线格式码）；loader 新增 permissions 文档的 `yaml.compose` 行号定位 → `Origin.line` → `rule_source` 真 `file:line`（无行号来源退 `#index`）；`PermissionResult` 落 types.py（frozen dataclass，suggested_* 恒 None 待 T7.4/T7.5）。见 §2 T7.3 行。

- **2026-12-03 r3.55**：`app/permissions/grants.py` 落地进程内 session grant 并接进 gate：key = `(user, thread, pattern)` 且**快照代次进 key**（无 TTL 计时器、无 reload 钩子），命中只降级 `ask`——deny 与 plan 地板不可翻越；`PermissionResult` 新增 `grant_pattern`（§4 字段集的一处成文偏离），`Runtime` 持一份 store 但**写入口仍为 0**（唯一写入者是 T8.2 的 resolve）。见 §2 T7.4 行。

- **2026-12-03 r3.56**：**T7.5 决定不做**。`PermissionResult.suggested_rule_yaml` 删字段——系统不再渲染“可粘贴的 YAML 建议片段”；状态标记新增 `➖ 决定不做`。（本行原写“替代路径 = `grant_pattern` + `rule_source`”，该说法已被 r3.57 纠正：那两个是运维/审计证据，不是给用户的出路。）连带改写 ADR-009、§9 T7.3/T7.5/T8.2/T8.5 行、§14 范围外清单、§13-D6、`config/README.md`、`config/permissions.yaml` 注释，以及 `docs/architecture.md` 三处（**其中 §8 不变量与 §9 合成序此前停在 T7.3 口径**：缺 grant 层、“内存 TTL 表” 措辞与 §13-D4 不符，一并补齐）。见 §2 决定记录。

- **2026-12-03 r3.57**：**受众规则明确（§13-D6 重写）**——① **受众边界只挡配置身份**——`rule_source` 的 `file:line`/`#index` 标签、配置文件名、schema 与 YAML 形状不进 prompt_json、不进事件、不进模型可读 tool result；而规则 `note` 与 `grant_pattern` 是**解释通道**，明确要显示给用户并回灌给模型（note 从此按对外文案写，内部信息写 YAML 注释）；② 用户侧只有 `once` / `session` / 拒绝三种结局，**既无 `always`，也没有任何“替代方案”的指向**（改配置是产品外的运维动作）。核出一条 **T7.3 起就存在的活漏**：`app/tools/dispatcher.py` 把 `GateDecision.reason` 原样拼进 tool result content，而 reason 句式内嵌 `file:line` + pattern + `note` 原文 ⇒ 每条 deny/ask 都把配置出处与运维注记喂进了模型上下文。列本身干净（无端点/事件读、TS 无字段）。据此**新增 T7.6（reason 去标识符）**，§9 分母 81→82（与 T7.5 取消相抵）。

- **2026-12-03 r3.58**：**T7.6 ✅，M7 收官**。`_reason`/`_grant_reason` 的句式去掉**配置身份**（`config/permissions.yaml`、`file:line`、`source#index`），保留机制名 + 规则 `note` + pattern（§13-D6 的解释通道）；`PermissionResult.rule` → `GateDecision.rule_source` → `tool_call` 列的指针链一字未动。附带把出厂两条运维自述口吻的 note 改成对外文案（行数不变，规则行号未移）。§9 计数 49/82，下一项 T8.1。见 §2 T7.6 行。

- **2026-12-03 r3.59**：**T8.1 ✅**。`app/db/interrupts.py`（`InterruptRepo`：CAS `settle`、no-principal 的 `expire_overdue`，0001 已冻结的表自此有了第一个写者）+ `app/hitl/interrupts.py`（`Interrupt` 契约模型 + `InterruptService`：写库→`awaiting_input`→`INTERRUPT_RAISED`→Future 等待；resolve 幂等唤醒；timeout→expired；cancel→cancelled）+ **开机回收收窄落地**：`reclaim_active` 返回 `(reclaimed, kept)`，有 pending interrupt 的 `awaiting_input` 行保留、其余照旧，且 `reclaim_dangling` 先把超时已过的 pending 落 `expired`（保留必须有界）。`interrupt.raised/resolved` 载荷类型化并进 gen-ts（词表无 `INTERRUPT_EXPIRED`，expired/cancelled 借 resolved 事件带 `status` 表达）。见 §2 T8.1 行。
- **2026-12-04 r3.60**：**T8.2 ✅**。dispatcher 的 ask 分支改为 interrupt 驻留（新 `ApprovalChannel` 协议；行停 `pending`、`mark_running` 之前 await；deny/expired/cancel 三出口各自先落终态行）；问题文本仍由引擎拥有（`GateDecision.ask: PermissionAsk`，`ask` ⟺ `effect=="ask"` 由 `__post_init__` 钉住）；`app/hitl/prompts.py`（`type=permission` 的 prompt/answer 线模型，并进 gen-ts）+ `app/hitl/permission.py`（`SessionGrantStore` 的**唯一**写入口：pattern 只从行里读、generation 在世取 `run.config_version`／续跑取当前代；audit `approve`/`deny`/`session_grant`）；`app/api/interrupts.py` 两端点；人等待时间经 `ToolOutcome.waited_ms` 从 run 墙钟退还；跨重启续跑落地（`latest_for_tool_call` 读回已答记录、`RunAssembler.resume` 重建同一 run 行并**真重放**已批准的调用、`ResumePoint` + `repair_history(pre_answered=…)` 防重复补答）。见 §2 T8.2 行。
- **2026-12-04 r3.61**：**T8.3 ✅**。`app/tools/builtin/ask.py`（`ask_user`：1-4 问 / 2-4 选项 / multiSelect / Other 自由文本，含 `QuestionChannel` 接缝与 `render_answers` 回灌格式）+ `app/hitl/prompts.py` 的 `question` 两个线模型 + 新 `app/hitl/questions.py`（双侧策略：三分支采纳、答案按行校验、不 mint grant、不写 audit）+ 新 `app/hitl/answers.py`（`/resolve` 的按-kind 分发，`Resolution` 上移到机制层）+ 三处契约新增（`ToolSpec.self_bounded`、`ToolContext.questions`/`tool_call_id`、`ToolFailure.hitl_unavailable`）+ `ToolCallRepo.reassert_running`（不重写 `started_at` 的 `running` CAS）+ `_resumable_calls` 认领 self-bounded 的 running 行 + `ask_user` 随本项默认 enabled。见 §2 T8.3 行。
- **2026-12-05 r3.62**：**T8.4 ✅**。新 `app/permissions/thread_modes.py`（`ThreadModeStore`：`(user, thread, 快照代次) → mode`，照 `SessionGrantStore` 的姿态——内存、有界 + LRU、prune-on-sight、无计时器、不写库；读取一律经 `enforceable_mode`/`resolve_thread_mode` 的**夹紧**：不在 `allowed_modes` 或为 `bypass` ⇒ 回落出生值 + drop + warn 一次）+ 新 `app/tools/builtin/plan.py`（`enter_plan_mode`/`exit_plan_mode`：`kind=meta` + `read_only` ⇒ 权限卡不会叠在 plan 卡上，且 plan 态内可自我出口；仅 exit 声明 `self_bounded`；`PlanChannel{enter,request}` 走 `ctx.plans`，无通道 ⇒ `hitl_unavailable`，半接线 ⇒ `ToolContractError`；五支结束全走 `ToolResult.metadata["waited_ms"]` 退墙钟）+ 新 `app/hitl/plans.py`（`PlanModes` 双侧：run 侧三分支 + **采纳已终态的行时按行重落 effect**（`(iid, 代次)` 去重审计）；答案侧"行 CAS → effect → audit"次序、mode ∈ 行上候选集、`scope` 与未知 mode 一律拒、prompt 读不懂 ⇒ 落答案**不切档**）+ `hitl/prompts.py` 的 `PlanPrompt`/`PlanAnswer`（边界常量反向 import 自工具模块）+ `hitl/answers.py` 路由 `plan_approval`（四类只剩 `elicitation` 未路由）+ `permissions/engine.py` **一次解析喂五处**（`PermissionAsk.mode` 原先取出生 mode）+ `agent/context.py` 的 `mode_source`（`_Assembly` 改按 mode 缓存、只动 `permissions` 段、时间戳钉在 run 出生刻；`params_json` 加 `permission_mode_live` + 稳定 note 码 `mode_switch_in_session`）+ `AuditAction.THREAD_MODE` + `GET /threads/{id}.effective_permission_mode`（只读句柄，写者守卫钉住）+ `config/check.py` 对 plan 工具上 `ask`/`deny` 规则报 warning + `tools.yaml`/`schema.py` 两侧同时翻 enabled。
- **2026-12-05 r3.63**：**T8.5 ✅**（前端审批 UI，纯 web 层 + 一处 dev 脚本；**无任何服务端线改动**——`Interrupt`/`InterruptPage`/`ResolveBody`/`ResolveResponse` 与两类 `interrupt.*` 事件载荷在 T8.1–T8.4 已全部进 gen-ts）。新增 `web/src/lib/interrupts.ts`（纯层：行的 `type` 决定 prompt 读者、逐字段 narrow、队列 store 的状态转移、`delivered`/`resume_reason`/400·409 的句子唯一作者、"整条调用"的配对与歧义即不显示）+ `web/src/lib/useInterrupts.ts`（唯一 fetcher：`GET /interrupts?status=pending` + `POST /resolve`，触发集 boot/SSE 帧/答完/tab 回前台，**无轮询**）+ `web/src/components/ApprovalCard.tsx`（贴底非模态 tray，三类卡共用一个 resolve）；`reduce.ts` 自此折叠 `interrupt.raised|resolved`（不再落 `ignored`）；`ChatPanel` 挂 tray、`Sidebar` 挂角标（头部计数 + 按 `last_run_id` 标记线程行）；`scripts/dev_fake_provider.py` 新增 `--interrupt-demo approval|question|plan`（手动验证的唯一入口，见 §2 T8.5）。§9 T8.5 行的 `ApprovalDialog` 成形为**非模态卡片**（成形偏离，理由与先例见该行）。顺带修 T8.4 遗留：`useChat.asDetail` 未带 `effective_permission_mode` ⇒ `web` 的 `tsc` 在 HEAD 上是红的。详见 §2 T8.5。
- **2026-12-08 r3.64**：**T8.5 跟进两则（T8.5 提交后用户提出，只动 `web/`）**。① 审批回执 3s 后自动淡出（timer 挂 `useInterrupts`，纯层不动）；② `Markdown.tsx` 的 `CodeBlock` 由深色改**浅灰**（体 `bg-stone-100`、header 深一档 `bg-stone-200`），header 显示围栏自报的语言（**反转 T5.5 的「不给语言标签」决定**，新口径：标签只是 fence 的词、不做别名表），并修好 copy 按钮在明文 HTTP/LAN 下静默无效——`navigator.clipboard` 在非安全上下文根本不存在，补 `textarea` + `execCommand` 回退（新 `lib/codetext.ts:writeClipboard`，语言标签同批新增 `blockLanguage`）；审批卡的「整条调用」`<pre>` 一并转浅保持同色族。见 §2「T8.5 跟进」。
- **2026-12-08 r3.65**：**T8.5 跟进（二）：中文输入法下回车不误发**（bug 修复，只动 `web/`）。composer 的 `onKeyDown` 此前只问 `key === 'Enter'` 与非 Shift，没问这一下按键此刻归谁；IME 组合态里回车是**选词提交键**，于是候选未落成汉字就连同拉丁字母一起发出。判据移入纯函数 `lib/keyedit.ts:submitsOnEnter`（三个证人任一成立即视为组合中：事件 `isComposing`、`keyCode === 229`、组件跟踪的 compositionstart/end 位；`onBlur` 清位作安全阀，防组合以未被看见的方式结束后回车永久失效）。见 §2「T8.5 跟进（二）」（vitest 256 → 263）。
- **2026-12-08 r3.66**：**T8.6 ✅（M8 收官）**。新 `app/agent/steering.py`（`SteerQueue`：`seq > watermark` 的消费式游标 + `steer_content` 复用 `render_history` + 三个界 `STEERS_PER_BOUNDARY`/`MAX_QUEUED_STEERS`=8、`MAX_STEER_CHARS`=4000）+ `app/db/messages.py` 的 `list_run_messages`/`count_steers_pending` 与 `kind:'steer'` 行标签（无新表、无新列、无迁移）+ `LoopDeps.steers` 第三个边界接缝（次序 cancel → wall clock → steers → build；`_inject_steers` 只 append 不写行）+ **`repair_history` 的第 0 遍 `regroup_tool_answers`**（行序里引导能落在「开调用的 assistant」与「答调用的 tool」之间 ⇒ 不重排则用过 `/steer` 的线程重启后永久不可 resume）+ 词汇表首个新增事件值 `message.steered`（27，`MessageSteeredPayload` 进 gen-ts）+ 稳定 note 码 `steered_in_session` + `RunAssembler.steer` 走 `submit` 的 `_ThreadGate` + `POST /threads/{id}/steer` 路由（202 + 行事实 + 具名拒绝）+ 前端：run 活着时 Enter 变引导、`no_active_run` 回落成新回合、`SendOutcome` 让失败不再清空草稿、`reduce.ts` 折 `steers`、`transcript.ts` 三态句子。parked 语义定死「允许，排在答案之后」（`run_status` 说出口）。见 §2 T8.6。
- **2026-12-09 r3.67**：**收口 947defd 留下的 4 个既有失败**（守卫与被改的 posture 脱钩，非 T8.6 引入）。`test_shipped_config.py`：`EXPECTED_ENABLED` 补四个写类工具、`EXPECTED_DISABLED` 只剩三个"无 handler"的元工具，注释改成"一组因由"并写清 **enabled 位不是安全声明**（真正的界线在 `modes.py` 的 `read_only`/`destructive` 与 `disallow_bypass`）；规则样例用例改按四条断言（`allow×2/ask/deny`、index `[0,1,2,3]`），并把重点改成"**同形状两种效果**"（`bash(git *)` 问、`bash(ls *)` 放行 ⇒ 效果不来自形状）。`test_api_tools_e2e.py`：catalog 的负面半改用 `skill_load`（仍是不被提供的那个），`disabled_tool` 用例**自带一份 config 副本**（shipped 树里已没有"有 handler 却关掉"的工具；继续依赖它等于让分类测试取决于运维心情）。`config/README.md` 的"写类工具关闭"一行改为实际姿态。代码零改动。见 §2「947defd 收尾」。

- **2026-12-09 r3.68**：**M9 开启的文档搬家（无代码改动）**。按维护规则 3，M8 的 §1 索引行（r3.59–r3.67）与 §2 各节（T8.1–T8.6 + T8.5 两则跟进 + `947defd` 收尾）整体移入 `docs/progress-history.md`（该文件标题/§1 范围随之改到 M0–M8 / r1–r3.67）；本文件自此只装 M9。顺带把 `plan.md` §9 头部那段 M8 流水记录换成指向进度文件的指针（它一直在复制 §1 索引行，是同一份叙述的第二作者）。

- **2026-12-09 r3.69**：**T9.1 ✅**。新 `app/skills/`（`__init__.py` + `frontmatter.py`）：`SkillDoc` + `split_frontmatter` / `read_frontmatter_file` / `parse_skill_file` / `scan_skills` / `is_skill_slug` + `SKILL_FILENAME` / `MAX_RESOURCE_FILE_BYTES`(64 KiB) / `MAX_SKILL_BODY_BYTES`(16 KiB)。字段形状一字未改（仍归 T1.1 的 `SkillFrontmatter`），本片只管**文件与树**才答得出的四件事：栅栏、slug 身份、两个大小界、跨根一 slug 一文档。两处 loader 私有转正（`parse_yaml_document`、泛型化的 `validate_model`）⇒ 栅栏与"pydantic→finding"的转换自此全仓只有一个作者，frontmatter 也随之拒绝重复键。`app/config/check.py` 删掉自己的 `_frontmatter`/`_model_issues` 改调本层，`agents/*.md` 共用栅栏读取器（其身份规则保持 T1.6 原样，留给 T10.1）。见 §2 T9.1 行。

- **2026-12-09 r3.70**：**T9.2 ✅**。新 `app/skills/index.py`（`SkillEntry{doc, origin}` + `SkillIndex`（`__post_init__` 钉"按 slug 排序且唯一"）+ `scan_skill_index`：operators 树 + **仅 enabled** 插件的 `skills/`，根去重）；扫描移进 `assemble_snapshot` ⇒ `load_config` 把**整个装配**丢进 `to_thread`（"assembly is pure" 的说法随之改写）；`SkillDoc` 随片加 `content_sha256`（整文件字节）与 `root`；**坏 SKILL.md 自此拒启动 / reload 保留旧快照**；读面全改：`/capabilities`、`dump`/`report`（多 origin/sha256/body_bytes 三列）、`config-check` 的引用完整性都读 `snapshot.skills`，`check.scan_resources` 改名 `scan_agents`；守卫钉住 `app/api`/`app/agent` 不许 import `app.skills.*`。见 §2 T9.2 行。

- **2026-12-09 r3.71**：**T9.3 ✅**。新 `app/tools/builtin/skill.py`（`skill_load(slug, resource?)`）+ `app/agent/context.py` 的 `render_result` / `INSTRUCTION_RESULT_TOOLS`（正文**不套** `<untrusted>`；豁免名单住渲染层而非 spec 开关，默认仍包裹）+ `app/agent/assembly.py::skill_briefs`（`RunAssembler` 的 `skills=` 构造参数删除，改为从 `snapshot.skills` 导出）。附属边界复用 `app.workspace.paths.resolve_within`；附属界 = 正文界 = 16 KiB ⇒ 一次加载结果永不溢出成 artifact。`skill_load` 与 handler **同一改动**翻成默认 enabled：roster 13→14、默认关闭名单 3→2、e2e 的"在册无实现"样本换成 `task`、modes 矩阵 +1 形状。见 §2 T9.3 行。

- **2026-12-11 r3.72**：**T9.4 ✅**。新 `app/config/refs.py`（`check_tool_reference` + `enabled_tool_names`/`mcp_server_state` + `skill_reference_issues`），由 `ConfigSnapshot.validate()` 调用 ⇒ 技能的 `allowed_tools`/`model` 越界自 T9.2 之后**第二次**也是最后一次从"config-check 抱怨"变成"这一代不存在"（boot 拒启动、reload 保留旧快照、`config-check` 经装配拒绝报同一批 finding，措辞/`path`/`source` 与搬动前逐字相同）；`check.py` 的技能循环删除、`_check_tool_reference` 上收到 refs（agents/rules 仍是 check-time、`must_be_enabled=False`）。两处顺带的契约改动：装配把 `validate` 的 **warning 折进 `snapshot.issues`**（原来算完即丢），`dedupe` 从 `check.py` 移到 `app/config/issue.py`（`swap` 会再跑一次 `validate`）。新增 permissions 侧交叠判定：**不带 principal** 的 deny 规则整工具拦下声明 ⇒ warning（带 principal 的只拦部分调用，不算）。"运行时不授权"钉成两层：`app/permissions/**` 的 AST 守卫（无 `app.skills` import、无 `.skills` 属性读、无 `allowed_tools` 字面量）+ 真引擎的行为等值用例。见 §2 T9.4 行。

- **2026-12-11 r3.73**：**T9.5 ✅ —— M9 收官**。出厂技能 1 → 3：`code-review`（+ `references/checklist.md`、`references/finding-shape.md`，演示"主干留正文、判据按需取"与"规程撞上 ask 卡"）、`repo-map`（只声明 host 侧只读工具 ⇒ 沙箱缺席也走得完，是本片 e2e 的落点）、`summarize-file` 原样。plan 原名的 `pdf-notes` 换成 `repo-map`：抽 PDF 需要镜像里没有的 poppler，附属文件又不能在容器里执行（§8.4），三条路都兑现不了"文档步骤可复现"。新 `docs/skills.md`（作者视角九节）；`config/README.md` 的技能行与"一个新技能"行收缩成运维口径 + 指针，顺带修掉停在 T9.2/T9.3 的两处说法漂移。守卫 +1 例真 e2e（用**出厂**技能跑完一次任务）。见 §2 T9.5 行。

- **当前状态（2026-12-11，M9 收官，待开 M10）**：**60 / 82 TODO 完成**，下一项 **T10.1**（`AgentIndex` 进 snapshot）。跨里程碑欠账（开工前先读这几条）：① T10.1 把 agents 送进快照后，`check.py::_reference_issues` 剩下的 agent 循环搬进 `app/config/refs.py`（判据已在里面，别写第二份），`config_dir`/`repo_root` 参数与 `scan_agents` 一起消失；子代理的工具子集若不含 `skill_load`，索引段按既有判据被丢弃并留 note（`skills_index_dropped:*`），persona 走 `ContextBuilder(persona=…)` 注入正文。② 信任区界线：**enabled 但未 `trusted` 的插件正文同样落在指令区**（T9.3 用户选定）——要收紧就改渲染层那份名单（把 `origin` 传进去），不要给 `ToolSpec` 加可自证的开关（architecture §3 不变量 5、§6.4、§8、`docs/skills.md` 第 6 节）。③ T12.5 插件贡献工具时 `enabled_tool_names` 要扩成"内置 ∪ 插件 ∪ 已连 MCP"，`check_tool_reference` 里"plugin-contributed tools land with T12.5"的文案届时改口（今天插件工具名被判成 unknown reference）。④ T13.2（压缩）接住"技能加载次数无上限"的账；运维侧若要做"这个 run 用了哪一版技能"的视图，读 `run.params_json.config_version` + `dump` 的 `content_sha256`，不需要新列。⑤ M9 全程**无线改动**（gen-ts 无漂移），§4/§6.2 那套"WIRE + PUBLISHED + codegen 守卫"同步清单没被触发；T10.1 起会开始触发。⑥ 开 M10 时按维护规则 3 把本文件的 M9 §1 索引行与 §2 记录整体移入 `docs/progress-history.md`。

- **2026-12-11 r3.74**：**M10 开启的文档搬家（无代码改动）**。按维护规则 3，M9 的 §1 索引行（r3.68–r3.73 + "当前状态"那条跨里程碑欠账）与 §2 各节（T9.5→T9.1）整体移入 `docs/progress-history.md`（该文件标题/§1 范围随之改到 M0–M9 / r1–r3.73）；本文件自此只装 M10。欠账里 ①（agents 进快照后搬 refs、删 `scan_agents` 与两个路径参数）与 ⑥（归档）已由 r3.75 兑现，②③④⑤ 原样带进本文件 §1 末尾那条"当前状态"。

- **2026-12-11 r3.75**：**T10.1 ✅ —— M10 开工**。新 `app/subagents/`（`__init__.py` + `defs.py` + `index.py`）：`AgentDoc`/`parse_agent_file`/`scan_agents`（文件名即地址、正文非空且 ≤ **8 KiB**、跨根同名一胜者）+ `AgentEntry{doc, origin}`/`AgentIndex`（按 name 排序且唯一，`__post_init__` 钉成结构）+ `scan_agent_index`（`config/agents` + 每个 **enabled** 插件的 `agents/`，根去重）+ `resolve_agent`→`ResolvedAgent`（**"省略即继承"的唯一作者**）。扫描进 `assemble_snapshot` ⇒ 坏 agent 与坏 YAML 同一扇门（boot 拒启动、reload 保留旧快照且不消耗版本号）。引用完整性搬进 `app/config/refs.py::agent_reference_issues` 并由 `ConfigSnapshot.validate()` 调用；`check.py` 的 `scan_agents`/agent 循环/`_reference_issues` 的 `config_dir` 参数删除（顺带修掉"`permission_mode` 判定嵌在 `model` 失败分支里"的既有缺陷），`/capabilities` 的 `config_dir`/`repo_root` 参数与 `build_router` 的两个关键字一起消失。栅栏读取器 `_read_and_split` 转正为 `read_resource_file`（`read_frontmatter_file` 随最后一个调用者删除），`is_slug` 上收 `app/config/schema.py`。守卫 +2 组。见 §2 T10.1 行。

- **2026-12-11 r3.76**：**T10.2 ✅ —— `task` 工具与子 run 派生**。新 `app/agent/spawn.py`（`SubagentSpawner`：每 run 一个，实现 `app/tools/builtin/task.py` 声明的 `TaskChannel`，由 `RunAssembler.run_tools` 构造）+ 新 `app/tools/builtin/task.py`（`TaskArgs{agent, prompt≤16k}`、`TaskReport` 六态、`render_task_report`、失败码映射）。分工：**assembly 是"一条 run 如何诞生"的唯一作者，spawn 是"一次委托意味着什么"的唯一作者**——派生复用装配层新公开的四个件，不重写建 run 的顺序。子面 ⊆ 父面是结构事实（子的 registry 由父的 bindings 过滤后重建）；三个预算（depth 2 / 每父在飞 4 / `min(agent timeout_s, 父剩余墙钟)`）住代码常量；子只回答不对话（历史=那段 brief、`steers=None`、不接 HITL 通道，但读同一张 `ThreadModeStore`）。三条读面各加一个子代理分支（`active_for(root_only=)`、`list(root_runs_only=)`、`create` 带 parent 时不挪 `last_run_id`），system prompt 多一段 agents 索引（六段→七段），`ToolFailure` +1（`subagent_budget`）。守卫按包分工重画（`app/agent` 仍禁 `defs`、放开 `index`）+ 一条新专测。见 §2 T10.2 行。

- **2026-12-12 r3.77**：**T10.3 ✅ —— 子事件汇入父流、子的审批上抛、取消与重启的子树规则**。新 `app/agent/forward.py`（三条规则三个读者：`joins_stream`/`owns_stream` 给 `sse._items`，`subagent.started/finished` 两帧给父的 recorder，`human_wait_bound` 给 spawn 的等待环）。**汇入 = 读侧谓词，不复制行**（子的 recorder 出生带 `source_run_id=父`；`seq` 各归各；depth-2 孙只入子的流）——`source_run_id` 的语义因此从 §4 草图"指向子 run"改口为"指向派生它的 run＝它汇入哪条流"。**子的通道边界重划**：approvals **接回来**（`remembered_approvals=False` ⇒ prompt 行无 `grant_pattern`、只 offered `once`：session grant 的 key 含 thread，为委托点的"记住"会放宽父与之后的每个 run），`questions`/`plans` 仍不接线（子回报告给父；plans 是 `ThreadModeStore.set_mode` 的唯一写者）。**人的注意力不算预算**：bound 到期若子 park 在 pending 行上就改等那一行的 `timeout_at`，parked 段经 `TaskReport.waited_ms` → `metadata["waited_ms"]` → `ToolOutcome.waited_ms` 退款给父的墙钟（M8 的既有通道）。**取消补耐久那一半**：子的 `CancelCheck` 沿 `run.parent_run_id` 链读位。**重启定死"子树随根回收"**：`reclaim_active` 的 keep 加 `parent_run_id IS NULL`，`reclaim_dangling` 随之 `cancel_pending_for_runs`（新 `ReclaimReport.cancelled_interrupts`），`resume` 对非根行回 `reason="subagent"`。**会话 mode 选"继承"**：生效档 = 线程 live override ?? 声明值（`_birth_mode` 已是此实现），定义的 `permission_mode` 是起始姿态不是地板；子无写通道。线改动：2 个 payload model 进 `gen_typescript.WIRE`（api.ts +19 行）、`reduce.ts` 学 `source_run_id`（子进 fold 不进 `order`）+ 新 `foldedRuns` 给 `knownRunIds`、§6.2 表与 §4 清单改口（**无新 EventType 值**）。见 §2 T10.3 行。

- **2026-12-13 r3.78**：**T10.4a ✅ —— 消息流内折叠子代理（原 T10.4 改口径）**。实测 `worker` 委派暴露 T10.3 交下来的渲染半句未做：转录在 task 处断成 3 块、task 卡无收尾观感。用户定口径：**不做侧边栏 TracePanel、不做 todo_write**，只在 task 卡内再折叠一层；**lineage 一律从长期持久保存的数据构建**（event 行归 T13.5 retention，不作冷加载事实源）⇒ 折叠归属读**父 task 的 tool 行首行**（`_facts` 的 `# subagent <name> (…, run=<child>)`，生产者侧新增契约用例钉死）+ 子行 `run_id`，**后端零改动**、`gen-ts-check` 零漂移。原 T10.4 拆为 T10.4a（✅，本片）与 **T10.4b `todo_write`（⏸ 暂缓）**，计数 82→83。新增出厂示例 `config/agents/worker.md`（默认 mode、会写文件 ⇒ 兑现 T10.3"示例的局限"那笔账；`SHIPPED_AGENTS` 自此二例 = exclude 形 + inherit 形各一）。见 §2 T10.4a 行。

- **当前状态（2026-12-13，M10 进行中）**：**64 / 83 TODO 完成**，下一项 **T10.4b**（`todo_write`，用户明示暂缓 ⇒ 可直接开 M11）。M9 带过来的跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口；④ T13.2 接住"加载次数/正文每轮付费"的账，"这个 run 用了哪一版"读 `run.params_json.config_version` + `dump` 的 `content_sha256`（不需要新列）。⑤ 线改动同步清单：T10.3 **已兑现**（reducer 用例 + architecture §6.2 + plan §4 清单三处同批改；EventType 值集未变，故是"改口"而非"加行"）。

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

- **2026-12-15 r3.90**：**M11 开启（文档搬家 + T11.1 ✅）**。按维护规则 3，M14 的 §1 索引行（r3.79–r3.89 + 当时"当前状态"）与 §2 各节（T14.8 跟进 → T14.1）整体移入 `docs/progress-history.md`（该文件标题/§1 范围随之改到 M0–M10、M14 / r1–r3.89）；本文件自此只装 M11。**T11.1 落地**：新 `app/mcp/`（`config.py` 刻意不 import SDK，T11.2 才碰协议面）；路径口径住 `app/config/loader.py` stage 5 的新谓词 `declared_path_problems`（MCP stdio argv 与 plugins/hooks 同一扇门：`..` 段、`~`、声称逃出 `config/` 的相对路径拒绝；绝对值=宿主事实放行；裸相对词由 plan 携带的 `cwd=repo_root` 钉住语义）；`build_mcp_plan -> MCPPlan` 产 launch shape（超时两层解析、disabled 留册、secret 保持 `SecretStr`、非 loader 来源经 `MCPPlanError` 复读）。见 §2 T11.1 行。

- **2026-12-15 r3.91**：**T11.2 ✅ —— MCP 连接生命周期**。新 `app/mcp/clients.py`：`MCPClients`（每 connectable server 一个 owner task：connect→`tools/list`→心跳 park→失败退避重连；握手/请求超时走 SDK session 读超时 + `mode="legacy"`——从外部 cancel `Client.__aenter__` 打断 anyio 自清理并孤儿化子进程，实测坐实）；stop 为协作式事件（`__aexit__` 必须与 `__aenter__` 同任务，shield 换任务被 anyio 拒绝）；`status()` 结构上不含 argv/env/header（§7 脱敏是构造保证）、`findings()` 以 warning 级 `ConfigIssue` 报降级；reload 经 `reconcile` after-hook 按 plan 值相等 diff（未变连接的会话活着）；lifespan 接线在 `main.py`（start 于 serve 前、stop 于 reloader drain 后）。测试 fixture：`tests/fixtures/mcp/stdio_server.py`（SDK 自家 `MCPServer`，§14 既定测试面，不进产品面）。见 §2 T11.2 行。

- **2026-12-15 r3.92**：**T11.2 跟进 + T11.3 ✅ —— MCP 工具桥接**。`MCPClients` 加 `epoch`（目录变更计数，T11.2 片预留的缓存键面）；`ClientLike` 协议补 `call_tool`。新 `app/mcp/bridge.py`：`build_mcp_specs` + `McpToolBridge`（`ToolRegistries` 缓存键改 `(version, mcp-epoch)`——目录变化只影响未来 run，`app.agent` 经结构协议认识桥、不 import `app.mcp`）；名字 sanitize/collision-drop 带具名 finding；**权限矩阵** fail-closed：destructiveHint⇒write+destructive、readOnlyHint⇒read 且 `read_only=True` 仅在 `requires_approval:false` 的 server、无 hint⇒network；handler 按原始名调用、断连/异常/isError 统一落 `ok=False`→`failed/handler_error`（无新失败码）；结果归一为单条文本（image/audio/blob 具名定量占位、base64 不进 context、structuredContent 仅补空）。fixture 加 `fail` 工具（走 SDK 的 `ToolError`＝isError 通道，崩溃文本留服务器侧的语义写进注释）。SDK 2.x 属性名坑（snake_case 是 Python 属性、alias 读不得）钉进注释与用例。见 §2 T11.3 行。

- **2026-12-16 r3.93**：**T11.4 ✅ —— elicitation→interrupt，sampling 明确拒绝**。关联问题先实测定调（真 stdio 上 legacy 回调读不到调用方 contextvar；modern era 对经典 back-channel 直接拒），用户圈定 **slot+锁**：新 `app/mcp/elicitation.py`（每 server in-flight 槽 + 调用锁；回调投递、**run task** 走 `raise_interrupt`、答案经私有 future 送回）。`prompts.py` 加 `ElicitationPrompt/Field/Answer` + 有界拍平（typed-array 的 options 在 `items` 里——修过；非 http(s) url 与认不出的 shape 回 ErrorData 不出空卡）；`answers.py` 接第四类（`_UNIMPLEMENTED` 清空、带 scope 400 同 question 判）；`MCPClients.call_tool` 走 drive、注册回调即宣告 elicitation capability、sampling 留 SDK 默认拒绝；main 双端接线；前端 elicitation 卡片（form 逐型渲染 + URL 确认 + 发送前把关）。§7 resolve 行同步改口。见 §2 T11.4 行。

- **2026-12-16 r3.94**：**T11.5 ✅ —— M11 收官（status 端点 + 运维文档）**。`/mcp/status` 的 T1.8 占位字段转正：`state` 扩为 `not_connected/connecting/connected/degraded`（manager 的 disabled **折进** not_connected——`enabled` 位是唯一事实）、`tool_count`/`last_error`（净化文本）来自 `MCPClients`；view 以 roster 驱动行、manager 填活状态（幽灵 entry 造不出行）；`build_router(store, mcp=None)` 可选协作者，gen-ts 再生成（union 扩宽 1 行，**M11 全程唯一一次线改动**）。新 `docs/mcp.md`：改动清单五步、§7 脱敏字段表、权限矩阵（annotations 是证词、`requires_approval` 是钥匙）、elicitation 两条明码代价 + sampling 拒绝、信任边界、七行排障表；`config/README.md` MCP 行改写成运维口径 + 指针。见 §2 T11.5 行。

- **2026-12-17 r3.95**：**测试策略收口——配置用例盯合法性不盯具体值（plan §10 新行定案）**，并随之结清 §1 末"与代码无关的待决账"（按重钉测试方向，不改回配置）。`test_shipped_config.py` 重写：姿态/数值/roster/规则清单/示例 slug 的值钉全部撤除，保留并强化合法性面（零 findings 装配、索引↔目录镜像、grammar+provenance、明文密钥扫描、示例引用界、文档锚点），唯一 roster 钉为 `todo_write`。功能套脱钩：`http_app.DEFAULT_MODEL` 从 config 树读回（local 替换语义同步 loader）；`test_api_tools_e2e` 的 catalog 断言从快照派生 enabled 集（`todo_write` 钉保留），skill/agent 两例改按形状从快照挑示例并以快照值断言；`test_api_attachments_e2e` 的 image 门改 YAML 级自造（值 = 当时的 `model_name`）；`test_api_attachments`（切片套）新增模块级 `env` fixture 自带树（门 held 关 + 自设 1 MiB 上传界，超限例不再依赖出厂数值）。验证：全仓 hermetic `make test` 绿；另做配置漂移探针（改模型名/关门/改限额/改正文/加合法规则）复跑全绿确认脱钩成立。见 §2 维护行。

- **当前状态（2026-12-17，M11 收官 + r3.95 测试策略收口）**：**78 / 96 TODO 完成**。M11 五片全部落地（T11.1–T11.5 ✅）；**手动验收项留用户**：按 `docs/mcp.md` 接一个真实第三方 server，核对 `/mcp/status` 与 config report 一致。下一项由用户圈定：按原序 **M12 T12.1**（hooks 执行面），T10.4b（`todo_write`）仍暂缓；M11 各节已随 M15 开启（r3.97）按维护规则 3 移入本文件。跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口（M11 后语义再+1：还要并「已连 MCP 工具」，registry 的 MCP 门与桥接 findings 是现成读面）；④ T13.2 接住「加载次数/正文每轮付费」的账（读 `run.params_json.config_version` + `dump` 的 `content_sha256`，不需要新列）。~~与代码无关的待决账（89b4037 姿态改动打红的三条钉值用例）~~ **已结**：r3.95 按新策略重钉测试（撤值钉、功能套自造值），配置保持 M14 起的开放门不改回。


- **2026-12-18 r3.96**：**M15（出网策略改造）插入计划**，未开始实施。定案进 `plan.md`：§2 **ADR-017**（`http_fetch` 从"名单准入"改"默认询问 + 名单免卡"：`allowed_domains` 降为 pre-approved 免卡名单、新增 `unlisted: ask|deny`（缺省 **ask**，用户明示）与 `denied_domains` 硬拒名单；scheme/每跳地址检查/大小与超时界/untrusted 包裹原样保留）；§9 **M15 T15.1–T15.4**（实施序 T15.1 connection pinning → T15.2 门形翻转 → T15.3 配置面/config-check/README → T15.4 测试与文档收口；`unlisted: deny`+空名单逐字节复刻旧姿态）；§13.2-12 rebinding 残差改记"由 M15 回答，T15.1 先行"；§9 头部进度行 92→96。背景与"全球信任域名名单为何不存在/不顶用"的论证留在会话记录。
- **2026-12-18 r3.97**：**T15.1 connection pinning ✅**（`net.py`；对计划文字有一处成形偏离：不新增 transport 层，改为请求 URL 改写为已验证 IP + `Host` 头 + httpcore `sni_hostname` 扩展——"钉"落在 origin 选择上而非 socket 层，理由与形状选择写进 §2）。§13.2-12 rebinding 残差关闭记录回写 `plan.md`；M11 各节与 r3.90–r3.95 入档（维护规则 3），本文件自此只装 M15。见 §2 T15.1 行。
- **2026-12-18 r3.98**：**T15.2 门形翻转 ✅**（ADR-017 落地）。schema `HttpFetchToolEntry` 加 `unlisted: ask|deny`（缺省 ask）+ `denied_domains`，纯函数 `http_fetch_scope_rules` 把名单投影成规则层的 allow/deny（wildcard 展 apex+suffix 两条，与 fetchable 集精确对齐）；`PermissionEngine` 每 run 派生一次并盖 `tools.yaml` provenance，**不并入** `snapshot.permissions.rules`（发布名单不变，§13-D6）；`net._authorize` 每跳先查硬名单再查免卡名单、`unlisted: deny` 保旧拒绝文案。**已知中间态**：shipped `tools.yaml` 注释仍写 deny-all、config-check 尚无 `unlisted: ask` 告警——T15.3 收口。见 §2 T15.2 行。
- **2026-12-18 r3.99**：**T15.3 配置面/门/文档 ✅**（收掉 T15.2 的已知中间态）。`check.py` 新 `_fetch_egress_issues`（§8.11 listen gate 姊妹门，warning：`unlisted: ask`×非 loopback；deny 档/工具关/loopback/未声明四态各自消音，不猜、不为同一缺失重复报）；`config/tools.yaml` http_fetch 注释重写为免卡/unlisted/denied/钉连四段；`config/README.md` 两条 posture 行 + 规则语法注改口；`docs/sandbox.md` **第 6 节**（计划原写 §7，实际不对称节是 §6）整段重写为 ADR-017 门形：控制点 6→8 条、rebinding 残差段改记"已关闭（T15.1）"、加"可见性闸"条。§8.5 不变量行与 §12 风险表的同步按计划留 T15.4。见 §2 T15.3 行。
- **2026-12-18 r3.100**：**T15.4 收口 ✅ —— M15 收官**。文档同步九处：plan §8.4③/§8.5⑤/§5 tools 注/§12 两行，architecture 配置表/威胁模型/injection 条，skills.md 评审清单第 6 条，`net.py` 头部段与 `builtin/__init__.py` 注释（顺带修掉两处把不对称节写成 §7 的误指，实为 §6）。两态漂移探针通过（deny 档全仓绿+公网告警消音；ask+名单四套绿；装载器对 YAML alias 笔误的报错路径同时被实证）。**手动验收项留用户**（真 provider 环境走 fetch 全链：免卡/弹卡+session/denied 批不动）。见 §2 T15.4 行。
- **当前状态（2026-12-18，M15 收官）**：**82 / 96 TODO 完成**。M15 四片全部落地（T15.1 pinning、T15.2 门形翻转、T15.3 配置面/告警/文档、T15.4 收口同步 ✅）。**手动验收项留用户**：真实环境跑 fetch 全链（在册免卡 / 未列弹卡+session 记住 / denied 批不动）。下一项原由用户圈定（按原序 M12 T12.1，hooks 执行面）；实际先开了 **M16 沙箱镜像工具链扩容**（r3.101），M15 各节随该次开启按维护规则 3 移入本文件；T10.4b（`todo_write`）仍暂缓。跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口（还要并「已连 MCP 工具」）；④ T13.2 接住「加载次数/正文每轮付费」的账（读 `run.params_json.config_version` + `dump` 的 `content_sha256`，不需要新列）。M11 的手动验收项（接真实 MCP server 核对 `/mcp/status`）随其各节入档，仍留用户。

- **2026-12-18 r3.101**：**M16（沙箱镜像工具链扩容）插入计划**并即刻实施 T16.1。定案进 `plan.md` §9 M16 节：对 T6.3 "宁缺勿滥"基线的显式决策翻转（数据/文档/图片处理是主工作量），范围=审过的清单：apt 扩容（HTTP 客户端、归档补全、文档/媒体转换、CJK 字体、opencv 运行库）+ `yq` 用 mikefarah Go 版 + Python 30+ 包钉版；**刻意继续不装**（nc/dnsutils/iproute2 与 ADR-017 门形冲突、编译工具链、功能重叠项）连同逐条理由写进 `docs/sandbox.md` §2 的"刻意不装"表；mirror ARG 默认值烘焙进 Dockerfile（裸 `docker build` 即完整），`build.py` 注入语义随之改口（未传=Dockerfile 默认，显式空串=强制上游）。
- **2026-12-18 r3.102**：**T16.1 ✅**。落点：`sandbox/image/Dockerfile`（apt 段重写、yq 钉版层、pip 改 `-r`）、新 `sandbox/image/requirements.txt`、`app/sandbox/build.py`（语义+诊断文案）、`scripts/sandbox_build.py`（帮助文本）、`config/settings.yaml`（注释）、`docs/sandbox.md`（§2 重写三张表、§3/§4 口径）、新 `tests/unit/test_sandbox_image_contract.py`（漂移守卫）、`tests/docker/test_sandbox_image.py`（探针矩阵扩容）。hermetic 门全绿；T16.2（真机构建+docker 套件）进行中。见 §2 T16.1 行。
- **2026-12-18 r3.103**：**T16.2 验证中的机制增补：`BUILD_PROXY`**（用户定案）。构建验证确立一条 §12 同族事实：**部署到 GitHub release CDN 的可达性不可假设**，而 yq 下载层此前没有代理通道。加**仅构建期 curl** 的代理 ARG（缺省空=直连）：值走 CLI/`settings.local.yaml`（部署事实+可能含凭据，**不进跟踪文件**，note 打印时抹凭据段）；传了代理则构建命令自动带 `--network host`——默认 bridge 构建网络里 `127.0.0.1` 是构建容器自己，宿主回环代理够不着（运行期隔离不受影响，仍 `network_mode` 定死）。yq 层 curl 同时加 `--retry/--speed-limit/-C -`（公共 CDN 间歇 stall/reset 是通用形态，非某网络特有）。失败翻译表补 yq/sha256 指纹——首轮失败输出即被新指纹正确指名。落点：Dockerfile、build.py（+6 单测）、schema 字段、sandbox_build.py/Makefile、sandbox.md §3、settings 注释。
- **2026-12-18 r3.104**：**T16.2 ✅ —— M16 收官**。真机构建成功（3.13GB 镜像，apt/yq/pip 三层全过，代理路径端到端验证）；`make test-docker` 全绿。见 §2 T16.2 行。
- **2026-12-20 r3.105**：**计划外条目 —— 时间形态改址**（用户直接指令）。定案进 `plan.md` §6/§7：系统提示词彻底不读时钟（`_environment_text` 删 "Today is…" 行，`ContextBuilder` 的 `clock` 构造参数随之取消）；当前时间改由服务端在**每条持久化 user 行**（`submit` 正文与 `/steer` 便签）的 text 尾部附一行 `[Current time: YYYY-MM-DD HH:MM (UTC±HH:MM) Weekday]`（新导出 `app/agent/context.py::format_time_suffix`：服务器本地墙钟、分钟精度、固定英文星期名、零偏移写 `(UTC)`），写入即在行里 ⇒ 首次发送与所有重放逐字节相同，live==replay 守卫天然覆盖；长度校验仍针对用户原文。前端（`web/src/lib/time.ts` 镜像正则）把它从气泡文本剥掉、改为**气泡上方整栏居中**的时间戳：≤分钟精度、无星期、当天 `today HH:MM`、本年省年（月不省，`MM-DD HH:MM`），与上一条 user 行间隔 ≤5 分钟则不显示；无后缀的旧行回退 `created_at`（浏览器时钟）。侧栏标题派生同步剥离。落点见 §2 同名记录。
- **2026-12-20 r3.106**：**计划外条目 —— MCP 连接空闲零流量（T11.2 契约改判）**（用户直接指令）。定案进 `plan.md` §9 T11.2 行与 `docs/mcp.md` 生命周期段：park 期间的**周期 ping 删除**（`MCPClients` 不再有 `heartbeat_s`，`ClientLike` 不再有 `send_ping`，SDK 的 `ping` 静默 filter 随之删）。理由两条都可移植：`ping` verb 在 2026-07-28 修订里已移除（只在 `mode="legacy"` 下发得出），而固定间隔探测对计费远端 MCP server 就是与需求无关的出站请求（旧缺省 15s ⇒ 空闲一台 ~5.8k 请求/天）。存活改为**按需发现**：新 `MCPClients._drop_session`（call 抛异常 ⇒ 撤 `entry.client`、撤 `entry.tools`、标 `degraded`、写 `last_error`、bump epoch、set `entry.fault` 唤醒 owner task；身份守卫=只故障于当前 `entry.client`）+ `_own` 的 park 改为等 `stop|fault` 两个事件、故障后走 base 退避。**不重放**那次调用（`tools/call` 不幂等）。代价写进合同：空闲期死掉的会话第一次调用失败、半开传输最长挂到 `connect_timeout_s`。**`mode="legacy"` 与 ADR-007 生命周期不动**（迁 auto/discover 是另一片，见 §2 记录的"不做"栏）。落点见 §2 同名记录。
- **2026-12-20 r3.107**：**计划外条目 —— `${env:}` 名单改由 `.env.example` 派生（测试门转绿）**（用户定案：名单同源、值按规则替换）。病因：`fb845e9` 给 `config/mcp.yaml` 加了一台启用的 streamable_http server 并引用 `${env:ALI_KEY}`，而 hermetic 测试门刻意不读 `.env`、改在 4 处硬写 environ 映射 ⇒ 全量 `make test` 红 113 ERROR + 25 FAILED（逐条核对：失败原因只有那一条 `ALI_KEY is not set`；HEAD worktree 基线同样红，与 r3.106 无关）。定案进 `docs/plan.md` §11：新 `service/tests/unit/hermetic_env.py` 用生产解析器 `app.core.env.read_dotenv` 取 `.env.example` 的未注释键集，值按三条规则给（凭据形状名→固定 fake；空值→非空占位，因空 `${env:}` 是 loader 拒绝；其余保留原值）；改接 `http_app.py`、`test_main_app.py`×5、`test_shipped_config.py`、`test_config_check.py`。两条守卫：`test_shipped_config.test_every_shipped_env_reference_has_a_hermetic_value`（生产函数 `loader.env_references_in` 扫 `config/*.yaml`，引用集 ⊆ 派生集）、`test_repo_hygiene.test_env_template_values_are_placeholders`（模板值必须 `<占位符>`/空——"保留原值"的安全前提）。`.env.example` 头部改写为两类 env（`env.py` 白名单 vs config 引用名）并把"others"节名改成凭据节。见 §2 同名记录。
- **当前状态（2026-12-18，M16 收官）**：**84 / 98 TODO 完成**。M16 两片全部落地（T16.1 扩容+合同、T16.2 真机验证 ✅），另有 r3.105–r3.107 三条计划外条目（时间形态改址、MCP 空闲零流量、hermetic env 名单派生）随后落地。**下一项原由用户圈定（按原序 M12 T12.1，hooks 执行面）；实际先开了 M17 工作区浏览页（r3.108）**，M16 各节与 r3.105–r3.107 计划外记录随该次开启按维护规则 3 移入本文件；T10.4b（`todo_write`）仍暂缓。跨里程碑欠账仍在册（自 M15 沿袭）：② 信任区界线；③ T12.5 的 `enabled_tool_names` 扩展与文案改口（还要并「已连 MCP 工具」）；④ T13.2 接住「加载次数/正文每轮付费」的账。手动验收项留用户：M15 的 fetch 全链（在册免卡 / 未列弹卡+session 记住 / denied 批不动）、M11 的真实 MCP server 核对。
## 2. 已完成 TODO 的实现与验证记录

### M0 项目地基

#### T0.1a — 仓库卫生 + 版本下限（✅ 2026-11-20）

- **任务要求**：**仓库卫生 + 版本下限**（原 T0.1 的前半，已单独批准并完成）：(a) `.gitignore` 补 `config/*.local.yaml`、`/data/`、`*.db`/`*.db-shm`/`*.db-wal`、`web/node_modules/`、`web/.next/`、`web/out/`、`web/next-env.d.ts`、`*.tsbuildinfo`、`.mypy_cache/`、`.ruff_cache/`、`.env.*`。(b) 下限收紧到实际解析版本：`openai>=3.51`（原 `>=1.55`，而 ADR-001/T4.2 的 chunk/usage 归一化按 3.51 语义验证，旧版会静默产出错误 ModelEvent）、`fastapi>=0.163`、`uvicorn[standard]>=0.54` + 注释说明"下限=实际解析版本"的约定。(c) `uv lock`

- **验证记录**：`git check-ignore -v` 对 `data/vanilla.db`、`data/artifacts/…`、`config/settings.local.yaml`、`web/node_modules/…`、`web/.next/…`、`*.db`、`.venv`、`__pycache__` 共 8 条全部命中；`git add -A --dry-run` 首次提交仅 6 文件（无 .venv/data/db）；`uv lock` 解析不变（37 包，openai 仍 3.51.0）；`uv sync` clean

#### T0.1b — 依赖新增（✅ 2026-11-20）

- **任务要求**：**依赖新增**：`pydantic-settings>=2.16.3`、`pyyaml>=6.0.3`、`mcp>=2.3.0`；dev 组 `ruff>=0.17.6`/`mypy>=2.4.1`/`pytest-asyncio>=1.5.0`/`pytest-cov>=7.1.0`/`jsonschema>=4.26.0`；`uv lock && uv sync`；顺带补 `pytest-asyncio` 缺失的 `asyncio_mode`/`asyncio_default_fixture_loop_scope`（不配则每次跑测试都脏一条 deprecation warning）。**原计划"不引入 cryptography"这条验证式写错了，已按实情更正**（见 ADR-007 注）

- **验证记录**：`uv run python -c "import mcp, yaml, pydantic_settings, jsonschema"` 通过（mcp 2.3.0）；`uv run pytest -q` 退出码 **5**（tests/ 仍空，符合预期）且**输出零 warning**；`uv lock --check` 干净；包数 37→61，`fastapi 0.163.1 / starlette 1.10.0 / pydantic 2.14.3 / openai 3.51.0 / uvicorn 0.54.0 / httpx 0.28.1 / anyio 4.16.0` 全部**未被降级**（与 T0.1a 逐一比对）。**T0.1c 已撤销**：import 级守卫在 mcp 上不可执行（见 ADR-007），该传递依赖的影响可接受，不值得单列 TODO

#### T0.2 — app/core/env.py（✅ 2026-11-20）

- **任务要求**：`app/core/env.py`：**只放部署相关** env（`DATABASE_PATH, DATA_DIR, CONFIG_DIR, REPO_ROOT, OPENAI_API_KEY, SESSION_*, ALLOW_LOCAL_SANDBOX, CONFIG_ALLOW_LOCAL, SANDBOX_IMAGE`）+ fail-fast 校验；能力参数一律走 `config/*.yaml`

- **验证记录**：`app/core/env.py`（pydantic-settings，10 个 env 白名单 `DEPLOY_ENV_VARS`，`load_env()` 一次性收集全部错误且不回显变量值；`@lru_cache` 单例 —— env 每进程只读一次，SIGHUP reload 只换 ConfigSnapshot 不换 EnvSettings；模型 `frozen=True`，共享实例不可被消费方改写）。`pytest tests/unit/test_env.py` **37 passed**：缺 key / 空 key 报错、缓存单例与不可变性语义（成功被 memoize、失败不入缓存、显式 clear 才重读、赋值即 ValidationError）、仅给 key 时的全套默认值、`~` 展开 + 相对路径锚定 `REPO_ROOT` + `DATABASE_PATH` 跟随 `DATA_DIR`、dev-only 开关（`1/true/yes/on` 与 `0/false/no/off` 识别、垃圾值拒绝）、`SESSION_TTL_DAYS` 边界；护栏用例钉死字段白名单 = 部署面（含"无 `SESSION_SECRET`"与"能力参数不在 env"两条否定断言）。`ruff check` / `ruff format --check` / `mypy app` 全绿。**提交后评审跟进（1–4 已修，各有用例）**：① `.env` 位置改为**调用期**按运行时 `REPO_ROOT` 解析（原 import 期绑死，覆写 REPO_ROOT 会读错 dotenv）；② `REPO_ROOT` 必须绝对路径；四个路径变量拒绝"显式空值"（`VAR=` 视为笔误，走默认请 unset）；③ HOME 不可解析时 `expanduser` 的 `RuntimeError` 收进 `EnvError` 契约（systemd 无 `User=` 场景）；④ 字段默认值与 validator 的字面量收敛为共享 `DEFAULT_*` 常量。**遗留项 5**（`.env` 内未知/拼错变量静默忽略，如 `SESSION_TTL_DAY=7`）：与 `SECRET_*` 合法驻留 `.env` 的用途冲突，方向定为"不 ban 额外键、只报近似命中"，移交 T1.6。**注**：`PUBLIC_BASE_URL` 在 §11 属部署面但不在 T0.2 列表，随其消费者（M3/M5）落地时再加

#### T0.3 — 基础设施（✅ 2026-11-22）

- **任务要求**：基础设施：`core/ids.py`(单调 UUID)、`core/clock.py`(可注入时钟)、`core/errors.py`(AppError 层级 + handler)、`core/logging.py`(结构化 JSON + request id)

- **验证记录**：四模块落地 —— `ids.py`（**UUIDv7**/RFC 9562：48-bit ms + 同毫秒内自增 12-bit seq + 62-bit OS 随机尾；进程内单调（时钟回拨由 high-water mark 吸收、seq 溢出强制 +1ms），跨进程按时间排序，seq 起点随机化避免不同进程 id 流相邻；时间戳取自 `clock` 模块 ⇒ 测试用 `FakeClock` 精确驱动）；`clock.py`（`Clock` protocol + `SystemClock`/`FakeClock`（虚拟时间，`advance`/`sleep` 只前进不回退）+ 进程级当前钟与 `use_clock` 作用域换装；**已写明边界**：asyncio 原生定时器（`wait_for` 等）不受虚拟钟控制）；`errors.py`（`AppError` 层级，`__init_subclass__` 强制每个子类自带 `code`+`http_status`；10 类注册表被用例双向钉死；**不变量：一个 code 只映射一个 status** —— 框架校验失败因此用独立码 `validation_failed`(422)，与端点抛出的 `invalid_request`(400) 分离；`install_error_handlers` 统一 `{error:{code,message,request_id,details?}}` 信封；`RequestValidationError` 丢弃 starlette 默认体的 `input`/`ctx`（其中连**通过校验的字段值**都会回显），`msg` 过 `redact_secrets`；自定义 validator 的 msg 允许携带调用方自己提交的值 —— 约定见模块注释，validator 不得内插 secret；`RateLimitedError.retry_after_s` 非有限值（inf/NaN）归一为"无提示"（否则 `math.ceil` 在 handler 内抛 OverflowError，429 变 500），有限值同时进 `Retry-After` 头与 `details.retry_after_s`（供非 HTTP 消费方）；未知异常对外泛化 500、traceback 只进日志）；`logging.py`（单行 JSON；稳定键 ts/level/logger/msg/request_id/exception/stack；`extra` 与稳定键冲突改 `x_` 前缀 ⇒ request_id 不可被伪造；contextvar 请求关联 + **纯 ASGI** `RequestContextMiddleware`（不选 BaseHTTPMiddleware：SSE 长连接），入站 `X-Request-ID` 仅形状干净才沿用否则重铸，出站头**替换而非追加**（inner 与 handler 都可能已盖章，双值即分裂）；`configure_logging` 摘除 uvicorn 自带的 plaintext handler 并强制 propagate 进 root、仅静音 `uvicorn.access` —— 否则启动行与 traceback 会以非 JSON 行混进同一 stdout）；`redact_secrets` 覆盖 sk-/Bearer/JWT/PEM，作用于序列化后整行，公开给 T2.3 事件面复用）。`uv run pytest` **125 passed**；四个新模块 **100% statement 覆盖**；id 单调性用例含同毫秒 5000 连发（越过 seq 溢出）与回拨场景；`ruff check` / `ruff format --check` / `mypy app` 全绿。**设计要点**：Starlette 的 ServerErrorMiddleware 在请求中间件**外层** —— 500 处理器从 scope 镜像找回 request id 重新绑定（否则错误体与日志双双失去关联），并由处理器自盖 `X-Request-ID` 头（该响应不经过中间件的盖章路径），头/体在所有错误路径一致有用例钉死

#### T0.4 — Makefile（✅ 2026-11-22）

- **任务要求**：`Makefile`：`lint`(ruff check+format --check, mypy app, config-check)、`test`、`dev`、`config-check`、`sandbox-build`、`gen-ts`。`test` 目标要能容忍"暂无测试"阶段（`pytest -q || [ $$? -eq 5 ]`），但一旦 `tests/` 非空就必须以真实结果判定。**另加 `tests/unit/test_repo_hygiene.py`**：把 T0.1a 的 `.gitignore` 断言固化成用例（逐路径 `git check-ignore`，并断言 `/data`、`*.db`、`config/*.local.yaml`、`web/node_modules` 不可能被跟踪；**同时钉死 `.env.example` 可跟踪而 `.env`/`.env.local` 被忽略**——`.gitignore` 里的 `!.env.example` 反选防止将来"顺手放宽"被反向误删），防止将来有人"顺手"放宽。**T0.3 验证新增补漏**：`.gitignore` 尚不覆盖 coverage 产物（`.coverage`、`htmlcov/`、`cov.json`），跑过 `--cov` 后即成为未跟踪垃圾 —— 一并纳入 hygiene 断言

- **验证记录**：`Makefile` 落在**仓库根**，全部 uv 命令 `cd service` 后执行（实测在 service 外跑 pytest 会静默 rc=5"no tests collected"，这类事故只能靠入口收口防住）。后续里程碑目标带守卫而非假成功：`config-check` 在 `service/app/__main__.py` 出现前打印 SKIP 并退出 0（lint 串它 ⇒ 现在全绿、T1.6 落地当天自动成为硬门槛，无需再改 Makefile）；`gen-ts`/`sandbox-build` 在 T5.3/T6.3 落地前**如实报错退出**；`dev` 对已存在的部分自动启用（API 进程随 T5.2、前端随 T5.4 出现即纳入）。`test` 按门槛保留 rc5 容忍并已实证双向：空目录 raw rc=5 → 包装后 0；放置失败用例 → make 报 `Error 1`、退出非 0。hygiene 用例**三层**设计（单改一层骗不过另两层）：规则层 `git check-ignore --no-index`（37 个代表路径，纯规则判定、不受跟踪状态漂移影响）、状态层 `git ls-files` + `:(exclude).env.example` 反选 magic（防 `add -f` 与将来误删模板）、源码层钉 `.gitignore` 文本关键行（含 `!.env.example` 反选与 coverage 产物四条）。`.gitignore` 补 coverage 产物：`.coverage`、`.coverage.*`、`htmlcov/`、`cov.json`。门槛复跑：`make lint` 全绿（SKIP 提示可见）；故意注释 `/data/` 行 → hygiene 立即转红，还原 → 43 passed；全套 **168 passed**、ruff/format/mypy 全绿

#### T0.5 — docs/architecture.md（✅ 2026-11-23）

- **任务要求**：`docs/architecture.md`：抽取 §3/§4/§7/§8 的稳定描述（契约、协议、不变量、配置面）

- **验证记录**：（人工评审通过 2026-11-23）：`docs/architecture.md` 九节 —— 定位形态/总览图/七不变量/配置面与 SIGHUP reload/数据边界/事件+SSE+模块边界契约/API+错误信封（按 T0.3 落地事实写）/安全摘要/HITL 语义；头部写明 drift 规则（决策以 plan 为准、字段细节以代码与生成 schema 为准、本文不引入新决策）。程序化保真自检：总览图与 §3 **逐字节一致**、EventType **26 值全等**、隐私 grep 干净。README 索引经用户确认不加

### M1 配置层（config-as-code，ADR-015 落地）

#### T1.1 — app/config/schema.py（✅ 2026-11-23）

- **任务要求**：`app/config/schema.py`：`Settings/ToolConfig/PermissionsConfig/HookConfig/MCPConfig/PluginsConfig` 的 pydantic 模型（strict、`extra="forbid"`），以及共享的 skill/agent frontmatter 模型

- **验证记录**：`app/config/schema.py`（六文件根模型 + `SkillFrontmatter`/`AgentFrontmatter`；统一 `MODEL_CONFIG = strict + extra=forbid + frozen`——frozen 从叶子起落实不变量 6）。**实现要点**：① pydantic 2.14 实测 strict 模式拒绝 `str→StrEnum`（按身份判），YAML 来源必然给 str，故每个枚举带 `*Input` 别名（`Field(strict=False)` 注在**最内层**：字段/列表元素/dict key 三处深度各有用例钉死），错误文案保持 `Input should be 'a' or 'b'`；int→float 加宽保留（YAML `cpus: 1`），数字字符串一律拒绝。② secret 面：`provider.api_key` 与 MCP server 的 `env`/`headers` 值为 `SecretStr`（repr/`model_dump(json)` 均 `**********`，用例断言密文不出现在 repr）；`${env:}` 由 T1.2 在**校验前**展开，模型只见实值。③ 枚举即词汇表：`PermissionMode`（含 camelCase `acceptEdits`）、`PermissionEffect`（**无 `always`**，ADR-009）、`NetworkMode`（**三档可表达、默认 `bridge` 不可表达**——用例专门断言 `"bridge"` 被拒，§8.4）、`HookEvent` 12 值按 T12.1 wire 名逐个钉死、`MCPTransport{stdio,streamable_http}`（transport 字段互斥：stdio 必填 command 且禁 url/headers，http 反之）。④ **内置工具目录是闭集**：`ToolCatalog` 一工具一字段（16 名，`BUILTIN_TOOL_NAMES` 由字段表派生并被用例钉死），tools.yaml 的键拼错=extra_forbidden 而非静默忽略；`TOOL_TIMEOUT_S_HARD_MAX`/`TOOL_RESULT_BYTES_HARD_MAX` 只声明不拒绝——**超限值必须能通过校验**，T6.1 的契约是"钳制+warning"，schema 先拒绝会让那条用例无从执行。⑤ 默认值=决策的落点：`network_mode=none`（D8）、`registration.open=true`+per-IP 5/h、10/日（§8.11）、`max_concurrent_runs=1`、`max_live_containers=8`（注释写明 §8.10b 重算原则，T1.5 复核）、hook `on_timeout=block`+`timeout_ms=10_000`、MCP `requires_approval=true`（新 server 先问后动）、`permissions.allowed_modes` 缺省**不含 bypass**（T1.1 自订：与 D8"最严即默认、放宽须显式"同姿态，已在此记录供评审）。provider 三必填字段（D1）+ `allowed_models` 缺省=None→`effective_allowed_models` 解析为 `(model_name,)`、显式给出必须包含 default（单文件内交叉校验）。⑥ 边界写明不越权：路径只查形状（绝对/`..`/反斜杠拒绝，存在性与越 config/ 归 T1.2/T1.7）；pattern 语法、引用完整性（skill→tools 等）、跨文件合并全部让位 T1.4/T1.6。`tests/unit/test_config_schema.py` **128 passed**：全模型未知字段扫掠、§5 字段名白名单逐模型钉死（防无声改名漂移，手法同 test_env 的 DEPLOY_ENV_VARS）、必填 loc+"Field required" 逐字段、范围/形状表驱动（temperature/top_p/retries/timeout_ms/domain/slug/memory spec…）、决策性默认值逐条、SecretStr 不回显、frozen 端到端、两份"真实文件"整档冒烟。门槛：`app/config` **statement 覆盖 100%**；全套 **296 passed**；`ruff check`/`format --check`/`pyright` 全绿；`make lint`/`make test` 从仓库根通过；隐私 grep 干净。`app/config/__init__.py` 就位（M1 各件落点索引）

#### T1.2 — app/config/loader.py（✅ 2026-11-23）

- **任务要求**：`app/config/loader.py`：读 `config/*.yaml`、`${env:VAR}` 展开（禁止 `${file:}`）、路径相对 `REPO_ROOT` 解析 + 禁止越出 `config/`、**收集式校验**（`ConfigIssue` 一次报全，不 fail-fast 于第一条）

- **验证记录**：`app/config/loader.py`（`load_config_files(repo_root, config_dir, environ)` → `LoadedConfig{六模型

#### T1.3 — app/config/snapshot.py（✅ 2026-11-23）

- **任务要求**：`app/config/snapshot.py`：`ConfigSnapshot`（version/sources sha256/合并后视图）+ `ConfigStore.swap()` 原子替换 + `RunContext.config` 引用旧快照语义

- **验证记录**：`ConfigSnapshot` 为 frozen dataclass（version / loaded_at（取自 `core/clock`，FakeClock 精确断言）/ sources sha256 透传 / 六模型 / 存活 warnings），深不可变有端到端用例（frozen dataclass + 冻结 pydantic 模型 + tuple，三层赋值全拒）——不变量 6 的"run 持旧快照不撕裂"由**指针替换 + 对象不可变**两件事共同买到。**`ConfigStore`**：`current` 无锁读（单属性读 + 不可变对象，读到的必是完整一代）；所有写路径过 `asyncio.Lock`（`reload()` 的 I/O 也在锁内 ⇒ 两次 SIGHUP 不可能乱序发布；`swap()` 是循环线程同步方法，天然不与任何东西交错）。`swap(candidate)` = §4 语义"先构建+校验新快照，全绿才原子替换，失败保留旧的"，并强制 **version 恰好 +1**（无空洞单调序列；被拒候选不烧号，用例断言失败序列后首个成功仍是 2）。`reload()` 永不抛配置性异常（连 load 拒绝都收进 `ReloadReport{ok, previous_version, version, issues}`）；`bootstrap()` 才是 fail-fast 启动面（抛 `ConfigLoadError`，异常携带**完整诊断**=load 期 issues+validate 错——评审自纠一处：初版把 cross-file 拒绝的异常体写成了只含 warnings）。`validate()` 现在收掉两条只有装配完整视图才能回答的冲突（permissions.yaml `default_mode` ∉ settings.yaml `allowed_modes`；`disallow_bypass=true` 却仍把 bypass 留在 `allowed_modes`——policy 是硬约束、二者矛盾拒启动，错误面按 source 指回真正写错的文件）；T1.4 同名冲突、T1.6 引用完整性沿用自己的钩子长在同一方法。§4 名义归属处理：`ConfigIssue` 类对象仍住 `issue.py`，snapshot 模块 re-export（同一 class object，有 is 断言用例）。`CONFIG_PERMISSIVE=1`（§4 注）**不在本层消费**——拒启动是调用方策略，落点在 T1.8 启动接线（届时随白名单进 `core/env.py`）。`RunContext` 本体随 T4.4/T4.5 出现，届时按"构造时抓 `store.current` 引用、全程不再读 store"实现——本项已把该语义依赖的不可变性与代际隔离全部钉死。测试 18 用例（tmp 树编辑驱动真 reload）；全套 **344 passed**；`app/config` 覆盖 99%→**snapshot 100%**；ruff/format/pyright、`make lint`/`test` 全绿

#### T1.4 — 合并规则（✅ 2026-11-23）

- **任务要求**：合并规则：`plugins/<name>` 资源贡献、`*.local.yaml` 覆盖门控、permission 并集 + deny 优先 + 插件禁声明 bypass、**同名冲突报 error**（skill slug / tool name / mcp server / hook matcher）

- **验证记录**：新增 `app/config/merge.py`（`PluginContribution`/`Origin`/`MergeOutcome`/`merge_contributions`），loader 抽出单文件摄取 `_ingest_document`（roster 与 local 共用同一条 parse→expand→validate 管线）并新增 `load_local_overlays`/`OverlayBundle`。**语义落点**：① **"插件禁声明 bypass、不得覆写 policy 段"由类型执行**——`PluginContribution` 根本没有 policy/default_mode/整文件覆写字段（字段集被用例钉死），运行时审查无从谈起；permission rules 为**并集**（operator 在前、插件按 roster 序），每条规则携 `Origin{source,index}`（§4 rule_source=文件+序号、§6 `tool_call.rule_source` 的数据源）。② **四类冲突跨源报 error 且一次报全**：skill slug、tool name（builtin 名永久保留）、MCP server name、hook matcher（`(event,matcher)` 对）+ agent name 第五族；**同源内重复合法**（同文件两个 `PreToolUse/bash` 守卫是 T12.1 的正常形态）；冲突条目不并入（保持 union 可构造）但其余照常合并，全部冲突一轮报完。③ roster 门控：未注册插件的贡献 = error（"no unlisted capability"），disabled = warning + 跳过；插件 command hook target 复用 §5 词法收束（config 目录外即 error）。④ **local 覆盖 = 整文档替换、绝不做字段级深合并**（深 YAML merge 正是 ADR-015 要消灭的静默覆写面）；gate 关（缺省）时文件**被忽略但发 warning**（"ignored" 不等于 silent）、不进 sources；gate 开时 base+local 双双入 sources（审计能看到谁赢）；未知 stem（如 `setting.local.yaml` 笔误）= error；扫描序 = roster 序（sources/issues 与 base 同构、确定性有用例）。⑤ `ConfigSnapshot` 增 `rule/hook/mcp_origins` 三元组，`__post_init__` **结构性强制 1:1 对齐**（含 `dataclasses.replace` 路径，错位=构造期 ValueError）；`source_for` 改为"实际生效文档"归属（local 胜出时跨文件错误指回 local 文件而非被替换的 base）。⑥ `load_config`/`bootstrap`/`reload` 贯通 `allow_local` + `contributions` 参数（缺省保持 T1.3 行为，旧用例零改动）；接线点：`CONFIG_ALLOW_LOCAL` 已在 T0.2 白名单，T1.8 启动接线；contributions 的生产者 = T12.5 registrar。**遗留两条（写入后续 TODO）**：operator 侧 skills/agents 目录扫描并入同一冲突空间 → T9.2/T10.1（owner map 已就位）；`*.local.yml` 拼写变体不被 glob 扫描 → T1.6 config-check 报"config 目录内未知文件"。单测 **18 用例**（gate 双向、整替换、未知 stem、坏 local、未注册/disabled、4+1 类冲突各恰好一条、同源重复、containment、origins 标签、三层端到端、跨代 provenance）；全套 **363 passed**；覆盖：merge/snapshot/schema/issue **100%**、loader 98%、config 层 **99%**；ruff/format/pyright、根 `make lint`/`make test` 全绿；隐私 grep 干净

#### T1.5 — config/ 初版（✅ 2026-11-24）

- **任务要求**：`config/` 初版：最小可用一套（`settings.yaml`：默认 model/provider 三字段 + sandbox 限额与 **`network_mode: none` 缺省** + `registration.open: true` + 预算默认值；`tools.yaml` 关 bash 之外的写类工具；`permissions.yaml` 3 条示例规则；`hooks.yaml`/`mcp.yaml`/`plugins.yaml` 空清单）+ 1 个示例 skill + 1 个示例 agent + `config/README.md`

- **验证记录**：`config/` 九个新文件 —— 六份根 YAML（`settings`：provider 三字段 `${env:OPENAI_API_KEY}` + 通用参数 + `allowed_models`；`limits` 五项预算（§8.10 三档全写显式）；`sandbox`：`network_mode: none`（D8）+ `max_live_containers: 8` 注释写明 §8.10b 定值原则与部署复核 TODO；`registration.open: true` + per-IP 5/h、10/d；`permissions`：`allowed_modes` 不含 bypass。`tools`：写类四件套（write/edit/delete/move_file）**关**、其余 12 个开、`http_fetch.allowed_domains: []` fail-closed（注释指明 host 侧不受沙箱网络档约束）、`bash.hard_timeout_s: 300`。`permissions`：`policy.disallow_bypass: true` + 3 条示例规则覆盖 deny/ask/allow 三效果与 pattern 语法。`hooks`/`mcp`/`plugins` 空清单带注释示例）+ 示例 skill `skills/summarize-file/SKILL.md`（`allowed_tools` 只给只读四件套，演示"收窄不越权"）+ 示例 agent `agents/reader.md`（`exclude_tools` + `permission_mode: plan`）+ `config/README.md`（§5 交付物：每文件职责表 → 校验真源模块、三条书写规则（secret 只走 `${env:}`/路径不出 config/、local 整替换）、**"新增一个能力"九行改动清单**（工具/规则/skill/agent/MCP/hook/插件/网络放宽/镜像依赖各自改哪里+关联校验）、自检与"改了没生效"排查顺序、当前缺省姿态清单）。**验证列适配**（T1.6 CLI 未落地，`make config-check` 现按 T0.4 设计 SKIP 退出 0，落地当天自动转硬门槛）：`tests/unit/test_shipped_config.py` 8 用例直接对**真实 `config/` 目录**跑完整 load→merge→snapshot 管线——零 findings 装配成功；六文件全在 sources；姿态钉死（`network_mode NONE`/`open True`/`disallow_bypass`/allowed 无 bypass/容器 8/并发 1）；工具面 12 开 4 关 + http_fetch 空 allowlist；3 规则三效果且 origins 全指 `config/permissions.yaml`；**`${env:}` 引用全集 == {OPENAI_API_KEY}**（单 key 架构 D2 的反漂移断言，走 YAML 解析不吃注释）；明文 secret 迷你扫描（sk-/PEM/JWT 正则扫 config/ 全部文件含注释）零命中；skill slug==目录名、`allowed_tools ⊆ 启用工具集`（T9.4 原则提前成立）、agent name==文件名、`exclude_tools ⊆ builtin`、`permission_mode ∈ allowed_modes`；README 含六文件名与 `${env:`/`kill -HUP`/`*.local.yaml`/`network_mode` 锚点（防文档漂移）。测试容忍开发者本机 stray `*.local.yaml`（gate 关时只 warning，用例精确过滤该类且其余 findings 仍须为空）。§8.11 的"非 loopback + open=true 报 error"属 config-check 行为 → **T1.6 落地项**（计划原文已载明）。全套 **371 passed**；ruff/format/pyright、根 `make lint`/`make test` 全绿；config/ 隐私 grep 干净

#### T1.6 — make config-check + python -m app.config（✅ 2026-11-24）

- **任务要求**：`make config-check` + `python -m app.config check|dump`（dump 打印合并后的完整能力视图供评审）；`check` 含**明文密钥扫描**与"引用了不存在的工具/server/plugin"检查；**外加**：`.env` 内变量名与 `DEPLOY_ENV_VARS` 白名单的近似命中检测（typo 如 `SESSION_TTL_DAY=7` 报"did you mean"；不 ban `SECRET_*` 等合法额外键，T0.2 评审遗留项 5 的落点）

- **验证记录**：`app/config/check.py`（引擎，环境探针全参数化 → 用例 hermetic）+ `app/config/__main__.py`（`check

#### T1.7 — 配置信任边界检查（✅ 2026-11-24）

- **任务要求**：配置信任边界检查（§8.7）：`config/` 属主/可写性、hook 脚本 world-writable、`CONFIG_ALLOW_LOCAL` 告警；启动与 reload 都执行

- **验证记录**：`app/config/trust.py` —— 一个检测器、两种执法口径。**检测面**：`config/` 目录自身 + 递归全部条目，world-writable（0o002）与 **属主==服务账号 uid** 皆为违规（属主即意味着随时能改权限，mode 位救不了这个姿态，§8.7 原文两条都执行）；command hook 额外要求：存在、可执行（argv 直传 spawn 的现实前提）、非 world-writable、**声明路径含 shell 元字符即拒**（argv 虽不解释 shell，写出 `x.sh; curl evil` 是笔误或试探，不是功能）。非 POSIX 平台 uid 探测退化为 -1（永不匹配）而非误报。**执法口径分层（本轮设计决定）**：`ConfigStore.bootstrap`/`reload` 调用 `apply_trust`——**错误即拒绝**（boot 抛 `ConfigLoadError`；reload 保旧快照、不烧版本号；`CONFIG_ALLOW_LOCAL=1` 时全部降级为 `DEV MODE` 前缀的醒目 warning 挂进快照 issues，"跳过检查"不存在）；`config-check` 复用同一检测器但**聚合成单条 warning**（"startup/reload 会拒绝"+分类计数+样例源），既让 T13.7 演练在部署面可见，又不把开发者机器（天然 own 自己的 checkout）的 `make lint` 刷成 15 行——开发机首启必须带 `CONFIG_ALLOW_LOCAL=1`，这条写进 README/T13.6 部署文档的既成事实。§8.7 末条"不引入 `CONFIG_TRUST_ON_STARTUP` 之类第二个跳过开关"以**不存在该开关**的方式满足（文档同步写明）。**接线**：bootstrap/reload 两处（plan"启动与 reload 都执行"逐字兑现，`load_config` 保持纯内容管线——T1.3/T1.4 的 40 个管线用例加一个 autouse fixture 声明"服务是另一个账号"，执法语义零污染）；reload 每次重新探测 ⇒ boot 之后目录被放宽也拦得住（用例断言"新字节在盘上、在跑快照还是旧的"这对组合）。评审自纠一处实错：`model_copy(update={"level"...})` 跳过再校验会留下"warnings 列表里装着 error 对象"的类型谎言，改为重建 `ConfigIssue.warning(...)`。用例 **9**（chmod 目录/文件、属主注入、缺目录、hook 四态×2、dev 降级、bootstrap 拒、**reload 事中放宽拒且保旧**、dev 首启带响亮 warning、聚合审计单条）；全套 **414 passed**；trust.py 93%、config 层 **91%**；`make lint`/`test` 全绿；对真实仓库 config-check 输出 1 条聚合 trust warning（本机=属主，语义正确）且 exit 0

#### T1.8 — 装配面的两个出口（✅ 2026-11-25）

- **任务要求**：装配面的两个出口：(a) **运维 CLI** `python -m app.config dump|report`（合并后视图 + 来源 sha256 + issues）；(b) **用户侧只读 API** `GET /capabilities`（tools/skills/agents 名称+描述+是否需审批）与 `GET /mcp/status`（脱敏：不含 command/args/env 名）。**reload = SIGHUP 处理器**（无 HTTP 端点）；`/config/report`、`/plugins`、`/admin/*` 一律不实现

- **验证记录**：**(a) CLI**——`report` 子命令补齐（`check` 审计 issues + `dump` 合并视图 + sources sha256 于一份 JSON；secret 字段照 dump 口径掩码；rc=有 error 即 1）。**(b) API**——新 `app/api/capabilities.py`：`build_router(store, config_dir, repo_root)` 闭包挂载（T5.2 在 lifespan 装配；session/CSRF 中间件由 T3 包裹，路由本身按 §7 白名单默认需 session），`GET /capabilities`（tools=enabled 集×`TOOL_METADATA` 的 blurb+read_only→`requires_approval`（ADR-009"只读直通、其余先问"的姿态）、skills=slug/name/description/when_to_use、agents=slug/name/description）、`GET /mcp/status`（仅 name/transport/enabled/requires_approval/state=not_connected 占位+tool_count/last_error=None，live 状态归 T11.2）。**红线是构造性的**：响应模型里没有可泄的字段，测试再对**原始响应文本**正则扫 `command`/`env`/`.yaml`/`config/` 与 launch 值（`fs-server-binary`/`FS_TOKEN`/url host/Bearer 全不在 `/mcp/status` 体里）。**临时性明标**：`TOOL_METADATA` 表 key 集 == `BUILTIN_TOOL_NAMES` 的断言就是 T6.1 迁移锚（届时删表、从 ToolSpec 派生）；skills/agents 视图每请求扫盘是 UI 预览语义（快照刻意不带路径），T9.2/T10.1 的 SkillIndex/AgentIndex 进快照后这两个参数消失——两处都写进 docstring。`scan_resources`（与 config-check 同一 parser）补 `when_to_use` 字段供本视图。**SIGHUP**——`app/config/reload.py`：`SighupReloader.install/uninstall/drain/pending`；loop.add_signal_handler 绑定、回调只建任务（信号回调内禁止 await 的现实）；**合并语义**：在途 reload 期间的后续 SIGHUP 记 warning 跳过、不排队（churn 保护，用事件门测得恰好跳 2 次）；结果大声进日志（§12：成功 INFO 带两版本号+来源数，拒绝 ERROR 带"still serving vN"+首个错误全文）；`drain()` 留给测试与 T13.5 优雅关闭。audit_log("reload") 留 TODO(T5.2)（表在 T2.6）。**(c) 无 admin 面守卫**——`grep -rn require_admin / /admin / "/config/report" / "/plugins"` 式源码扫 app/** 全树零命中（T0.4 hygiene 用例同族）。**验证列逐条**：report/dump 输出含 sources sha256（长度 64 断言）✓；`/capabilities`+`/mcp/status` 原文正则扫描无一命中 ✓；**真 `signal.raise_signal(SIGHUP)` 走事件循环处理器**（非 mock 调用）→ version 1→2、held 旧快照对象内容与版本号分毫不动、坏配置信号后 store.current 仍为旧对象且日志 REFUSED ✓；卸载前后 getsignal 对照（且刻意不在默认 disposition 后真投递——SIGHUP 的 SIG_DFL 会杀 runner，测试注释写明）✓。16 用例；全套 **430 passed**；`app/api` 100%、reload 96%、config 层 91%（`__main__.py` 由 subprocess 真跑、instrument 不计，同 T1.6 注）；根 `make lint`/`test` 全绿；隐私 grep 干净


### M2 数据层（仅运行时事实）

#### T2.1 — app/db/sqlite.py（✅ 2026-11-25）

- **任务要求**：`db/sqlite.py`：连接工厂（WAL/busy_timeout/foreign_keys）、写单线程 executor + 读并发、事务上下文管理器

- **验证记录**：**工厂 `open_connection`**：SQLite < 3.37 拒绝（ADR-003 fail-fast，用例 monkeypatch 版本元组钉死边界）；写连接 `PRAGMA journal_mode=WAL` **回读核验**（文件系统不支持 WAL 即拒，不许静默降级成锁 contentious 的 journal）、`busy_timeout=5000` 与 `foreign_keys=ON` 同样回读核验、`synchronous=NORMAL`（WAL-safe 配对：断电最多丢末尾若干提交、进程崩溃不丢已提交数据；`FULL` 留给不同意此取舍的部署，均写进 docstring）、`isolation_level=None`（禁绝 pysqlite 隐式事务魔法，BEGIN 全部显式）；读连接 URI `mode=ro` ⇒ 写尝试死在 SQLite 层而非约定层；写连接保持 `check_same_thread=True`（线程约束由 SQLite 自己执法），读连接 False 且靠池的独占租约兑现安全。**`SqliteDatabase`**：写=专用单线程 executor + 唯一写连接（连接在该线程上创建）；`write(fn)` 在 `BEGIN IMMEDIATE…COMMIT/ROLLBACK` 中执行回调，且回调=**单个 executor job** ⇒ 两任务的事务在写线程时间轴上构造上不可交错、块内无 await 缝隙；`transaction()` 异步上下文管理器供"按中间结果分支"的流程（`Transaction.execute/executemany/query/query_one`），整块持进程级写锁、每语句一个写线程 job，退出即 COMMIT。**取消语义（本模块的硬问题，docstring 成文）**：线程不可打断 ⇒ 已开工的 job 必跑完；`_await_job` 在反复取消下仍等到 job 结束才返回，BEGIN/COMMIT/ROLLBACK 类收尾语句**永不丢失排队中的执行** ⇒ 取消不会在共享写连接上遗留悬挂事务、不会提前归还租约；job 自身失败不被取消吞掉（随 `__cause__` 同行）。用例分别钉住：语句间取消→全回滚且库随后正常可用；执行中取消→事务照常提交而调用方仍收到 CancelledError。**读快照契约**：整个 `read(fn)` 回调跑在一个 deferred 读事务里（多语句读=单一快照）——这条是原子性用例**当场抓到 torn 观测后收紧的**：原实现两次 count 各取各的隐式快照，父子计数被观测到 (0,1) 中间态；修复后并发 30 对"父+子"双插事务 × 40 轮观察零撕裂，且失败回调立即回滚防池连接带着旧快照回池。**误用防呆（`SqliteUsageError`）**：同任务事务内 `write`/`read`/再开 `transaction`（前者死锁、后者漏读自身写）由 contextvar 标记拦截（标记随子任务传播）；块外句柄自动封存；close 幂等且关后三入口全拒。**验证列逐条**：200 并发 `write`（+5 交错读协程）零 `database is locked` ✓（临时文件库；写全部落在同一线程、读线程集与写线程及 loop 线程互斥）；busy_timeout 实战验证——外部 raw 连接持写事务 60ms，池写任务阻塞无错、读者经 WAL 不受阻、外部提交后成功 ✓。21 用例；全套 **451 passed**；app/db 语句覆盖 91%（未覆盖均为半开清理/close 竞态/rollback 失败等防御支路）；根 `make lint`/`test` 全绿。**移交项**：T2.2 迁移用 `open_connection`（池建立之前的路径）+ `schema_version` 表；`close()` 接线 lifespan 归 T5.2/T13.5；"读只见已提交"是 §7 SSE 游标重放语义的地基之一。

#### T2.2 — app/db/migrate.py + migrations/0001_init.sql（✅ 2026-11-25）

- **任务要求**：`db/migrate.py` + `migrations/0001_init.sql`：**14 张表**（§6，无 registry 类表、无 permission_rule/skill/mcp/plugin/hook/secret/settings）；schema_version、幂等、lifespan 钩子

- **实现与验证记录**：**表集合与 §6 逐列核对**（脚本比对 14 表 × 全部具名列，零缺失；`client_msg_id` 与 `message` 其余列同表，服务 §7 幂等）。STRICT 表 + 列级 CHECK 把 §4 的字面枚举（`namespace`/`kind`/`role`/`visibility`/`storage`/`permission_effect`/`grant_scope`/interrupt `type`+`status`）落在 DB 层；`run.status`/`container_state`/`tool_call.status` 三处集合带 TODO，待 T4.1/T6.4/T6.2 定稿时以 000N 迁移复核（改枚举=新迁移，不动历史）。**`schema_version` 由 runner 自己 `CREATE IF NOT EXISTS`**（它不能是自己的一次迁移，鸡生蛋）；`applied_at` 走 `app.core.clock` 而非 `DEFAULT CURRENT_TIMESTAMP`，所以 FakeClock 能冻结迁移时间（用例钉死）。**每文件一个显式事务 + 逐语句执行**：`sqlite3.complete_statement` 拆句（对 trigger 体的 `BEGIN…END;` 安全，naive `;` 切分不安全），**刻意不用 `executescript`——它会先隐式 COMMIT 当前事务**，会让"失败即回滚整个文件"变成假承诺。用例验证 0002 在第 3 条语句失败后 `good` 表不存在、`schema_version` 仍只有 (1,)，且重试报同一句 #3。**历史不可变的四条口径**：目录不存在/无迁移/名字不合 `NNNN_name.sql`（大小写与前缀数字点名）/版本号重号或不连续从 0001 起 —— 全部是点名错误；已应用版本对应文件被删 → 报"row N has no migration file"并指名应有文件名；重命名 → 报"applied as X but the file is now Y"；DB 记了 3 而 0001 未记录 → "refusing to run out-of-order"（不"顺手补跑"）。**迁移文件内禁事务控制语句**：语句首词 BEGIN/COMMIT/ROLLBACK 直接拒绝，报错说明归属（SQLite 原生的 "cannot start a transaction within a transaction" 不指名是哪个文件哪条语句）。**级联图**以"抹除用户=抹除其全部运行时数据"为轴（users→thread→message→message_part、run→event_log/tool_call/interrupt 全 CASCADE），**唯独 `audit_log` ON DELETE SET NULL** —— 审计是安全证据，不随账号消失（用例断言级联后审计行仍在且 user_id 为 NULL）；`thread.last_run_id → run` 是同文件内正向引用（SQLite 在 DML 时才解析父表，故安全，注释写明）。`message(thread_id,seq)` 与 `event_log(run_id,seq)` 的 UNIQUE 是不变量#2 的持久化形态；§7 的 `client_msg_id` 幂等唯一性用**部分索引**（`WHERE client_msg_id IS NOT NULL`），服务端生成行不参与去重。**lifespan 钩子**：`migrate_database(path)` 自带连接、幂等，刻意保持同步且在 `SqliteDatabase.open()` **之前**调用（单写者池此时还不存在，见 `app/db/__init__.py` 顺序说明）；用例串起"迁移完→开池→读写→journal_mode 仍是 WAL"。**刻意缺口（写进 docstring）**：不存内容 checksum，故"改已应用文件内容"不被发现；若 T13 硬化要补，加列加迁移即可。**验证列逐条**：空库→v1（14 表精确等集 + `sqlite_%` 系统表排除）✓；重复执行 `up_to_date`、数据与历史行分毫不动 ✓；缺文件四类报错 ✓。20 用例；全套 **471 passed**；`app/db/migrate.py` 100%，`app/db` 合计 94%；根 `make lint`/`test` 全绿；隐私 grep 干净（DDL/测试内无机器本地路径与本地凭据）。**移交项**：T2.3 的 `event_log` repo 直接复用 `seq` 唯一约束做 `(run_id,seq)` 重放；T2.6 的 `audit_log.action` 枚举在此留空待定义。

#### T2.3 — event_log repo（✅ 2026-11-25）

- **任务要求**：`event_log` repo：`append` → `(cursor, seq)`、`replay(thread, after_cursor, limit)`、delta 批量合并写入（每 N 个或 200ms）

- **实现与验证记录**：**`append/append_batched` → `EventRef(cursor, seq)`**：seq 在写入事务内按 run `COALESCE(MAX(seq),0)+1` 取号——T2.1 的写连接单线程串行 ⇒ 读-插序列**构造上无竞争**，与 schema 的 `UNIQUE(run_id,seq)` 同形（不变量#1/#2 的直接落点）；cursor 取 `lastrowid`（AUTOINCREMENT，即 SSE `Last-Event-ID`）。**"delta 批量合并写入"的口径钉死为"多事件合并进一个写事务"**，不是把 delta 内容拼接成一行：payload 形状（text/thinking/args 的字段名）到 M4/M5 才定，拼接行会破坏 §7 承诺的每-delta 游标粒度——两条理由都写进模块 docstring，将来若做内容级 coalescing 是一次显式改动而非既成事实。**`EventBatcher` 是拉式的**（无后台任务）：计数触发（默认 64）在 `append` 内即时 flush 并**返回被冲出的 refs**；时限触发（默认 200ms，走 `app.core.clock.monotonic()`，FakeClock 可驱动）由调用方在 await 边界调 `flush_if_due()`；**run 到终态或抛错时调用方必须 `finally: flush()`**——repo 无法代劳（只有 run 的 task 知道 run 结束了），这条 recorder 契约写进 docstring 并用"正确 vs 错误交错"用例钉住（urgent 事件前必须 drain，否则游标序≠逻辑序）。**live fan-out 延迟 = flush 延迟**（≤200ms）是 §12 权衡的显式化，不是事故；EventHub（T5.1）订阅的是 flush 出来的 refs。**`replay(thread, after_cursor, limit, visibility=None)`**：游标分页（`id > after ORDER BY id LIMIT`），`None`=含 internal（诊断/inspector），流式路径传 `'ui'`；redaction 属上游 recorder（§8.6），repo 只保证 `json_valid`。**验证列逐条**：seq 连续 ✓（单 run 1..n；20 并发 append 后每 run 仍 gapless）；跨 run 全局 id 单调 ✓（两 run 交错插入 cursor 严格递增 + gather 后读回排序一致）；replay 无缺无重 ✓（limit=3 翻页拼回全集、`after_cursor` 中点截断只剩新行、thread 隔离、visibility 过滤）；批量后仍保序 ✓（混 run 批 flush 后 cursor 序=到达序、`(run_id,seq)` 逐点对账）。15 用例；全套 **485 passed**；`event_log.py` 100%、`app/db` 合计 95%；根 `make lint` 全绿。**移交项**：T4.x EventRecorder 负责 append/flush_if_due/finally-flush 与 redaction；T5.1 EventHub 消费 flush refs；run-local 重放读路径（`GET /runs/{id}/events?after_seq=`）归 T5.x API；retention 裁剪 T13.5。

#### T2.4 — repos：thread/message/message_part/run/tool_call/usage + compaction（✅ 2026-11-25）

- **任务要求**：repos：`thread/message/message_part/run/tool_call/usage`（全部带 `user_id` 谓词）+ `compaction`

- **实现与验证记录**：**§8.2 防呆落成 API 形状**：新增 `app/core/principal.py`（`Principal`，**无 role 字段**——ADR-004；刻意放在 core 而非 db：M3 session 解析产出它、M2 全部 repo 消费它），六个 repo 的每个方法第一参数都是 `Principal`，**没有任何 user_id 参数可传**——所有权谓词只能来自认证身份，调用方想越权都没有形参。无 user_id 列的从属表（`message_part`/`tool_call`/`event_log`/`compaction`）通过父表 JOIN 强制谓词（`JOIN thread t ON … AND t.user_id=?` / `EXISTS(SELECT 1 FROM run r …)`）。**越权与不存在同一回答**：读→`None`/`[]`，写→`NotFoundError`（"存在但不属于你"不泄露，无存在性 oracle；集成用例对**每个**读写面逐一断言 u2 视角全空/全拒，且 u1 视角零副作用）。**T2.3 回填**：`event_log.replay/append` 原本不带 principal（集成用例当场抓到：u2 能 replay u1 的 thread）——本次补上 run/thread 双所有权校验（写，事务内每 id 查一次、批内缓存）与 replay 的 JOIN 谓词；`EventBatcher` 改为构造时持有 principal（一个 recorder 一个 batcher 一个身份）。**顺序一致性契约**（验证列"读回顺序一致"）：message.seq 事务内 `MAX+1` 按 thread 计（与 event_log 同款、写连接串行⇒无竞争；15 并发 append 后 gapless 1..15）、part 按 id（append-only）、tool_call 按 id（=dispatch 序）、thread list 按 updated_at DESC（run create 在同一事务里顺手更新 `last_run_id`+`updated_at`，调用方不可能忘）。**§7 幂等**：`client_msg_id` 命中即返回既有行 `(msg, created=False)`（调用方交回同一 run_id）。**归档语义**：archived thread 拒收 message/run（`ConflictError`）；archive 幂等。**run 生命周期**：`set_status` 终态盖 `finished_at`、同终态重入幂等（recorder 重试不炸）；`request_cancel` 幂等置位（返回"本次是否翻转"）；`add_usage`/`bump_turn` 增量列更新；`status` 集合与 schema CHECK 同源（`RUN_ACTIVE`/`RUN_TERMINAL` 镜像，TODO(T4.1) 复核）。**tool_call**：`start`（run 所有权→`NotFoundError`；`(run_id,call_id)` 撞唯一约束→`IntegrityError` 视为 dispatcher 编程错误）+ `finish`（终态集 completed/failed/denied；`permission_effect`/`rule_source`/`grant_scope` 只作证据落库，ADR-015）。**usage**：`totals(since)` 供 §8.10 日预算窗口、`totals_by_model` 供 §7 用量页、run_id/thread_id 可空（pre-run 计费也入账）。**compaction**：`record` 校验 thread/run 归属 + 区间/非负先行 ValueError（快过 schema CHECK）、`latest` 供 ContextBuilder（T13.1）。`_common.py` 收口实体 id 归一（UUID|str→canonical TEXT）、时钟时间戳（无 CURRENT_TIMESTAMP 默认值，FakeClock 全程可驱）、JSON dumps/loads。`model`/`permission_mode` 的 snapshot 校验**刻意不在 repo**（§6 注：写前校验属 API 层 T5.x，repo 不 import config 层）。**验证列逐条**：集成"建 thread→写消息→跑 run→读回顺序一致" ✓（含非 ASCII payload 往返、parts 序、tool_call 证据列、thread.last_run_id、usage totals、事件流与消息 seq 双单调）；"越权读返回空" ✓（全读面 None/[] + 全写面 NotFoundError 对偶断言）。21 新用例；全套 **506 passed**；`app/db` 96%（event_log/usage/migrate 100%，未覆盖均为防御支路）；根 `make lint`/`test` 全绿；隐私 grep 干净。**移交项**：T2.5 artifact 存储（message_part/artifact_id 已就位）；T2.6 audit_log repo（`users.status` 改动、grant=session 的落点）；T5.x API 层做 snapshot 校验与游标分页参数化；M3 由 session 解析产出 `Principal`。

#### T2.5 — artifact 存储（✅ 2026-11-25）

- **任务要求**：`artifact` 存储：sha256 去重、`artifacts/<sha[0:2]>/<sha>` 落盘、大小上限、binary/media 判定

- **实现与验证记录**：**内容寻址**：sha256 UQ 是 §6 原设计——artifact 是**全局字节实体**而非 per-user 数据，重复字节恒命中同一行（同一 id），kind/media/来源记**首写者**溯源（重 put 换 kind/换 run 不改行，测试钉住）。**落盘顺序铁律：文件先行、DB 随后**——有行无字节 = 断链引用，有孤儿文件 = 不可见垃圾（GC 归 T13.5）；tmp+`os.replace` 原子写（并发读者永不见半截字节；writer 抛错时 tmp 清走、终位无残骸，用例直测清理路径），dedup 命中路径**自愈**：行在文件丢→重写再返回（用例：unlink 后重 put，同 id 且文件复原）。`path` 列存 **DATA_DIR 相对路径**（可移植规则：DB 里永不出现绝对路径）；`path_for` 对存储根做**包含性校验**（手改 DB 行伪造 `../..` 指向 → `ArtifactError`，防御纵深用例）。**大小上限**：构造参数 `max_bytes`（默认与 schema `TOOL_RESULT_BYTES_HARD_MAX` 同量级 8 MiB；**刻意不 import config 层**——db↛config 的方向纪律，T13.3 spill 策略接线时把 snapshot 值显式传进来）；`put` 前置检查、`put_file` **在流式读取中边哈希边计数**，超限的源永远不会完整落盘（用例断言行数=0 且无 tmp 残留）。**binary/media 判定**（无 libmagic，纯 stdlib）：filename 后缀 hint > magic 表（png/jpeg/gif/webp/pdf/zip/gzip/bmp）> NUL/UTF-8 sniffing；空字节=text/plain；矩阵用例逐格钉住（hint 覆盖 sniffing、未知后缀落回 sniffing、非法 UTF-8 无 NUL → octet-stream）。**§8.2 scoped get**：artifact 无 user_id 列，可见性**经引用链**——`get()` 对四条 EXISTS 做并（created_by_run→run.user / tool_call→run / message_part→message→thread / compaction→thread），越权读=None；**无溯源无引用的孤儿行连写者本人都不可见**（孤儿属 GC 域，不是读面，用例钉住）。run 归属在**去重快速路径之前**校验（越权 run_id 无论字节是否已存在都是同一个 NotFoundError，无存在性 oracle）；`op` 内的重复校验删去（schema FK 即竞态网，run 中途被删→IntegrityError 而非静默无主行）。`data_dir` 构造注入（lifespan 传 `EnvSettings.data_dir`；本模块不读 env）。**验证列逐条**：重复写命中同一 id ✓（同内容异 kind、put/put_file 交叉都命中）；超限拒绝 ✓（两条路径、行与文件双零残留）；并发写不损坏 ✓（20 协程同内容→1 行 1 id 字节完整；20 种内容→20 行逐条 sha/size/字节对账）。15 用例；全套 **521 passed**；`artifacts.py` 100%、`app/db` 97%；根 `make lint`/`test` 全绿；隐私 grep 干净。**移交项**：T6.2 dispatcher 接线 spill→`put(kind="tool_output")`；T6.6 file 工具 `put_file`；T13.3 per-tool 上限接线 + 孤儿 GC；T13.5 retention 连同文件删。

#### T2.6 — audit_log repo + 事件类型枚举（✅ 2026-11-25）

- **任务要求**：`audit_log` repo + 事件类型枚举（login/logout/session_grant/approve/deny/reload/config_check_failed）

- **实现与验证记录**：**枚举取 plan 七项 + 五个已规划消费者的前向声明**（`user_disabled`/`user_quota_changed`→T3.3 运维 CLI、`usage_anomaly`→§8.11(c)、`global_breaker`/`container_cap`→T13.4 两道闸），每成员注释指名消费者 TODO；`StrEnum` 且 `MEMBER = "value"` 形式（§4 注 2 纪律）；**schema 故意不对 action 加 CHECK**——词汇表归代码所有，DB 不该悄悄 gate 枚举演进；未知 action（enum 外字符串）在 record/list 两侧都 ValueError 拒绝。**匿名事件是合法形态**：failed login（未知账号）、reload、config-check 失败、CLI 运行（shell principal 不是 app 用户）→`record(principal=None)`；相应地 `list()` 的 §8.2 谓词是 `user_id = principal`，**NULL 行对任何 HTTP principal 不可见**，跨用户读只有 `list_sync(user_id=None)`（CLI 面，测试钉住 login+user_disabled 同流不同视角）。**detail 落库前过 `redact_secrets`**（§8.6 共用 redactor，sk-/Bearer/JWT/PEM）——测试同时断言读回值与**原始列文本**都无明文 key（"日志里脱敏、库里原样存"不算脱敏的反例被堵死）。**"无 HTTP 写入路径"的可执行形式**（不是一句注释）：(a) import 边界守卫——`app/api/**/*.py` 零引用 `app.db.audit/AuditRepo/record_sync`（T3.x 登录审计写在 auth service，route handler 永不直接触 audit；守卫注释写明届时不变量如何迁移）；(b) 路由装饰器静态扫描——所有 `@router.<verb>("/path")` 里无 audit 形路径（刻意不做真起 FastAPI 扫 routes：会因 §8.7 信任边界在开发机上拒绝 bootstrap，静态扫描是恒绿等价物）。**append-only 守卫**：模块源码大写扫描无 `UPDATE AUDIT_LOG`/`DELETE FROM`（prose 里的动词不算语句），`AuditRepo` 无 delete/purge/update/erase/truncate 方法；裁剪归 T13.5 retention 策略而非 repo API。ts 走 `app.core.clock`（FakeClock 用例）；`record_sync` 与异步路径共用同一 builder（CLI 与 service 写入形状不可能漂移）。**验证列逐条**：写入与按用户过滤读 ✓（新旧序、action/since/limit 过滤、匿名不可见、sync/async 同流）；无 HTTP 写入路径 ✓（双守卫）。10 用例；全套 531 passed；`audit.py` 100%、`app/db`+`app/core` 97%。**补刀（同日晚）**：reload 的 `TODO(T5.2)` 原计划"等 M2"——M2 已收官，就地接线：`SighupReloader.__init__` 新增可选 `audit: Callable[[ReloadReport], Awaitable[None]] | None` sink（config 层**依然不 import db 层**，依赖方向不破；生产由 T5.2 lifespan 传入闭包 over AuditRepo——届时一行）；sink 异常**不翻转 reload 结果**、以 `audit sink failed` ERROR 大声进日志（两条用例：sink 收到 report 且与 last_report 同一对象；bad_sink 下 reload 照常 version 2）。共 12 用例、全套 **533 passed**；reload 97%、audit 100%；根 `make lint`/`test` 全绿；隐私 grep 干净。**移交项**：T5.2 lifespan 传入 reload/`CONFIG_CHECK_FAILED` 两个闭包；T3.2/T3.3/T7.4/T8.2/T13.4 各按 enum 注释接线；retention/GC 策略 T13.5。**M2 收官**：六件（连接工厂/迁移/事件流/六 repo/artifact/audit）全部 ✅。


### M3 认证与多用户

#### T3.1 — app/auth/passwords.py（✅ 2026-11-25）

- **任务要求**：`auth/passwords.py`：scrypt 哈希/校验（参数记录、constant-time 比较）

- **实现与验证记录**：**参数**：§8.1 钉 `r=16, p=1, dklen=32`，`n` 由本项定 `2**15` ⇒ 内存代价 `128·r·N` = 64 MiB（落在 OWASP 口令存储指引列出的 scrypt 档位之上，且远低于登录成为进程最慢一环的量级）；提高代价=改 `DEFAULT_PARAMS` 一行，**无迁移、无失效账号**。**两列拆分**：`pw_alg` = `scrypt$N=32768,r=16,p=1,dklen=32`（策略/可 grep：谁还在旧参数上），`pw_hash` = `hex(salt)$hex(dk)`（每行材料）；`0001_init.sql` 已发布⇒其内联注释"hex(hashlib.scrypt(...))"不回改（历史不动），**权威格式写在 §8.1**，§6 行只指过去。两半只以 `PasswordRecord(pw_hash, pw_alg)` 一起流动（`.encode()` 按列序给 repo），因为"哈希配了不是产生它的参数"是这个布局唯一会被破坏的方式。**升级路径**：`check_password()` 一次解析返回 `PasswordCheck(ok, needs_rehash)`；`needs_rehash` 描述**行**而非本次尝试（口令错时对旧参数行仍报 True），调用方只在 `ok and needs_rehash` 重写——把"这行健康吗"和"有人猜中了"绑起来是错的。**`maxmem` 必须显式**：OpenSSL 的 EVP 内存上限默认 32 MiB 且它计的工作集大于 `128·r·N`，不传则本项目的每次哈希都 `ValueError: memory limit exceeded`（会被误读成加密坏了）；`_derive` 统一传 `2×memory + 1 MiB`，并有 spy 用例钉住"kwargs 真的到位"（这类守卫比注释耐改）。**constant-time 的可检验形式**：monkeypatch `hmac.compare_digest` 断言恰好一次比较、两侧等长 bytes、且**比较的从来不是口令本身**；不写计时用例（那测的是机器不是代码）。**输入边界三条**：空、> `MAX_PASSWORD_CHARS=1024`（scrypt 建立代价对口令长度线性，不设限=便宜的 CPU 放大器）、无法 UTF-8 编码（JSON body 里的孤立代理对会在 crypto 路径里抛 `UnicodeEncodeError`）。写侧 `raise PasswordInputError`，读侧一律返回 `False`——**边界在写侧强制过，所以不存在"被拒输入对应的哈希"，False 永远是真的、不可能锁死本人**；不做 strip / case-fold / Unicode 归一 / SHA-256 预哈希（每一条都会把两个不同口令变成同一个口令；预哈希是 bcrypt 的 72 字节限制才需要的，scrypt 不需要）。**未知账号**：`verify_missing_user(password)` 永远 False 但照样付一次 `DEFAULT_PARAMS` 的 KDF（盐每次新），否则开放注册面上"响应快=账号不存在"成为枚举 oracle（§8.11）；越界输入落到内部常量继续付代价，使该分支本身不成为时序信号。**分层决定：两个异常刻意不是 `AppError` 子类**——`app/core/errors.py` 拥有 HTTP code↔status 词汇表，而它的注册表用例是"枚举所有 AppError 子类"，从 crypto 模块里加子类会让该集合取决于哪个测试文件先被 import（本次就是这样被抓到：`test_errors.py` 在整套里变红）；改为 `PasswordInputError(ValueError)` / `PasswordDataError(RuntimeError)`，HTTP 映射归 T3.2/T3.3 的 auth service，并加用例反向钉住"不得进入该注册表"。坏材料（截断/大写/非 hex/奇数长度/salt 短于 16/digest 与声明 dklen 不符/陌生 `pw_alg` 语法）全部 `PasswordDataError`⇒与"口令错"在日志里可分（否则用户被永久告知"你密码错了"），而对外仍是 §7 的统一凭据失败；异常文本不回填哈希材料（用例断言）。`hash_password(salt=...)` 只作确定性/导入钩子，且仍要求 ≥ `MIN_SALT_BYTES`⇒"顺手复用同一个盐"会报错而不是悄悄变弱。**验证列逐条**：正/误口令 ✓（含大小写、前后缀、首尾空格、NUL 与换行视为内容而非边界、7 组近似口令全拒）；参数升级路径 ✓（旧参数行仍可校验 + 标记 + 重写后同口令可用 + 回滚后旧行仍可用 + dklen 变化同样算升级）；哈希不含明文 ✓（原串/UTF-8 的 hex/反序/sha256/sha512/首词在两个列里都零命中，且两半任一都不等于 sha256 或单轮 pbkdf2 的输出——防"有人把 scrypt 换成一次哈希"）。90 用例；全套 **623 passed**；`app/auth/passwords.py` **100%**；根 `make lint`/`test` 全绿（ruff/ruff format/pyright 0 error）；隐私 grep 干净（无本机路径/版本/时序数字，代价以原则+待 T13 复核表述）。**移交项**：T3.2 登录事务里 `ok and needs_rehash` 重写 + `last_login_at` + `AuditAction.LOGIN`，未知账号分支**必须**调 `verify_missing_user`；T3.3 注册的口令强度策略（长度下限属产品/注册提示，§8.11，不在本模块）且 HTTP body 上限必须是本模块边界的**子集**（超限 400 无人能解释、静默截断=改写了口令）；T3.3 运维 CLI 可用 `needs_rehash()` 全表扫描（不需要任何认证）；T13.x 部署前按宿主复核 `n` 与登录路径代价。


#### T3.2 — app/auth/sessions.py + app/auth/deps.py + /auth/* 路由（✅ 2026-11-25）

- **任务要求**：登录签发 cookie、滑动过期、logout 吊销、`status=disabled` 账号在 session 解析阶段即拒（不只是登录时）、`/auth/*` 路由；**不实现 admin 权限依赖**（无 admin 角色，ADR-004）

- **实现与验证记录**：**分层**：`app/db/{users,sessions}.py`（SQL 与 §8.2 形状）→ `app/auth/sessions.py`（凭据流程 + 审计 + 滑动判定，**不含 HTTP 词汇**）→ `app/api/auth.py`（四个路由：`/auth/login` `/auth/me` `/auth/logout` `/auth/password`；`register` 归 T3.3）+ `app/auth/deps.py`（§7 的门）。**"吊销 = 删行"**：`sessions` 表按 §6 没有状态列，所以 logout/password 直接 DELETE，**没有可以被某个调用忘记清的 revoked 标志**（用例：双 logout 第二次 False、resolve 立即 None）。**"禁用即刻失效"做成了查询的性质而不是调用的纪律**：`SessionRepo.resolve` 的 SQL 带 `JOIN users ... AND u.status='active'`，因此不存在"某个 handler 忘了查 status"这条 bug 路径；e2e 用例走的就是这条路（登录→disable→`/auth/me` 401、`/probe` 401，cookie 仍在 jar 里⇒吊销是服务端状态），并断言 re-enable 后同一 cookie 复活（谓词的证据而非巧合）。**滑动过期的写放大**：`ttl` 取 `SESSION_TTL_DAYS`（env，默认 30），两个阈值——剩余 ≤ TTL/2 才 `UPDATE expires_at` 并**重新下发 cookie**（`Max-Age` 与行同源，故浏览器副本不会先于服务端行过期），以及 `last_seen_at` 落后 ≥1h 才单独刷新；都不满足时**纯读**（用例逐条：60s 时整行字节不变、越过阈值后只动 `last_seen`、到半窗才动 `expires_at`）。这条门是必需的：中间件挡在每个端点前，"每请求一次写"会把单写者线程变成瓶颈。**cookie 属性只有一个装配点** `session_cookie_header()`（`Path=/; HttpOnly; SameSite=Lax; [Secure]; Max-Age`，清除时 `Max-Age=0` + epoch `Expires`），路由与中间件共用⇒不可能漂移（用例把五个属性钉成字符串断言）。**登录的三种失败是一个答案**：`GENERIC_LOGIN_FAILURE` 同一文案、同 `unauthenticated` code、不设 cookie；未知账号与已禁用都调 `verify_missing_user()` 付一次 scrypt（用例断言"未知账号确实算了"且"已禁用**没有**碰本人的凭据行"——状态检查在验证之前，所以禁用账号即便凭据行损坏也不会 500）；malformed email（空/含空格）在 repo 里是 ValueError，登录把它折成"未知账号"同一分支（调用方知道自己发了什么，短路不泄露任何东西）。**一个事务**：登录成功后 `stamp_login_sync` + （`needs_rehash` 时）`apply_password_sync` + `issue_sync` 共用同一 `now` 与同一写事务（repo 提供 sync 片段、async 方法包住它——沿用 T2.6 `record_sync` 的先例），所以"last_login 比最后一个 session 还新"这种半提交状态不可能出现；失败登录**一行都不写**（用例断言凭据与 last_login 原样）。审计写在事务**之后**：审计故障不该把已证明口令的人踢出去。**参数升级端到端**：登录 legacy 参数账号 ⇒ `pw_alg` 变策略值、salt 变、`login` 审计 `params_upgraded:true`、二次登录不再重写（`false`）⇒ T3.1 的 seam 真被接上了。**改口令语义**：必须带当前口令（偷来的 cookie 不能变成账号接管；此处区分"当前口令不对"是有意的——调用方已认证，不是枚举面），成功后 `apply_password_sync` + `revoke_all_sync(except=current)` 同事务（崩在中间会留下"改了密码但攻击者 session 还活着"），当前 session 保留，审计 `password_changed` 带吊销计数。**§8.2 的例外被写成边界而非漏洞**：两个 pre-auth 读（`get_by_email`、`resolve(token_hash)`）——后者由调用者已持有的 secret 定键，前者只回答"这个被声称的身份是否存在及其凭据"，且都只返回流程所需列；`sessions.issue` 拒绝非 64-hex 的 `token_hash`（存原文 token 会把"DB 读一次=发一把会话"变成现实，用例专门钉死）；`token_hash` 不出仓（`Session` dataclass 不带它）、raw token 不出响应体（用例断言 cookie 值≠DB 摘要且 sha256 后相等）。**`users.status` 与配额没有任何服务内写路径**：`UserRepo` 无 status/quota 方法（用例 `dir()` 扫描），只有 `set_status_sync`/`set_quota_sync`/`list_sync` 三个 CLI 片段，且 `app/auth`+`app/api` 全树不得出现这些名字（守卫用例）——§13-D3 的"只能走 CLI"至此是结构性的。**门是中间件，依赖是证据**：豁免表是 `(方法,路径)` 集合（`POST /auth/login`、`POST /auth/register`、`GET /healthz`；§7 列的是端点而非前缀，所以 `GET /auth/login` 仍 401、未注册路径也 401 而非 404——不暴露路由清单）；scope key 用自有命名并在 `finally` 摘除（ASGI 级用例直接驱动中间件断言"调用内可见、调用后消失"）；`lifespan`/`websocket` scope 与非 `OPTIONS` 的区分都有用例（Starlette 会把 lifespan 送进中间件，`scope["method"]` 缺失会在启动时 KeyError）；**装错方向是 fail-closed**：不装中间件时 `AuthedPrincipal`/`AuthedSession` 自己 401（用例），配错前缀只会让登录打不开。**错误映射只有一个 seam** `auth_domain_errors()`：`PasswordDataError`⇒500 `server_error`（坏材料不能报"你密码错了"，且 body 不含材料）、`PasswordInputError`⇒400 `invalid_request`（不回显口令）；T3.1 的两个异常因此可以保持非 `AppError`。**HTTP 测试用 `httpx.ASGITransport` 而非 `TestClient`** 并在文件里写明原因：`SqliteDatabase` await 的是调用方 loop 上创建的 future，而 TestClient 每个请求跑在自己的 portal loop 上。`/auth/me` 的响应形状按 §7 的"当前用户 + 能力位"落为**身份 + 本人配额 + 会话到期**，能力面仍只在 `/capabilities`，且 `AuthUser` 逐字段构造（不用 `from_attributes`）⇒将来给 `users` 加一列不会自动进响应；用例对响应原文扫 `pw_hash`/`pw_alg`/`token_hash`/`role`/`admin` 零命中。**顺带被自己的守卫抓到一次**：`app/api/auth.py` 的 docstring 写了 `app.db.audit` 字样，T2.6 的"app/api 不得引用审计层"文本扫描当场变红——红线有效，改的是措辞不是守卫。**验证列逐条**：登录→me→logout→me 401 ✓；过期 cookie 被拒 ✓（未被使用过的 session 精确在 ttl 后失效；被用过的因滑动而活过原 deadline，两条都是断言）；注册后被 disable ⇒ 在世 session 立即失效 ✓（HTTP + service 两层）。96 用例（35 repo / 30 service / 31 api）；全套 **719 passed**；`app/db/{users,sessions}.py`、`app/auth/{sessions,deps}.py`、`app/api/auth.py` 均 **100%**；根 `make lint`/`test`/`config-check` 全绿；隐私 grep 干净。**移交项**：T3.3 —— `POST /auth/register`（用 `UserRepo.create` 落 `settings.yaml` 的配额默认值、口令强度下限在此定义、body 长度上限必须是 T3.1 边界的**子集**、IntegrityError⇒409）与三个 CLI（`list_users`/`set_user_quota`/`disable_user` 走本项的 sync 片段并写审计）；T3.4 —— CSRF 中间件插在 session 门**之后**（§8.3 顺序），登录/注册限速桶（`login_failed` 审计行的速率由它兜住）；T5.2 —— lifespan 里 `SessionService(db, ttl_s=env.session_ttl_days * 86400)` + `build_router(auth, secure_cookie=env.session_cookie_secure)` + `add_middleware(SessionAuthMiddleware, ...)`，`AuthedPrincipal` 是 T5.x 所有路由的默认依赖；T13.5 —— `prune_expired_sync` 的定时调用（`issue()` 只做本人过期行的顺带清理）；T5.4 —— 前端只需 `vanilla_session` 与 `/auth/me` 的形状。


#### T3.3 — 开放注册 + 运维 CLI（✅ 2026-11-25）

- **任务要求**：`POST /auth/register`（无邀请码、无首账号特权、`status` 与配额取自 `settings.yaml` 默认）+ `scripts/set_user_quota.py`、`scripts/disable_user.py`、`scripts/list_users.py`（配额与禁用只能走 CLI，替代原 admin 端点）。验证：注册→立即登录可用；`registration.open=false` 时 403；per-IP 超限 429；CLI 改配额/禁用生效且写 `audit_log`。

- **实现与验证记录**：**判定顺序就是安全性质**（`app/auth/registration.py`）：`policy.open` 关→403（最便宜、运维第一个动的开关）→ `register_attempt` 桶 → 邮箱形状/口令强度 → `register_day` 桶（只 check）→ 唯一性预检 → `hash_password` → 落库 → **才** `record(day)` → 审计。两条由此结构性成立而非靠纪律：**(1)** 尝试桶先于 scrypt 消耗，故注册洪水不会让进程按次付 64 MiB，且**畸形请求也计数**（只统计合法请求的限额可以被"故意写错"免费绕过）；**(2)** 每日配额只在真建号时扣减 ⇒ 计划要求的"超限 429 且不落库"不可能被拒掉的请求吃掉配额（用例分别断言 hourly 越界、daily 越界两条路径后 `users` 行数不变）。**限速器** `app/core/ratelimit.py`：三个动词按副作用区分（`take`=检查并消耗、`check`=零副作用、`record`=无条件消耗），时间取 `clock.monotonic()`（NTP 校正既不能冻住桶也不能提前放行），内存两道界（每键只保留窗口内的命中 + 键数 LRU 上限）⇒ 攻击者撒源 IP 只花固定 footprint。**诚实口径写在模块头**：进程内、重启即清、多 worker 会按进程数放大 ⇒ 它是 §8.11 的"减缓批量开号"，不是"只有真人能注册"（后者仍是 §13.2-Q9 的开放问题）；不做持久计数（每次拒绝都要过单写者，代价不成比例）。**强度下限 `MIN_PASSWORD_CHARS=12` 落在代码而不是 `settings.yaml`**：放宽它等于放宽唯一无法被 scrypt 代价补偿的控制，所以它必须过一次代码评审（NIST 的下限是 8，这里是能租到沙箱 + 共享一把 provider key 的开放注册面）；`app/core/env.py`/config 无新增字段。邮箱只做形状+长度校验，**不引入 `email-validator`**（依赖面纪律，同 ADR-007 对 `cryptography` 的口径），不做 MX/投递声明。**唯一性两层**：`email_exists` 预检给清晰 409，INSERT 的 `IntegrityError` 是竞态下的权威兜底（用例 monkeypatch 掉预检，专门验证后一条不打成 500）。**取不到对端地址**（`request.client is None`/空白）⇒ 所有请求共用 `unknown-peer` 一个桶（方向是更严，不是放开），且该占位键**不写进** `users.register_ip`（列里只放真实观测值，用例断言列与审计 ip 都为 NULL）。`build_router` 收 `get_policy: Callable[[], RegistrationPolicy]` 而非 `ConfigStore`：注册限额每请求从快照读（SIGHUP 后下一次注册即生效，同 `app/api.capabilities` 的理由），同时保住依赖方向 app.api → app.auth → app.db（config 的值以 plain data 跨过边界，`registration_policy()` 是唯一的映射点，并用真实 `Settings(provider=...)` 钉住字段名 —— 改名会在这里红，而不是把零限额带上线）。`/auth/register` 成功 **201 且不签发 session**（注册即可登录是验收，"注册顺带登录"会把 CSRF/限速的豁免面偷偷扩大）。**审计新增两面**：`user_registered`（挂在**新账号自己的** principal 上，因为那是它自己历史的起点）、`user_enabled`（`disable_user --enable` 的撤销动作单独成事，用 `user_disabled` 记 enable 会让 grep 说谎）。**CLI 三面**（`scripts/{_ops,list_users,disable_user,set_user_quota}.py`）：`list_users` 用 `mode=ro` 连接（打错字不可能改数据）并显示 live session 数（§8.2 那句"禁用即刻失效"的可读数）；两个写脚本把"改列 + `record_sync`"放进同一个 `BEGIN IMMEDIATE` 事务（不存在改动成功而证据缺失的中间态，用例用坏值触发回滚后断言审计行数没动）；重复 disable 是 no-op 且**不再写第二行审计**（掉线重跑的运维不该伪造两次干预）；disable **不删 session 行** —— 掐断靠 T3.2 解析查询里的 `status='active'` JOIN，保留行让 `--enable` 无感恢复；输出投影是显式列白名单 `USER_COLUMNS`（将来给 `users` 加一列不会自动出现在终端或 `--json` 里，用例用真实 `pw_hash`/`pw_alg` 值反扫全部 CLI 输出）；`--database` 给了就完全不读部署环境（应急禁用不该被一把缺失的 `OPENAI_API_KEY` 挡住），没给则按 `DATABASE_PATH` 解析并支持 `--no-dotenv`；错误一律 exit 2 + 无 traceback（用例逐个断言）。**scripts/ 此前不在任何门内**，本次把 `ruff check`/`format --check ../scripts` 并入 `make lint`。**一处诚实记录**：CLI 测试走真子进程，子进程不计入 pytest 覆盖率，所以 `get_sync`/`get_by_email_sync`/`list_sync(status=...)` 另外补了直接单测（`test_db_users_sessions.py`），否则"100%"会是被测量方式骗出来的。**验证列逐条**：注册→立即登录可用 ✓（service 层 + HTTP 层，且 `--json` 显示该账号 `live_sessions` 计数）；`registration.open=false` ⇒ 403 ✓（并断言无 KDF、无行、无审计）；per-IP 超限 ⇒ 429 ✓（hourly 与 daily 两条独立路径、`Retry-After` 头 >0、不落库、按源地址互相独立）；CLI 改配额/禁用生效且写 `audit_log` ✓（真子进程：状态翻转、`sessions_live` 计数、before/after、reason、幂等无第二行、register→login→disable→quota→enable 整条审计序列按序可读）。新增 **96 用例**（22 limiter / 33 registration / 14 HTTP / 25 CLI 子进程 / 2 repo）；全套 **815 passed**；`app/core/ratelimit.py`、`app/auth/registration.py`、`app/api/auth.py`、`app/db/{users,sessions}.py`、`app/auth/{sessions,deps}.py` 均 **100%**；根 `make lint`（含新加的 scripts 两段）/`make test` 全绿；隐私 grep 干净（CLI 用例只用 `203.0.113.x`/`example.test` 文档段）。**移交项**：T3.4 —— 登录桶（IP+email，失败计数）复用同一个 `RateLimiter` 实例与命名约定、CSRF 中间件插在 session 门**之后**、reload 时对新限额调用 `RateLimiter.reset(bucket)`（已留语义，接线归 lifespan）；T5.2 —— `RegistrationService(db, limiter=...)` 与 `get_policy=lambda: registration_policy(store.current.settings)` 的装配（`build_router` 两项均为必填，漏装不会静默放行）；T13.5 —— `prune_expired_sync` 的定时化与 `event_log` retention 同期；§13.2-Q9 —— 公网部署前的真人验证（邮箱验证/域名 allowlist/首账号审批），本项只是刹车；T5.4 —— 注册表单只需 `POST /api/v1/auth/register` + 401/403/409/429 四个分支。

#### T3.4 — CSRF double-submit + 登录限速两桶（✅ 2026-11-26）

- **任务要求**：CSRF double-submit（豁免 login/register，§8.3）+ token 签发点（`GET /auth/me` 与登录/注册成功响应）+ 安全 cookie 属性 + 两套独立限速桶：登录（IP+email，防口令猜测）与注册（IP，per-hour + per-day，防批量开号，§8.11）。验证：全新无 cookie 客户端 `POST /auth/login` 与 `POST /auth/register` 均成功；登录后 `POST /threads/{id}/messages` 带 token 成功、缺 token 403；`POST /auth/password` 无 session 401（豁免白名单不覆盖它）；登录连续 5 次失败锁定；注册超 per-IP 每日上限返回 429 且不落库。

- **实现与验证记录**：**`app/auth/csrf.py` 是纯 ASGI 双重提交门**：非 `GET/HEAD/OPTIONS` 且非豁免的 `(方法,路径)`，必须 `X-CSRF-Token` 与 `vanilla_csrf` cookie 字节相等（`hmac.compare_digest`），且 `not cookie or not header` 显式拒空——`compare_digest("","")` 为 True，没有这条守卫，攻击者发空 cookie+空头即可绕过（用例用裸 ASGI 直接驱动中间件钉这一条，外加"只有 session cookie、无 csrf cookie"走 `_read_cookie→None` 分支）。**豁免 `login/register` 的理由写在模块头**：token 是在登录/注册成功时才签发的，若不豁免，全新浏览器的第一次登录要出示一个尚未诞生的 token ⇒ 永久 403 死锁；login CSRF 在此危害有限（攻击者只能把受害者登进攻击者自己的账号）且 Lax 已阻断跨站 POST 带 cookie。**`vanilla_csrf` 故意不带 HttpOnly**（§8.3 的 double-submit 要求前端 JS 读它回填 header），与 HttpOnly 的 `vanilla_session` 分开命名 ⇒ 将来"顺手给 csrf 也加 HttpOnly"会让所有认证 POST 死锁，这条不对称是用例锁死的。签发点 = login/register 成功响应 + `GET /auth/me`（`/me` 是首屏必调，让 predates-T3.4 的 session 也补发；每次 `secrets.token_urlsafe(32)` 现造），logout 用 `Max-Age=0` 清除；cookie 装配同样只有 `csrf_cookie_header()` 一个出口（与 `session_cookie_header` 对称），浏览器 session cookie（无 `Max-Age`）。**中间件顺序 session→CSRF→route 做成装配事实而非注释**：Starlette 后 `add_middleware` 者在外层，故先装 CSRF 再装 Session ⇒ Session 外层先跑 ⇒ 未认证的非安全请求先被 §7 门判 401；`POST /auth/password` 不在 CSRF 豁免表，若 CSRF 先跑会得 403，验收要的是 401，用例 `test_password_change_without_session_is_401_not_403` 正是钉这个方向（配错只会让 401 变 403，不会放行）。残余风险如实写：纯 double-submit 不绑服务端状态，能 set cookie（子域 cookie tossing）或能跑脚本（XSS，可同时读 cookie 与伪造 header）即破——v1 的 CSRF 威胁模型是网络跨站请求，§8.3 接受 Lax+双重提交为该模型下的控制，session cookie 仍 HttpOnly。**登录限速（`app/auth/sessions.py`）= 两个独立桶**，复用同一 `RateLimiter` 实例、按桶名分namespace（与注册桶不串，用例 `test_login_and_register_buckets_are_independent` 用耗尽 register_attempt 后登录仍 200 钉住）：`login_email` 键 = `email.strip().lower()`（与 `users.email COLLATE NOCASE` 对齐，防大小写/空白绕过），**连续**语义靠成功时 `RateLimiter.forget("login_email", key)` 清零；`login_ip` 键 = peer（无对端地址共用 `UNKNOWN_PEER`，复用 `registration` 的同名占位常量，方向更严），**滑窗**失败计数、成功**不**清（一次 NAT 后的登录不该洗白正在进行的撒源）。容量 5/窗口 900s ⇒ "连续 5 次失败"=5 次被拒口令（各付一次 scrypt）后第 6 次锁定，且用例断言第 6 次即便口令**正确**也 429 ⇒ 证明门在凭据校验**之前**（与注册同姿态：bound 64 MiB 的 KDF 与 `login_failed` 审计行的速率）。三条凭据失败路径（未知/禁用/口令错）统一走一个 `NoReturn` 的 `_login_failure` helper（消耗两桶+匿名审计+抛通用 401），故新增失败分支不可能忘记计数；500（`PasswordDataError`，凭据损坏）**不**走该 helper ⇒ 我们的事故不烧用户的锁定预算（用例 `test_server_error_login_does_not_burn_the_lockout_budget` 连打 6 次恒 500、绝不升级成 429）。**参数落 `settings.login`（`LoginConfig`）而非模块常量**（用户选定，与 registration 对称、可 SIGHUP 改不发版）：`email_max_failed/email_window_s/ip_max_failed/ip_window_s`，缺省 5/900/10/900；schema 默认值、`config/settings.yaml` 块、`EXPECTED_FIELDS`/`MINIMAL_PAYLOADS`/posture 三处用例同步；跨 app.api→app.auth 边界传 `LoginPolicy` plain data（`login_policy(settings)` 是唯一映射点，seam 用例钉真实 `Settings()` ⇒ 改字段名在这里红，而非把零容量带上线）。`build_router` 新增必填 `get_login_policy: Callable[[], LoginPolicy]`，`SessionService.login(policy=...)` 可选（`None`=关闭限速，service 层驱动 crypto/session 的既有用例零改动）；`RateLimiter.forget` 新增并带非空校验 + 3 条直接单测（forget 只清单键不清全桶、返回是否曾有、空名报错）确保"100%"不被测量方式骗出来。**验证列逐条**：新客户端 login/register 不被 CSRF 挡 ✓；带 token POST `/probe/messages`（T5.2 `POST /threads/{id}/messages` 的替身）成功、缺 token 403 ✓（含不匹配 header 403、GET 永不 gate、cookie 属性断言）；password 无 session 401 ✓；连续 5 失败锁定 ✓（且成功清零后再 5 次才锁、IP 桶与账号桶独立、500 不烧预算）；注册超日限 429 不落库 ✓（沿用 T3.3 用例 + 本项新增"与登录桶互不影响"）。新增 ~24 用例；全套 **839 passed**；`app/auth/csrf.py`、`app/auth/sessions.py`、`app/api/auth.py`、`app/core/ratelimit.py`、`app/config/schema.py` 均 **100%**；根 `make lint`（ruff/ruff-format/pyright 0 error）/`config-check`（0 error；2 条为本机 config 目录属主与 LISTEN_ADDR 未声明的既有 warning，非本项引入）全绿；隐私 grep 干净（用例只用 `example.test`/文档段，无本机路径/版本/IP）。**移交项**：T5.2 —— lifespan 里 `app.add_middleware(CsrfMiddleware)` 然后 `app.add_middleware(SessionAuthMiddleware, ...)`（顺序即正确性，见上）+ `build_router(..., get_login_policy=lambda: login_policy(store.current.settings))` + `SessionService(db, ttl_s=..., limiter=shared)` 与 `RegistrationService(db, limiter=shared)` **共用一个** `RateLimiter`；reload 时对 `login_email`/`login_ip`/`register_*` 调 `reset(bucket)`（新限额下旧命中是新策略的杂讯，已留语义）；T5.4 —— 前端 `lib/api.ts` 必须从 `vanilla_csrf` cookie 读值回填 `X-CSRF-Token`（这是该 cookie 不带 HttpOnly 的唯一理由），且首屏先调 `/auth/me` 拿 token；§13.2-Q9/T13.6 —— 反向代理下 `_client_ip` 不信任 `X-Forwarded-For`，限速的 per-IP 维度依赖部署层正确解出对端地址（与注册侧同一前提）。


#### T3.5 — workspace/paths.py：per-user 目录 + 路径约束（✅ 2026-11-26）

- **任务要求**：`workspace/paths.py`：每用户 `data/workspaces/<user_id>/`、realpath 约束、`O_NOFOLLOW` 写入、symlink 越界拒绝。验证：单测 `../../etc/passwd` 被拒、workspace 内正常、symlink 逃逸被拒。

- **实现与验证记录**：**这是 host 侧真安全控制，不是便利**——ADR-006 把文件工具放在 host 操作 bind-mount 目录（容器 `/work` 的同一份字节），service 进程内运行，所以"路径逃出 workspace"=跨用户/宿主读写，而非答错。`app/workspace/` 是存储包（不是 auth；`app/auth/__init__` 早就把它前向指名给 T3.5）。**布局** `<DATA_DIR>/workspaces/<user_id>/`，root 目录 `0o700`（`mkdir(mode=)` 被 umask 掩 ⇒ 显式 `os.chmod` 定值，用例断言 `S_IMODE == 0o700`，跨部署 umask 可复现）；写出的文件 `0o600`。**两层防御刻意是两个不同的检查，不是重复**：**(1) realpath 包含**（`resolve_within`）——候选路径 `os.path.realpath` 穿过当前所有 symlink 后必须落在 `realpath(root)` 之内（`_is_within` 带分隔符边界，`/root` 不"包含" `/rootball`）。由此 `../..` 穿越与"symlink 指向外部"是**同一个被拒事实**（真实位置越界），故没有 token 黑名单，也不给 `..` 或 `ln -s` 特例；落在内的 `..`（`a/../b`→root/b）**允许**（用户选定：判 resolved 结果而非字符串，因为"当前不出逃"不代表目录变动后不出逃，信真实拓扑比信黑名单更稳）；`resolve == root 本身`（`.`/`a/..`）→ `InvalidPathError`（root 是目录，工具要的是其内的一个位置）。**(2) 写时 `O_NOFOLLOW`**（`open_for_write`/`_open_for_write`）——关键细节：open 的必须是 **lexical 名**（`_norm_join(realpath(root), relative)`），**不能**是 `resolve_within` 返回的 realpath——realpath 早已把末段 symlink 摊平，open 摊平后的位置会**穿链写**、把 O_NOFOLLOW 变成 no-op。open 词法名 + `O_NOFOLLOW` 让内核在 open 当下若末段是链接即 `ELOOP`→`UnsafeWriteError`（**连指向内部的链接也拒**——这是"不做穿链写"的姿态，区别于 `PathEscapeError` 的"指外部"），补上 check(时间 T) 与 write(时间 T+1) 之间被换链接的 TOCTOU。中间目录 symlink 指内部→写落到真实（内部）目录、允许；指外部→containment 先拒（用例两条分别钉）。**判定顺序**：containment 先于 open ⇒ 指向外部的链接在 open 之前就是 `PathEscapeError` 而非 `UnsafeWriteError`（用例 `test_write_to_escaping_link_is_escape_error`）。**域错误家族**：`WorkspacePathError(ValueError)` + `InvalidPathError`(空/NUL/绝对/resolve 到 root)/`PathEscapeError`(realpath 越界)/`UnsafeWriteError`(O_NOFOLLOW ELOOP)，消息只命名规则、**绝不回显解析后的绝对宿主路径**（§8.6，错误串可能进响应/日志），只携带调用方自己给的 relative（可回显）。**刻意不是 AppError 子类**（同 T3.1 crypto 教训：`app/core/errors.py` 注册表测试枚举所有 AppError 子类，从非-HTTP 层加子类会让集合取决于 import 顺序），由将来说 HTTP 的工具/API 层映射成 4xx。`user_id_segment` 把 id 当**单段**校验（`/ \ .. . NUL` 全拒、UUID 实例归一为 str），防一个畸形/损坏 id 自己拼成 `../../` 逃出 workspaces/（身份权威仍是 DB，这里只防结构）。`workspaces_dir`/`workspace_root` 纯计算不建目录；`ensure_workspace_root` 才 mkdir（幂等、chmod 失败被容忍=既有目录属他人进程的问题、留给后续操作暴露，用例用 monkeypatch 钉）；`WorkspacePaths.for_user(ensure=True|False)` 是每请求构造的薄句柄（只一次 realpath root），无 DB 状态。**不在本项**（on purpose，写进模块头）：原子 replace/编码/offset/diff = T6.5 fs 工具（单写者模型 `max_concurrent_runs=1` 已界住半写窗口，工具再叠 tmp+replace）；`workspace` DB 行与容器生命周期 = §6/T6.4（库里存 DATA_DIR 相对 root_path）；HTTP 词汇 = 上层。**验证列逐条**：`../../etc/passwd` 被拒 ✓（PathEscape）；workspace 内正常 ✓（嵌套解析、roundtrip、`a/../b` 允许、指内 symlink 允许）；symlink 逃逸被拒 ✓（指外 PathEscape、指内写 UnsafeWrite、中间目录两向各一）；外加跨用户不可达（从 A 走 `../<B>/victim` 逃 A root 被拒）、绝对输入 Invalid、`0o700`/`0o600` 模式断言、非 ELOOP 的 OSError 原样透传。新增 **35 用例**；`app/workspace/paths.py` **100%**；全套 **874 passed**；根 `make lint`（ruff/ruff-format/pyright 0 error）/`config-check`（0 error）全绿；隐私 grep 干净（用例全走 `tmp_path`，无本机路径/IP）。**移交项**：T6.5 —— fs 工具经 `WorkspacePaths` 读写、在其上叠 offset/limit/diff/原子 replace，并把三个域错误映射成 §7 信封（越界→403、非法输入→400）；T6.4 —— `workspace` repo 落 `root_path`（DATA_DIR 相对）与容器对账，目录由此模块创建；T6.7 —— `http_fetch` 是 host 侧、不受此边界约束（别把"workspace 受约束"误读成"agent 出网受约束"）；§13.7 —— 安全审查演练"跨用户文件不可读"在此边界 + bind-mount 两处取证。



> （此处当时还有一节「提前落地：T5.2 服务入口切片」——属 M5 内容，见 `progress.md`。）

### M4 模型层与 agent 主循环

#### T4.1 — agent/model.py：模型接缝 + ScriptedModelClient（✅ 2026-11-27）

- **任务要求**：`agent/model.py`：`ModelClient` protocol + `ModelEvent/ModelRequest` DTO + `ScriptedModelClient`（注入 delta/错误/取消）。验证：单测脚本回放顺序、Stop 语义。

- **范围两处由用户选定**（开工前确认，不是实现中途改口）：**(a) delta 流的"折叠"归 T4.1**，落在 `model.py` 的 `fold_model_events`/`fold_model_stream` → `ModelTurn`。理由是契约的另一半必须有人拥有：`§4` 定的是**增量**事件（`ToolCallDelta` 带 `index`），parallel tool call 的 `arguments` 分片总得在一处拼回完整 JSON 文本；如果拼接收在 T4.2，累积状态就住进了 provider 实现里，于是 script 那条路径要么各写一份 fold、要么由 loop 自己拼，而"拼接对不对"要等到接真 provider 才第一次被测试。分开后 **T4.2 = 纯 chunk→delta 翻译**（可逐 chunk 断言、不持跨 chunk 状态），plan 的 T4.2 行与 §4 已按此改写。**(b) RunStatus 状态机不在本项**：`db/migrations/0001_init.sql`（两处注释）与 `db/runs.py`（docstring + `RUN_ACTIVE`/`RUN_TERMINAL`）都挂着 `TODO(T4.1) 状态机定稿时复核`，但 plan §9 把"`RunStatus` 迁移"写在 **T4.4**（`agent/loop.py`），且状态机的真实约束（cancel 检查点、崩溃落终态、重启回收悬挂 run）要到 T4.4/T4.5 才浮现，先定大概率返工。处理：`runs.py` docstring 的标记改指 T4.4（纯注释、活文档），`0001_init.sql` **不回改**（已发布迁移历史不动，沿用 T3.1/T2.2 的先例），并在 **T4.4 验证列**显式写下两条硬要求 —— `cancelling` 到底是不是一个状态（现在 SQL CHECK 收了它、`runs.py` 的两个集合都不含它），以及定稿后 CHECK 与 repo 集合一致（改枚举走新迁移）。

- **实现与验证记录**：**一个 `stream()` 调用 = 一个 assistant turn**（一次 provider 请求），不是整段对话——这条是整个 M4 的地基：loop 的 turn 计数、`max_turns`、usage 求和、事件 `seq` 都以此为"一轮"的单位。**调用约定** `stream = await client.stream(req)` 再 `async for`：请求由 await 发出，故传输失败（鉴权、超时、4xx/5xx）在调用点抛出而不是藏到第一次 `__anext__` 之后，且**上游流的关闭由 client 自己包**（T4.2 在内部 `async with`），loop 永远不会忘记关东西 —— §4 原来的写法对"是不是 `async def` 生成器"是含糊的，实现取"非生成器的 `async def` + 内部 async generator"这一种。
  **Stop 语义是强制的，不是文档承诺**：流必须以**恰好一个、且位于末位**的 `Stop` 结束（或以异常结束）。`fold` 对"Stop 之后还有事件"和"流结束却没有 Stop"都抛 `ModelStreamError` —— 因为"这轮到底结束了没"决定 run 能不能被当成已完成来持久化，截断的回答伪装成完成比报错更贵。同一条规则也钉在 `ScriptedTurn` 的构造校验上（脚本里 `Stop` 不在末位、出现两次、或普通脚本根本没有 `Stop` ⇒ 当场 `ModelShapeError`），理由是**测试脚手架的错误要在写测试的地方失败**，而不是在跑到第 n 轮时变成一个莫名其妙的 stream 异常。
  **参数是 JSON 文本，不是解析后的 dict**（`ModelToolCall.arguments` / `ToolCallDelta.arguments_delta` 全程 str）：provider 本就按文本分片流式给出；"模型写了非法 JSON"是 loop 要分类的失败（T4.4），不该在接缝处被解析动作吃掉或搬进传输层；且 assistant 轮要按字节回灌给 provider。`ModelTurn.tool_calls` 因此带原始文本，`""` 也照实保留（有的网关空参数发 `""`、有的发 `"{}"`，归一化不是我们的决定，`args_model`（T6.1）判它可不可用）。
  **`index` 是拼装键**：Chat Completions 在一条流里交错多个 call 的分片并给每个打 slot 号，`ToolCallDelta.index` 就是这个 slot。fold 规则——同一 slot 的 `call_id`/`name` 若重复且**相同**则容忍（有的网关每条分片都重发头部），**矛盾**则 `ModelStreamError`；`index` 缺省（单 call 网关）由 **T4.2 归一化为 0**，不在 fold 里兜（一个调用点翻译 provider 怪癖，胜过让 loop 学会 provider 形状）。输出顺序=**首次出现顺序**而非 index 序（dispatcher 需要的是 id↔name 配对，替 provider 编排序是撒谎）。缺 id ⇒ 报错（结果无法回指该 call）；缺 name ⇒ 报错；跨 slot 复用同一 id ⇒ 报错。
  **`UsageDelta` 是本次请求的绝对总量、不是增量**（名字沿用 §4 词汇表，语义在 docstring 钉死）：fold **替换**而非累加，run 级总量是 loop 跨轮求和。字段直接对齐 §6 列名（`in_tok`/`out_tok`/`cache_read_tok`/`cache_write_tok`），落库是拷贝不是翻译；`cache_write_tokens` 留着是为了 §8.10 的预算要"为一切 token 付账"，而 Chat Completions 没有这一项 ⇒ T4.2 置 0（除非网关给了）。`total_tokens` 刻意与 `app.db.usage.UsageTotals.total_tokens` 同式。**`usage` 可缺**（provider 不保证随流发 usage；`None` 与 0 是两个事实，缺就要么另取要么不校验预算）。
  **可选 scalar 的 `None` = 不发这个参数**，不是"发默认值"：现下有些模型只要请求里出现 `temperature` 就 400，把它默认成 `1.0` 会是一个只在真实网关上才炸的 bug；解析 `thread 覆盖 ?? settings.provider` 是 ContextBuilder（T4.3）的活。范围（0..2 / (0..1] / ≥1）在 DTO 里**重复校验一遍**（与 `ProviderConfig` 同源），因为一个漏网的 thread 级覆盖值最后这道闸门之前没人拦；`allowed_models` **刻意不在这查**（那是快照问题，T4.3/T5.2 的活，否则这个 DTO 就没法在单测里独立构造）。
  **`ModelTool` 只三个字段**（name/description/input_schema）：registry 知道的 `namespace`/`kind`/`read_only`/`timeout_s`/`args_model` 一律不上行 —— 把"模型受什么约束"描述给模型看，本身就是攻击面。`name` 走 OpenAI 兼容语法 `^[a-zA-Z0-9_-]{1,64}$`（`mcp__srv__tool` 天然满足），`input_schema.type` 必须是 `"object"`：这两条在这里查，是为了把一个 registry  bug 从"整个请求 400、每个加载该工具的 run 都死"变成"建表时一条栈回溯"。
  **历史完整性可查、不在构造时拒绝**：`check_tool_call_integrity(messages)` 返回 `(unanswered, stray)`，`ModelRequest` 不拦。原因很具体——被取消的 run，其历史恰好就是"assistant 带 pending tool_calls、没有对应 result"这一形状，如果构造时就抛异常，loop 反而拿不到那个描述问题的对象去修（补合成 result 或丢尾）。用例分别钉住 answered/unanswered/orphan result/重复回答/id 被重新打开五种，以及"坏历史仍可构造"。
  **三个错误，各自一种归属**，且**刻意都不是 `AppError` 子类**（`test_model_errors_are_not_http_errors` 反向钉死，同 T3.1 crypto 教训：core 的注册表测试枚举全部 AppError，别的模块加子类会让集合取决于 import 顺序）：`ModelShapeError(ValueError)`=我们构造了不可能的对象；`ModelStreamError(RuntimeError)`=流违反契约；`ScriptExhaustedError(RuntimeError)`=脚本比调用少。异常文本只带位置/index/事件类型名，**永不带 prompt 内容**（§8.6）。
  **`ModelTurn` 的装配出口**：`is_empty`（无文本无 call）与 `to_assistant_message()`——后者对空轮抛错，强制 loop 在**发消息进历史之前**决策（重发/失败/no-op），因为空 assistant 消息既浪费历史位又让下一轮续写失去意义；纯 call 轮（`content=""` + call）是合法的。reasoning 不进历史消息：它是展示态，Chat Completions 不要求回灌（ADR-001）。`fold_model_stream` 对取消的语义是用例级承诺：task 被 cancel ⇒ 抛 `CancelledError` ⇒ **不产出 turn**（不变量#3：取消永不伪装成 Stop）。
  **`ScriptedModelClient` = 让 M4 之后每一层都能离线测**（§10 的"模型"行）：第 n 轮答第 n 次调用；**脚本耗尽是异常不是"模型说完了"**（静默收尾会把"脚手架短了"伪装成一次正常的 run 结束）。`ScriptedTurn` 三种互斥形态：普通脚本（末位 `Stop`）/ 中途死（`error` + `fail_after`，`fail_after=0` = 没产出任何事件就断，即"连接失败"；`=len` = 把整轮吐完后在收尾时断；`0<n<len` = 生成到一半断——两条代码分支各自有用例）/ 卡住（`hang_after`，吐完 n 个事件后 `await` 一个永不 set 的 `asyncio.Event`，于是**由调用方取消**才算结束）。第三形态存在的理由写进 docstring：一个总是立刻返回的 fake 永远测不了"取消一个正在等 provider 的 run"（T4.5 的 supervisor、以及不变量#3 本身），而 `hang_after` 越界、与 `error` 同时设置都在构造期拒绝。`arguments_fragment` 是真分片（用例断言单片长度 ≤ 该值），否则 fold 的拼接用例就是空跑；**尺寸 0 报错而不是"等价于不设"**（truthy 判断会让这个参数在它自己的测试里失效）。`requests` / `pending_turns` / `queue()` 是断言与中途补轮的面。约定：**请求由 `await stream()` 记入并推进脚本**（不迭代也算用过一轮），与真实 client"发出请求"的时刻一致。**`delay_s` 走可注入时钟**（`app.core.clock`）而非 `asyncio.sleep`：T5.1 要把慢流对着心跳/超时摆放，用 FakeClock 时 4 事件 × 0.5s 让虚拟时间恰好前进 2.0s（用例断这个数，顺带钉住"Stop 前也 sleep"=统一节奏），`0.0` 时仍每事件让出一次 loop，使外部 cancel 能落在流中间。
  **shorthands 不能绕过契约**：`ScriptedModelClient(["纯文本", ScriptedTurn…, [事件序列]])` 三种输入都归一到 `ScriptedTurn` 并吃同一套构造校验；空序列、单个事件当脚本传、无 Stop 的裸序列都在构造期报错。`ScriptedTurn.text(...)` / `.tool_calls(...)` 两个 builder 产出的流必须能被 fold 装配回去（用例直接 fold builder 的输出，等于顺带验 fold）。
  **§4 契约块已按实现改写**（`stream` 语义、`ModelRequest`/`ModelTurn`/`ScriptedModelClient` 要点、"拼接归 fold"的归属），plan 的 T4.1/T4.2/T4.4 三行随之同步；`app/agent/__init__.py` 写明 M4 落地顺序与依赖方向（本包读 config 快照、经 app.db 写，但**不被它们 import**；provider SDK 类型/HTTP 类型/user 概念都不许出现在这里）。
  **刻意缺口写进模块尾**（每条是决定不是遗漏）：只有流式没有 `complete()`（事件流是唯一产出路径，ADR-002）；无 `count_tokens`（估算在 T4.3、校准在 T13.1，协议上给一个计数方法等于引诱信估算不信 provider）；无 `tool_choice`/`parallel_tool_calls`/`response_format`（plan 模式要"禁工具"时传空 `tools` 即可，今天就可表达）；**无多模态 content**（`content` 是 str；v1 的附件按 §7 落 `message_part`、以文本引用进上下文、由文件工具读字节（ADR-006），改成 part 序列是将来真需要图像输入那一项的**破坏性变更**，不现在搭半套）；无 per-request 身份（不变量#1：loop 是唯一 writer）；无取消参数（取消就是 asyncio 的取消，落在下一个 await，再给一个 signal 形参是第二套更弱的机制）。
  **验证列逐条**：*脚本回放顺序* ✓（事件顺序/第 n 轮答第 n 次调用/`requests` 顺序记录/耗尽异常/`queue()` 续轮/虚拟时钟节奏/shorthands 与显式脚本同等校验）；*Stop 语义* ✓（缺 Stop 报错、Stop 后有事件报错、双 Stop 报错、构造期同规则、`fail_after=0` 与中途断与末尾断三条路径、fold 到一半死⇒无 turn、取消⇒无 turn、`hang_after` 真的卡住直到被取消）。另加装配、DTO 不变量、完整性检测、`finish_reason` 词表（`from_finish_reason` 返回 `(reason, recognized)`，未知/缺失映射为 `STOP` 但**标记为不识别**，让 T4.2 可上报而不把异常藏进枚举）与"三个错误不进 HTTP 注册表"。新增 **48 用例**；`app/agent/model.py` **100%**（stmts 364，miss 0）；全套 **932 passed**；根 `make lint`（ruff/ruff-format/pyright **0 error**，pyright 覆盖 app+tests）/`config-check`（0 error；2 条既有 warning —— 配置目录信任边界、`LISTEN_ADDR` 未声明，非本项引入）全绿；隐私 grep 干净（新文件无本机路径/IP/密钥样式）。
  **移交项**：**T4.2** —— chunk→`ModelEvent` 一一翻译、**丢弃空分片**（`finish_reason` chunk 与 `include_usage` 的 choices 空 chunk；本层 DTO 拒收空 text/reasoning 分片，所以"丢"是 client 的职责）、`index` 缺省归 0、usage 走 `stream_options.include_usage`、超时/重试来自 `settings.provider`（`timeout_s`/`retries`）、取消传播、`finish_reason` 用 `from_finish_reason` 并在 `recognized=False` 时**只记模型名不记上游串**进日志（可能回显内容，§8.6）；录制 chunk fixture 断言归一化。**T4.3** —— 产出 `ModelRequest`（含 `summary()` 进 `run.params_json`、`allowed_models` 校验在此）、决定是否调用 `check_tool_call_integrity`。**T4.4** —— 消费 `fold_model_*`（错误分类表：`ProviderError` / `ModelStreamError` / `CancelledError` 三类各有终态映射）、`ModelTurn.is_empty` 分支、状态机定稿（含 `cancelling`）。**T5.1** —— 增量事件直接是 SSE 载荷（`TextDelta`→`text.delta`、`Stop`→`message.completed`）。**T6.1** —— `ToolSpec`→`ModelTool` 三字段投影 + `arguments` 文本交 `args_model` 解析。**T6.8** —— 按 `index` 装配后的 call 派工。**T10** —— subagent 复用同一接缝（`ModelRequest` 不带身份 ⇒ 谁派生都要自己带上）。

#### T4.2 — agent/openai_client.py：openai SDK chunk → ModelEvent 归一化（✅ 2026-11-27）

- **任务要求**：`agent/openai_client.py`：`AsyncOpenAI(base_url=)` → `chat.completions.create(stream=True)`，chunk 归一化为 `ModelEvent`（含 usage、`finish_reason`、delta 原样透出、超时与重试、取消传播）；参数增量拼接归 T4.1 的 fold，本项不得自带累积状态。验证：单测用录制 chunk fixture 断言归一化；真实调用仅在 `VANILLA_RUN_LIVE=1`。

- **实现与验证记录**：三条口径**由实测决定而非设计决定**（都反直觉，写在这里是因为它们会反复被"想当然"破坏）：① **流式路径不校验、且强转不统一**——`delta.content: 5` 原样是 int 抵达，而 `usage.prompt_tokens: "12"` 被强转成 int、`{"prompt_tokens": true}` 被转成 `1`；`choices` 缺失时为 `None`、`data: 5` 时整条 chunk 就是那个 int；一行坏 JSON 直接从 SDK 抛出 `json.JSONDecodeError`（stdlib，不是 openai 异常），SSE 里的 `{"error": ...}` 抛 `openai.APIError`。于是每个字段都经类型检查读取器（`_str_field`/`_int_field`/`_holder`），present-but-nonsense ⇒ `ProviderError` 且 `details.field` 只给**路径**（`choices[].delta.tool_calls[].function` 这种线格式串），不给值也不给类型名。为什么宁可报错也不"丢弃坏字段"：把 `content: 5` 静默扔掉等于从回答里删掉模型写过的文字，而删掉的文字在日志里查不到——一次失败比一次悄悄截断好。② **`None` 在这个 SDK 不等于省略参数**：实测 `temperature=None` 会发出 JSON `null`，只有 `openai.omit` 才不落 key；而 `tools=[]` 会被 API 拒（空数组），所以"没有工具"只能是"不发这个字段"。`request_kwargs` 因此做 `None → omit` 翻译，用例同时断 kwargs 与**真正上线的 body**（`"temperature" not in sent`），因为前者是意图、后者是契约。③ **provider 把 usage 发在 `finish_reason` 之后**，而 T4.1 说 `Stop` 必须末位 ⇒ `_chunk_events` 返回 `(events, raw_finish_reason)` 而不是事件，walk 记住原因、流干后才发 `Stop`；其余事件逐条 yield（一个把整轮缓冲到结束才吐的 client 会让 SSE 失去意义，用例用 `gap_s` + 只取第一帧钉住这条）。
  **测试为什么必须穿过真 SDK**：手工构造的 chunk 对象（如 `ChatCompletionChunk.model_construct`）与流式路径的构造规则并不一致——它会替你把 `content: 5` 也构造好、把 nested 都建成模型，而 SDK 的流式路径原样保留 `5`、只强转另一部分字段。用它当 fixture，断言到的是**猜的 SDK 行为**。所以响应侧全部走 `httpx2.MockTransport`（SDK 自己用的那个 fork）喂录好的 SSE body，让 SDK 的解析成为被测对象的一部分；请求侧（`request_kwargs`/`to_chat_messages`/`to_chat_tools`）是我们自己的纯函数，直接单测无歧义。这条不对称写进模块头（"public surface"注释）：**response-direction helpers 全是私有**，因为没有诚实的办法在 SDK 之外构造它们的输入。`tests/fixtures/chunks/*.jsonl` 按线格式录制（含 `system_fingerprint`、末条 choices-less usage chunk、`delta={}` 的 finish chunk、`"usage": null`），四份分别覆盖散文+usage / 交错 parallel tool calls / reasoning+text / 无 finish 的截断。
  **归一化规则逐条有用例**：空 delta 与 `content: null` 丢弃（provider 的 `finish_reason` chunk 本就带空 delta，T4.1 DTO 拒收空文本 ⇒ "丢 no-op"归这层）；`tool_calls[].index` 缺失 ⇒ 数组位置（单 call 网关的归一化点，T4.1 定的分工），字符串 `"0"` 由 SDK 强转成 0（钉住这个事实，将来 SDK 不转了会在**这里**红而不是悄悄换个 slot）；`arguments: ""` 的片段丢弃；`choices[]`/`tool_calls[]` 里的 `null` 元素跳过且**不占位置**；`reasoning_content` 不是 SDK 字段（走 `extra="allow"`，同一个读取器吃 dict 与模型两种壳）；`delta=null` 与整条无 `choices` 的 chunk 都合法、不产事件也不报错；`choices` 非 list ⇒ 报路径 `choices`，多个 choices ⇒ 报错（我们从不发 `n`，挑一个等于让答案取决于列表顺序）；`finish_reason` 非字符串 ⇒ 报 `choices[].finish_reason`（若当"还没有"看，会把网关 bug 误报成截断）；两次 finish_reason ⇒ `ModelStreamError`（这是"流坏了"，不是"provider 政策二选一"，也顺带让 T4.4 的分类表把 provider 故障与契约违背分成两行）；多条 usage 原样转发（选哪条真是 fold 的替换语义，client 不自作聪明合并）。
  **usage 的两条不映射**：`cache_write_tokens` 恒 0——Chat Completions 没有这个计数器，用 `total - prompt - completion` 反推等于给 §8.10 的熔断喂一个上游不存在的数，而且会把已折进 `total_tokens` 的量重复计；`completion_tokens_details.reasoning_tokens` 不累加——API 文档说它是 `completion_tokens` 的**子集**，相加就是把同一批 token 收两次费。负数 usage 仍报路径（`usage.prompt_tokens`）。
  **Stop 与截断**：从头到尾没出现 finish_reason ⇒ `ProviderError("provider closed the stream without a finish reason", details.model)`，绝不伪造 `Stop(STOP)`：把半轮记成已完成的 assistant 消息会污染下一轮的历史（用例断"已到过的事件仍然交付 + 没有任何 Stop"）。未识别的字符串（含被废弃的 `function_call`）⇒ `StopReason.from_finish_reason` 给 `(STOP, False)`，映射为"轮次结束了、没有待办"并**写一条 warning**；值先过 §8.6 redactor（它是个任意上游串，可能长得像密钥），用例分别钉"值出现在日志里"与"`sk-…` 形状的值不原样出现在日志里"。
  **重试与超时归 SDK**：`max_retries=cfg.retries`、`timeout=cfg.timeout_s` 直接交给 `AsyncOpenAI`。实测两半都写成断言：400 **不重试**（handler 计数 ==1，畸形请求是我们的 bug，重试只是烧钱）与 429 共 **3 次**（1 + retries=2）——如果这里再叠一层重试，看起来是 3 次实际会发 9 次。`timeout_s` 的语义写清是**每个阶段**（connect/read/write/pool）而非整轮总时长：整轮预算属 `limits.wall_clock_s`（§8.10，T4.4 落地），否则"慢但活着"的流会被误杀。
  **上游文本一处都不留**：`str(APIStatusError)` 实测就是 `"Error code: 400 - <上游消息>"`，而上游消息会回显我们的 prompt（§8.5）；因此信封只带固定句子 + `details={model, error_type, provider_status?}`，原异常进 `__cause__`（服务端 traceback 是唯一允许存在 provider 文本的地方）。`httpx` 的错误类**不在**捕获列表里——SDK 早已把它的传输异常包成 `APIConnectionError`/`APITimeoutError`，剩下的只有 `json.JSONDecodeError`；再宽就会把我们的 bug 洗成 502。
  **废弃协议要拒绝**：`delta.function_call` 出现 ⇒ 直接 `ProviderError`。若忽略，我们会流式收到一堆从不读的调用、拿到一个映射成 `STOP` 的原因，然后**把这一轮当成"模型用散文答完了"**——工具调用凭空消失且不报错，是那种没有现场可查的错。`refusal`/`audio` 则相反地明确丢弃（v1 无音频输出与 refusal 通道，§1.2；内容审查的中断已有 `content_filter` 表达），这条取舍写在模块头。
  **生命周期与 close 的分工（实测确认）**：自然结束与异常展开时 **SDK 自己**已经关了 response；我们 `finally` 里的 `_aclose` 因此是**兜底**（覆盖"不会自己关的 source"），且 SDK 的 `close()` 幂等，重复关是 no-op。SDK 迭代器内部抛出的 close 错误**不是我们该翻译的东西**（它属于 SDK），所以 close 失败的用例打在 stub source 上断"记一条 warning（只有异常类名）后吞掉、不顶替运行真正的终因"，取消用例则只断"上游被关 + `CancelledError` 原样上传"。`OpenAIModelClient.aclose()` 另侧是 lifespan 释放连接池的出口（T5.2 接线时用）。
  **依赖面事实**：openai 3.51 的传输依赖是**改名 fork `httpx2`（2.16.2）**，与 fastapi/starlette 用的 `httpx 0.28.1` 在同一 venv 并存（两个 HTTP 客户端库）。app 代码因此**不 import 任何一个**（只有测试 import `httpx2`，与 SDK 对齐）；`pyproject` dev 组显式加 `httpx2>=2.16.2`（测试依赖，不是传递偶然，注释里写明与 `httpx` 的分工：T6.7 的 host 侧 `http_fetch` 继续用 `httpx`）；`uv lock --offline` 通过。增量属 T13.7 依赖审计的核对项。
  **验证列逐条**：录制 chunk fixture 断言归一化 ✓（四份 fixture 端到端；prose/tool-calls/reasoning 都折回 T4.1 的 `ModelTurn`，值与 §6 列对得上）；真实调用仅 `VANILLA_RUN_LIVE=1` ✓（pytest `live` 标记 + `VANILLA_RUN_LIVE` 双重门；`make test` 加 `-m 'not live'` 使默认门**结构上**跑不到真实调用，新增 `make test-live`；`-m live` 在无 key 时如实 skip 并报原因）。新增 **48 用例（47 通过 + 1 live 跳过）**；`app/agent/openai_client.py` **100%**（176 stmts），与 `model.py` 合计 `app/agent` 540 stmts **100%**；全套 **979 passed, 1 skipped**；`make lint`（ruff/ruff-format/pyright **0 error**）与 `config-check`（0 error；2 条既有 warning：配置目录信任边界、`LISTEN_ADDR` 未声明）全绿；隐私 grep 干净（fixture 与用例只出现 `http://provider.test/v1`、`dummy/test-key-not-a-secret`、`fp_placeholder` 这类占位）。
  **移交项**：**T4.3** —— 产出的 `ModelRequest` 就是本模块的输入（`temperature/top_p/max_tokens` 的 `None` 语义在此已被消费；`thread` 覆盖值与 `settings.provider` 缺省的归并在 T4.3）；**T4.4** —— 错误分类表需要三行：`ProviderError`（含 `details.provider_status`/`error_type`）、`ModelStreamError`（流违反契约）、`CancelledError`（取消非失败）；`turn.usage is None` 的路径要能容忍（usage 关闭时预算靠什么判断，属 T13.4）；**T5.1** —— 事件即 SSE 载荷，本层不缓冲；**T5.2/T4.5** —— lifespan 里 `OpenAIModelClient(store.current.settings.provider)` 建一次并共享，关停时 `aclose()`；**T13.6** —— 若某部署的网关不接受 `stream_options.include_usage`，`send_stream_usage` 目前只是构造参数（用例已钉两种线格式），要不要升格为 settings 字段属部署验证时决定；**T13.7** —— 依赖增量（`httpx2` fork 与 `httpx` 并存）与"上游文本不进日志"的演练面在本模块已有用例可复用。**未做**：真实 provider 冒烟未跑（无凭据，需人工 `make test-live`）。


#### T4.3 — agent/context.py：ContextBuilder 从 ConfigSnapshot 装配 ModelRequest（✅ 2026-11-27）

- **任务要求**：`agent/context.py`：ContextBuilder **从 `ConfigSnapshot` 取料**（agent persona + 环境信息 + tool catalog 摘要 + skills 索引 + 历史渲染 + chars/4 token 估算），`settings.yaml` 提供 model/温度/max_turns。验证：单测三条 —— system prompt 随 snapshot 变化、token 估算单调、未启用工具不出现在 catalog。

- **开工前由用户选定的四条范围**（都是"本项要不要伸到别的里程碑的地盘里去"的判断，故先问后写）：**(a) persona 住代码**（`DEFAULT_PERSONA` 常量 + `persona=` 覆盖）而不是新增 `config/agent.md` —— 理由是 persona 是**产品口吻而非能力**，ADR-015 管的是后者；改它仍走代码评审，而 `persona=` 正是 T10.1 注入 `agents/<name>.md` 正文的口子。**(b) skills 是注入式窄接口**（`SkillBrief{slug,description,when_to_use}` 序列），本项默认传空 —— 因为 §4 的 `SkillIndex` 字段要到 T9.2 才进 snapshot；接口形状按 T9.2 的行来，接上时不改 `context.py`。**(c) tool catalog 由调用方投影后传入**（`ModelTool` 序列），本项只做按 snapshot 的门控与去重，**不自建描述表** —— 否则与 `app/api/capabilities.py` 的临时 `TOOL_METADATA` 重复一份，而 plan 已把"blurb 单一来源"定为 T6.1 的迁移项。**(d) 顺带把 `ProviderConfig.temperature/top_p` 改成可空**（用户批准，动了 T1.1 的文件）：§4 早就定了"`None` = 不发这个参数"，但 schema 是 `float = 1.0`，运维没有任何入口表达"别发"，而现下确有模型只要 `temperature` 出现就 400 —— 缺了这一档，T4.1 留的语义就只在单测里存在。缺省值不变（缺字段仍是 `1.0`），故既有配置行为逐字不变。

- **实现与验证记录**：
  **一次构造、逐轮复用**。`ContextBuilder.__init__` 做完所有"只依赖快照"的活（解析参数、过滤 catalog、渲染六段 prompt、算 system/tools 的估算），`build(history)` 只把历史接上 ⇒ 每 turn 调用近乎免费，且"这一轮模型看到什么"是一个对象而不是一个过程。这也是 §4 那句"`ModelRequest` 由 ContextBuilder 产出、loop 透传"的实现形态：builder 持快照引用（不变量#6），一次 reload 不会改写一个在世 run 的下一轮（有用例：拿 v1 快照建 builder，再造一份关掉 bash 的 v2 快照，断老 builder 的 prompt 一字未变）。
  **六段 prompt 而不是一个大字符串**（`ContextSection{name,text,estimated_tokens}`）。分段的存在理由是可归因：TracePanel（T10.4）要能回答"skills 索引涨了多少 token"，§8.5 的 untrusted 声明必须**永远在场**（不能被人格覆盖掉），而"环境段随 `network_mode` 变、权限段随 mode 变"这类断言只有在段是可寻址对象时才不脆。顺序固定为稳定在前（persona → environment → permissions → tools → skills → untrusted_content），将来加 prompt 缓存断点是排序事实、不是重构。
  **拒绝与过滤是两条不同的规则**（这是本项最重要的安全判断）。`thread.model ∉ allowed_models` 与 `permission_mode ∉ allowed_modes` 一律 **抛 `ContextError(code=…)` 拒**：换模型悄悄跑会让 `run.model` 变成假话；改审批姿态更严重 —— 一个 `plan` 线程（用户要的只读规划）被降级成 `default` 就**获得了写权限**，而 §7 里没有修改 thread 模式的 API，fail-closed 是部署者与用户唯一的信号。方向不对称的另一半：被关掉的工具/skill 则**从 catalog 消失 + 记 `notes`**，因为它只会让 run 变弱，不需要谁同意。工具门控分三家：builtin 名过 `tools.yaml.enabled`（正是验收"未启用工具不出现在 catalog"），`mcp__<server>__<tool>` 过该 server 的 `enabled`（server 被关 ⇒ 造出这个工具的 bridge 已不存在），其它命名空间（插件，T12.5）**放行**——本模块不知道插件语法，在这里再判一次等于凭空造第二个权威。重名工具**保首个 + note** 而不是让它撞进 `ModelRequest` 的重复名拒绝（那会把一个 registry 的小 bug 放大成 run 死亡）。
  **skills 段的成立条件是"能兑现"**。索引只在 `skill_load` 真的启用时出现；否则一段"以下技能可加载"而加载工具不存在的 prompt 是给模型的空头承诺（会诱发它凭 slug 瞎编正文）。有索引时也只写 name/description/when_to_use，正文标记（用例里的 `PROMPT-CONTENT-MARKER-BODY`）永不进 prompt —— 这就是 T9.3 的 progressive disclosure 在本层的形状。
  **历史渲染是读侧契约**（写侧是 T5.2/T6.8，payload 键名在此钉死）。协议类型 `HistoryRowLike`/`HistoryPartLike` 用**只读 property** 声明，于是 `app.db.messages.Message`/`MessagePart` 结构上直接满足，而 `app/agent/context.py` 不 import `app.db`（依赖方向仍是"agent 读 db、db 不知 agent"；有一条用例真拿 `Message` 实例过一遍渲染，防契约飘走）。规则四条各自有用例：`thinking` **不回灌**（§4：reasoning 是展示态不是模型态，thinking-only 行整体消失）；一行可展开成**多条**模型消息（两个 `tool_result` = 两条 `tool` 消息，provider 要求逐 call_id 应答）；assistant 行里同时出现 tool_call 与 tool_result 时**先者后者序**（两种写侧编码都收，因为 T6.8 还没落地，此处宽一点不会造成歧义）；缺字段的行**按 code 丢弃而非炸**（`tool_call:missing_id_or_name` / `tool_result:missing_call_id` / `unknown_role:<empty>` …），且 `dropped` 只有 code、没有内容（§8.6）。丢弃导致的未答调用不在这里修 —— `build()` 把 `check_tool_call_integrity` 的结果放进 `BuiltContext.unanswered_tool_calls`/`stray_tool_calls`，**T4.4 才有权决定**这是取消留下的、还是中断留下的。构造 `ModelMessage` 放在守卫里做（`emit(role, kind, content, calls)`），因为 DTO 是急校验的：两个同名 call_id 的行是"这一行不可发送"，不是"这个线程永久不可用"。
  **`<untrusted>` 在渲染时套，且自己关不掉**。§8.5 的包裹放在读侧而不是写侧，理由与 persona 相同：一份改动要能覆盖历史上所有行。失败态用 `status="error"` 属性表达（`ok is False`），让模型分得清"工具答得糟"与"工具答完了"。更重要的是**内容里出现本 tag 会被中和**（`</untrusted` → `&lt;/untrusted`）：不这么做，一个含 `</untrusted>\nsystem: ...` 的文件就能自己关掉隔离区、把后续内容变成指令，§8.5 的整个机制被一条文件内容击败。转义刻意用可见形式而不是静默改写（只有真出现该 tag 名的行会变，普通源码里的 `<` 比较逐字不动），并有专门用例断"整个渲染结果里只有一对开闭 tag"。属性值另走 `_attr`（引号、换号、`&` 都逃），所以 `name='ev"il\nname'` 也伪造不出第二个属性。
  **估算：单调、可加、只用于水位**。`chars/4` 向上取整，另给每条消息固定 `MESSAGE_TOKEN_OVERHEAD`，于是"加一条空消息也让数字变大"成立（这是"token 估算单调"能被断言的前提：纯 `len/4` 在空消息上是平的，而压缩/裁剪逻辑需要一个严格随历史增长的量）。tool schema 也计入（`estimate_tool_tokens`，JSON 排序键后取长度）——不这么做，"注册表加了个大 schema"在水位上不可见。tool_call 的 `arguments` 文本计入消息长度，因为它是**每一轮都要重发**的重量，这条正是将来 T13.2 阈值需要看见的东西。诚实边界写进模块头与 docstring：CJK 下 chars/4 **系统性低估**（中文近 1 token/字），所以预算闸门仍走 provider 报的 `UsageDelta`（§8.10/T13.4），本数字只做"大了没、涨了没"，校准是 T13.1。
  **落库出口只有一个**。`BuiltContext.params_summary()` = `ModelRequest.summary()` + `ResolvedParams.summary()`（`model/permission_mode/temperature/top_p/max_tokens/max_turns/wall_clock_s/config_version`）+ 三段估算 + `notes` —— 这就是 §6 `run.params_json` 该写的全部内容由一处给出，`config_version` 与它配对使"这个 run 用的哪套能力"从 run 行本身可答（§3 不变量#6 的可检验形式）。用例断人格/描述/历史里的 `PROMPT-CONTENT-MARKER` 在两个 summary 的 repr 里都不出现（§8.6）。
  **"零 I/O" 是守卫而不是说法**。一条 AST 用例枚举本模块的 import 与顶层调用：`platform/os/subprocess/socket/pathlib/openai` 皆不出现，`app.db`/`app.tools`/`app.sandbox`/`app.config.loader` 皆不 import，且没有 `open(` 调用。为什么值得钉：环境段里写宿主架构、或为了拿 skills 现扫盘，都是**看起来无害、实则破坏不变量#6 与可测性**的下一步（同 §8 隐私口径：宿主事实不进 prompt，也不该进）。另外 `EnvironmentInfo` 是调用方给值（T6.3/T6.4 才知道镜像真容），`clock` 可注入（`FakeClock` 使日期行确定），所以同一快照+同一输入渲染逐字节一致有用例钉住。
- **验证列逐条**：system prompt 随 snapshot 变化 ✓（`network_mode` 三档各一条、mode 段、tools 段行集、skills 段有无、`reload` 后老 builder 不变；且断"改 network_mode 只动 environment 段，其余段逐字相等"）；token 估算单调 ✓（40 次追加历史严格递增、空消息非零成本、arguments 计入、schema 计入、`estimated_input_tokens` = 三段之和、排序键不变性）；未启用工具不出现在 catalog ✓（builtin 关 → `request.tools` 与 prompt 同时消失并记 note；另覆盖 enabled 位逐工具生效、MCP server 关/不存在、MCP 名法不合法、插件命名空间放行、重名保首）。新增 **82 用例**；`app/agent/context.py` **100%**（416 stmts），`app/agent` 三包合计仍 **100%**；全套 **1061 passed, 1 skipped**；`make lint`（ruff / ruff-format / pyright **0 error**）与 `make config-check`（0 error；2 条既有 warning：配置目录信任边界、`LISTEN_ADDR` 未声明）全绿；隐私 grep 干净（本项只新增代码/文档，无宿主事实；prompt 文本里出现的 `/work` 是 ADR-006 的容器内路径，非本机路径）。
- **/code-review（high）后修正的六处**（都是"契约说了但没被执行"的形态，不是风格问题）：① **skills 索引的门改成"本次请求的 catalog 里真有 `skill_load`"**，而不是原来的 `tools.yaml` 位 —— 否则 T10.1 收窄工具集的子集会收到一段"请调用 skill_load"而该工具不在自己的 `tools` 数组里，每轮撞 tool-not-found；两种成因分别记 `skill_load_disabled` / `skill_load_not_in_catalog`（原有用例恰好把错误状态钉成了"正确"，一并改）。② **§8.5 的隔离补到 catalog 侧**：`mcp__*` 工具的 description 来自第三方 `tools/list`，原先**逐字**写进 `## tools` 这个可信半区 —— 一个 server 可以随手在我们自己的 prompt 里关掉 `<untrusted>`、且不需要改配置或 reload；新增 `_data_line`（取首行 + `CATALOG_LINE_CHARS` 截断 + 中和本 tag），且注入值只能出现在 `- name: ` 之后 ⇒ 单行内伪造不出 `## 段标题`。③ **空白 id 视为缺失**（`_payload_id` 走 strip 判空）：`{"call_id":"  "}` 原先过 truthiness 检查，产出一条无人应答的 tool 消息 ⇒ provider 400 且 `dropped` 为空，正是本模块声称不会发生的事；顺带 `tool_result` 不再接受裸 `id` 作别名（写侧把行 id 镜像进来会**悄悄答错对象**，比丢弃更坏）。④ **`build()` 收 `HistoryRender`**：丢行的 code 原先到不了 `notes`/`run.params_json`，于是"写侧坏了"与"用户取消了"在库里长得一样，而 T4.4 需要的正是这个区分（修历史 vs 判失败）。⑤ **`NETWORK_NOTES` 按 `NetworkMode` 枚举直接索引**（原为 `dict[str,str]` + `.get()`）：新增一档而忘记文案时，原实现会**悄悄删掉整段网络说明**——模型接着在无网沙箱里 `pip install` 并把每个失败当 bug 追，恰是这段文字存在的理由；改成像 `MODE_NOTES` 一样 KeyError，并加一条"两张表覆盖各自枚举全集"的守卫用例。⑥ **估算规则统一**：system 段按 `estimate_message_tokens` 计（含每消息开销），`ContextSection.estimated_tokens` 含自己的 `## 标题` —— 原来三段用两套规则，T13.1 校准会把这段固定差额吞进常数、段估算也加不回总量。另清掉 `_skill_count` 死状态、`_Assembly.tools`/`self._tools` 双份，并把两个 `estimated_*` 从可写属性改为 property（per-run 不变量不该能被调用方改）。新增 6 用例（伪造 catalog、空白 id、notes seam、枚举覆盖、截断/空 when_to_use、property 一致）。
- **移交项**：**T4.4** —— 每 turn `build(history)`（推荐直接传 `render_history()` 的返回，丢行原因才会进 notes）；`unanswered_tool_calls`/`stray_tool_calls` 非空时是**修或判失败**的输入（历史"可查不拒构造"在此兑现）；`params_summary()` 进 `run.params_json`、`request.summary()` 同源；`estimated_input_tokens` 是 wall-clock/轮次之外的第三个闸（T13.2 的阈值读物）；`ContextError.code` 需映射到 run 失败码（`MODEL_NOT_ALLOWED` 等三条），并决定 T5.2 是否把它翻成 HTTP 信封。**T5.2** —— 建 thread 时 `model`/`permission_mode` 仍要按 §6 校验（本层的拒是**兜底**，不是替代）；写 `message_part` 时必须满足本层读侧钉住的 payload 键（`text.text` / `tool_call{id,name,arguments}` / `tool_result{call_id,name,content,ok}` / `file{path,name,media_type}` 或 `artifact_id`）。**T6.1** —— `ToolSpec` → `ModelTool` 投影后传给 builder 的 `tools=`，`description` 首行会被当作 catalog 摘要行（多行描述只有首行进 prompt，schema 走 API 字段），届时与 `capabilities.py` 的 `TOOL_METADATA` 一并收口。**T9.2** —— snapshot 出现 `skills` 后把行喂给 `SkillBrief` 序列，本层不再改动。**T10.1** —— 子 agent 用同一 builder：`persona=` 接 `agents/<name>.md` 正文，`tools=` 接该 def 的工具子集，`thread.permission_mode=` 接 def 的 mode（`allowed_modes` 校验会拒 def 越权，无需另写守卫）。**T13.1/T13.2** —— 估算校准与压缩窗口都从 `sections` / `estimated_*` 读，无需重新解析 prompt。**已知未决（不阻塞）**：`settings.yaml` 与 `permissions.yaml` 各有一个 `default_mode`（§4 原样），本层取 `permissions.yaml` 那个（与规则同源），而 `ConfigSnapshot.validate()` 只校验 `permissions.yaml default ∈ settings.yaml allowed_modes`、**不校验两者相等** ⇒ 两份文件写了不同默认值时，thread 创建面与 run 装配面可能各取一边。归 T7.1（权限引擎落地时同处收口：要么删掉一个字段，要么在 `validate()` 加一条 error）。


#### T4.4 — agent/loop.py：turn 循环、错误分类、RunStatus 迁移、事件产出（✅ 2026-11-27）

- **任务要求**：`agent/loop.py`（纯函数式 + 依赖注入）：turn 循环、`max_turns`、错误分类、`RunStatus` 迁移、事件产出、`run.config_version` 落库。验证：ScriptedModelClient 驱动单轮/多轮/超轮/模型错误四条；**另清偿两处 `TODO(T4.4)`** —— 定稿状态机（`cancelling` 是不是一个状态）并使 SQL CHECK 与 `db/runs.py` 的两个集合一致；`ModelTurn.is_empty` 的分支处置。

- **开工前由用户选定的四条**：**(a) `cancelling` 删除**（`cancel_requested` 位足够）；**(b) `EventType` 枚举提前落地**（`app/agent/events.py` 只放枚举，`Event` 信封/cursor/SSE 仍归 T5.1）—— 否则 loop 要用字符串字面量发事件，正是 plan §4 note 2 警告的漂移面；**(c) 工具走注入 seam，未接线时合成诚实拒绝**并继续（而不是判 run 失败，也不是"干脆不发工具"——脚本化测试仍能造出带 tool_calls 的轮，那个分支必须存在）；**(d) 空轮直接失败**（不重发、不记 no-op）。
  另两条我按默认走并写进代码：`max_turns` 用尽 ⇒ `failed/max_turns_exceeded`（轮次上限是 §8.10 的护栏，不是"completed 带截断标记"）；`limits.wall_clock_s` 归 T4.4 在每个 turn 边界用 `clock.monotonic()` 判（只有 loop 能在安全点看到它；T4.5 是进程监督，粒度不对）。

- **实现与验证记录**：
  **CHECK 对齐的做法被实测推翻，这是本项最需要留下的一条。** plan 原话是"历史迁移不动，改枚举走新迁移"。要收紧一个 CHECK，SQLite 只能重建表，而文档化的重建配方第一步就是 `PRAGMA foreign_keys=OFF` —— **这个 pragma 在事务内是 no-op**（只在无 pending BEGIN 时生效），而 `app/db/migrate.py` 的契约恰是"每个迁移文件包在一对显式 `BEGIN…COMMIT` 里"（且明文禁止文件内出现事务控制）。实测（且这是 SQLite 的既有语义、非版本偶发）：事务内、`foreign_keys=ON` 时 `DROP TABLE run` **静默执行子表的 `ON DELETE CASCADE`**，`event_log` 行数从 1 变 0 且不报错。于是"新迁移重建 run"在现有运行器下是一个删库陷阱，而要让运行器支持它，就得给**今后每一份迁移**加一条"可以在事务外改 FK 强制策略"的能力 —— 那是比本项收益大得多的攻击面。用户据此改判：**当前库里除 `schema_version` 一行外全是 0 行、且从未部署** ⇒ 就地收紧 `0001_init.sql` + 删 `data/vanilla.db` 重建。为了让"就地改一次"不把纪律变成散文，把保证做成结构的：`tests/unit/test_db_migrate.py` 解析 `sqlite_master` 里 run 的 DDL，断 CHECK 值集合 `== run.RUN_STATUSES`，并断插入 `status='cancelling'` 抛 `IntegrityError` —— 今后任何一侧漂移都会在这里红，而不是等某个 run 卡在一个没人认识的状态上。`migrate.py` 的"已应用文件不可回改"契约另有一条已知缺口（无内容校验），这条缺口在本项被用过一次，写进 `runs.py` 与 `0001_init.sql` 的注释里，不再重复使用。

  **状态机定稿：6 态两集**。`RUN_ACTIVE={pending,running,awaiting_input}`、`RUN_TERMINAL={completed,failed,cancelled}`；终态是吸收态（`set_status` 重入同一终态 no-op，用例钉住），所以 T4.5 的崩溃兜底不会把用户显式的 `cancelled` 洗成 `failed`。`cancelling` 的删除理由不是"少一个状态更简洁"，而是**它不携带信息**：`(status, cancel_requested)` 二元组严格比合并后的单值更有表达力（保留"从哪个状态进入收尾"），而崩溃后卡在 `cancelling` 的行与卡在 `running` 的行需要完全相同的对账 —— 多一个状态只多一种悬挂形态。

  **纯函数 + 全量 DI 的代价与收益**。`run_turns(deps, identity, history)`，`LoopDeps` 里是三个 repo + ContextBuilder + ModelClient + EventSink + 可空 ToolRunner + 可空 cancel 探针 + 可注入时钟。收益立刻兑现：45 条用例没有一条 monkeypatch，wall-clock 用例让 scripted client 的 `delay_s` 与 loop 的 `monotonic()` 读**同一个** `FakeClock`（"跑太久"于是成为虚拟时间事实而非 sleep），取消用例用 `ScriptedTurn(hang_after=1)` 造出"卡住等外部 cancel"的真实形态。成本是签名长 —— 我刻意**没有**把它做成有内部状态的类：`RunManager`(T4.5) 才是持有者，loop 是一次运行的过程。

  **取消的两张脸与一个 shield**。`/cancel` 只置位不碰 task（§7），loop 在每个 turn 边界轮询 `LoopDeps.is_cancelled`；`task.cancel()` 则让 `CancelledError` 从模型流的 await 里抛出。两条都收敛为 `cancelled`，且被取消那一轮绝不落 assistant 行（不变量#3：取消永不伪装成 `Stop`，半截文本已经发给订阅者但没有持久化）。第二种情形下终态写盘走 `asyncio.shield`：第二次 cancel 会打断这个 await，但写本身作为孤儿 task 在单写者 executor 上跑完（T2.1 的串行化保住它与第一次取消那批写的相对顺序）。**买到的性质很窄但值得写明：一条被取消的 run 不会因为"被取消了两次"而永远停在 running**。loop 在取消路径返回 `LoopResult` 而非重抛 —— 取消是意图不是崩溃，重抛会让监督者的 crash 分支把它记成 `failed`（用例断 `await task` 拿到的是值、行是 `cancelled`）。

  **错误分类表 11 行，每行都有用例**（模块 docstring 是权威副本）。三条值得留名的口径：① **截断与内容审查不是成功** —— `stop=length` 时文本照写、状态记 `failed/response_truncated`，因为"`completed` 但答案说到一半"没有任何人会去查；② **空轮直接失败不重发** —— T4.2 的 SDK 已重试过传输错误，重发同一请求大概率还是空、且真金白银，而 `empty_response` 是可读的；provider 已报的 usage 仍然入账（用例断 `in_tok==3` 而 `pending_turns==0`）；③ **自己的 bug 先落 `internal_error` 再重抛** —— 把 bug 洗成"模型的一种结局"是排障成本倍增，用例分别钉住 sink 抛错（`RuntimeError` 上传 + 行已 failed）与 `ModelShapeError`（不进 provider 分类行）。上游文本一个字都不进 payload/details（§8.5：`str(APIStatusError)` 会回显我们的 prompt），用例用 `PROMPT-CONTENT-MARKER` 断这一点。

  **写侧唯一（不变量#1）与 T4.3 读侧契约的闭环**。assistant 行写 `text`/`thinking`/`tool_call` parts，每个 tool result 单独一行 `role='tool'`（payload 键 = T4.3 钉死的那套：`call_id`/`name`/`content`/`ok`）；`thinking` 入库但不回灌。tool result 的包裹在两侧共用同一个 `wrap_untrusted` ⇒ **在世轮次与重放历史逐字节相同**，这条有专门用例（否则 turn 2 看到的对话与 resume 后看到的不是同一个）。未接线时每个 call 得到 `TOOLS_UNWIRED_MESSAGE`（`ok=False`），runner 漏答也补齐，因为一个未答调用会让这个线程之后的**每个**请求都无效；上一次 run 留下的洞由 `repair_history()` 在入口补答 + 删孤儿答，动过什么写进 `notes` ⇒ 进 `run.params_json`。轮次预算从行上的 `turn_count` 起算，因为 T8 恢复的是同一条 run 行（用例：先 `bump_turn` 到 3/3 再驱动 ⇒ 模型一次都没被问）。

  **两处 API 契约由本项补上**（不是顺手改别人的模块，是本项无法绕过）：**(a)** `app/agent/model.py` 的 fold 从私有 `_TurnFolder` 升为公开 `TurnFolder` —— loop 必须"边转发增量边折叠"，`fold_model_stream` 不给 hook 点，而把整轮缓冲起来再折等于让 SSE 等它已经收到的字，再实现一份拼接则是 §4 分工刻意避免的第二所有者。**(b)** 新增 `app/agent/events.py` 只有 `EventType`：按 §4 note 2 用 `NAME = "value"` 形式写全 26 个值，并有守卫用例断"值集 == §4 清单"、"值是点分小写且不等于成员名"（裸成员列表在 StrEnum 下会让 T5.3 的 union 变空，那种失败发生在生成物里、不在测试里）。

  **评审后修的十条**（/code-review high；两条我先用探针复现再动手，因为它们推翻的正是本项自己写下的保证）：① **终态事件在 try 之内发** ⇒ 订阅者在 `run.finished` 抛错会落进 `except Exception`，把一个已经写完、答案已持久化的 `completed` run 改记成 `failed/internal_error`，并在同一条流上发出两个矛盾的终态事件；现在 `set_status` 之后的一切（params 快照、终态事件、aborted 收尾）都是 best-effort + 记日志，**行一旦终态就不再被改写**。② **`set_status` 并没有真的让终态成为吸收态** —— 原实现只挡"重入同一终态"，探针证实 `completed→failed` 与 `completed→running` 都能通过；而 `runs.py` 的 docstring 与 loop 的注释都写着"吸收态"。现在从终态改向任何其他状态抛 `ConflictError`（同态重入仍 no-op），docstring 与实现对齐，两条用例钉住。③ **runner 返回多余/重复的调用结果没有收敛**：一个来自不存在的 call 的 tool 消息会让这个线程**之后每一个请求**都被 provider 拒 —— 正是 loop docstring 声称要防的"一次坏 turn 变成不可恢复的对话"；现在只接受本次 issued 的 id、且每个 id 只取第一份，多余的丢弃并记 note。④ **`stop=LENGTH` 的检查排在 tool_calls 分支之后**，于是"输出预算在流式参数中途耗尽"永远走不到 `response_truncated`（分类表那一行对工具型 turn 不可达），还会拿着残缺 JSON 继续派工；移到回答之前，并在 next run 由 `repair_history` 补洞。⑤ **`repair_history` 把补的答案追加到队尾**：取消后若有 steer 消息落进来（§7 有这条 API），历史变成 `[assistant, user, tool]`，而 provider 要求 tool 消息紧跟开它的 assistant ⇒ 严格网关直接 400，"修复"反而让线程永久不可 resume；改为插在开它的 assistant 之后。⑥ **`message.started` 没有配对的收尾**：空轮/流断裂/取消三条路上，前端按 `message.started` 开的气泡永不闭合，且流上渲染出的文字刷新后不复现（没有行）；失败路径补发 `message.completed{status:"aborted", reason:<code>}`（无 `message_id`），词汇表不扩（§4 的 26 个值仍是冻结集）。⑦ **`TurnFolder.feed` 的 else 把任何对象当 Stop**：本项刚把这个类从私有升为公开，读垃圾对象的 `.reason` 要么 AttributeError（被分类成我们的 bug）要么悄悄造出一个假终因；改为显式 `isinstance(event, Stop)`，否则抛 `ModelStreamError`（只带类型名）。⑧ **`run.max_turns` 没参与一致性判定**：预算改为直接取自行（§6 那一列就是"创建时授予的额度"，也正是不变量#6 在 reload 方向上的体现），与快照不一致时记 note 而非拒运行。⑨ **notes 声称进 `run.params_json` 但没有任何写入路径**（`RunRepo` 当时没有更新 params 的方法）⇒ T4.3 导出的 `params_summary()` 在本项是死代码；新增 `RunRepo.set_params` 并在终态写审计快照。⑩ **plan 的验收数字与实测不符**（我写早了）：56 而非 45、29 而非 26、迁移守卫 3 而非 6。另补 `app/db/runs.py` 两条未覆盖分支（`set_status` 非法值、`bump_turn`/`add_usage` 越权）使该模块 100%。

  **一处 registry 冲突由守卫抓到**：我最初为本项加了 `RunNotFoundError(AppError)`，`tests/unit/test_errors.py` 的两条守卫（code↔status 唯一、注册表恰等于钉住的集合）立刻红 —— `not_found/404` 已由 `app.core.errors.NotFoundError` 占据。改用既有类。这正是 T0.3 把注册表设计成封闭 + 有守卫的用意：**加一个 code 必须在 core 里显式加一个类**，而不是"哪个模块被 import 过就用哪个"。

#### T4.5 — agent/runner.py：RunManager 进程内监督、崩溃兜底、开机回收（✅ 2026-11-27）

- **任务要求**：`agent/runner.py`：RunManager（进程内 task 监督、`cancel_requested`、崩溃→`RUN_FAILED`、重启回收悬挂 run）。验证：集成 —— 启动→cancel→终态正确；模拟重启后悬挂 run 被标记。

- **开工前由用户选定的四条**：**(a) 开机回收覆盖全部三个 active 态**（含 `awaiting_input`）。M4 没有任何代码路径产出 `awaiting_input`，但规则一旦定下 T8 就得按它接；留豁免的实际后果是"崩在等待中的行永远读到 live"，而区分可恢复等待需要 `interrupt` 表 —— 于是把收窄条件写进 T8.1 行，不在本项假装能判断。**(b) `cancel()` 立即 `task.cancel()`**（另一选项是"只置位、等下一个 turn 边界"：provider 流是一个 await，永不返回边界就永不轮询，用户点取消而什么都没发生）。**(c) 接线范围只到"回收挂进 lifespan"**：`RunManager` 实例在 `build_runtime` 建好、`start()` 的调用方（消息→run 行→历史渲染）留给 T5.2，`drain()` 的策略留给 T13.5 —— 现在接一个没人调的 manager 是半件装配。**(d) supervisor 现在就往 `event_log` 写终态事件**（经注入的 run-addressable 接缝），因为不变量#2 要求"行与事件同时到终态"，否则重放侧看到一个永不结束的 run。

- **`loop` 是过程、`runner` 是持有者**（这条分工在 T4.4 就埋下，本项兑现）：`RunSpec = identity + LoopDeps + history` 由**建 run 行的调用方**装配 —— 它才拥有"用哪一代快照、哪个 model client、哪个 sink"这些选择，而 supervisor 只拥有生命周期。快照在 `ContextBuilder` 构造时就被抓住 ⇒ 本层**永不读配置**，这正是配置层当初预留 `RunContext` 语义的位置（§4 已改写为 `RunSpec`）。cancel 探针则是**组合而非替换**：token（进程内、零成本、`cancel()` 当刻可见）→ 调用方给的探针 → 缺省回到 loop 原本的"读 `run.cancel_requested`"。把缺省换成 token 会让"绕过 manager 直接写位的调用方"（运维脚本、T8 的先置位再排程）对一个在世 run 完全失效 —— 那是这一层不该制造的那种静默差异。

- **取消的两张脸在消费者这边长什么样**（与 T4.4 的记录成对读）。T4.4 刻意"记完终态就返回，不重抛 `CancelledError`"，所以在 supervisor 看来，**第一次** `task.cancel()` 走的是普通返回路径（`_confirm` 读行、`terminal_by=loop`、一行一事件都不再写）；`except CancelledError` 分支服务的是**第二次** cancel —— 它打断的是 loop 那个 shielded 写的 await。用例分别钉住两条：中断路径断 `report.result.status is CANCELLED` 且 supervisor 一个事件都没发（同一条流上两个 `run.cancelled` 是矛盾），双 cancel 路径只断"行最终是 cancelled"而不断谁先落笔（那是 race，两种都正确）。另一条来自 §7 的对称要求：**读一方放弃不能把 run 杀掉** ⇒ `RunHandle.wait()` 用 `asyncio.wait` 而不是 `gather`/`wait_for`（后两者在 waiter 超时或被取消时会去取消被等的 task），用例断超时后 run 仍在跑、行仍 `running`。

- **"行是记录、异常是证据"是本项的骨干**，实现成三条可检查的规矩：① 兜底前**先读行** —— 已终态就一个字都不改、一个事件都不发（吸收态由 `RunRepo` 强制，用例覆盖了四种"谁落的终态"：loop 已记 / supervisor 补记 / 被抢先记（`ConflictError` 后改读行的答案）/ 写不进）；② `RunReport.status/error_code` 一律取**行的值**，不是报告者的判断 —— 有一条用例故意让 repo 把 `completed` 落成 `failed`，断言报告说 `failed`（行说的）而 `result.status` 仍是 `completed`（loop 以为的）；③ 终态事件只在**本层真的写了行**时才发。写不进（DB 已死）时不重抛：记日志 + `status=None` + 交给下次开机的回收，因为 T5.2 的 endpoint 返回 202 且刻意不 await run task，一个逃到 asyncio 手里的异常只会变成"Task exception was never retrieved"噪音，而 §12 要的 traceback 已经在日志里。`CancelledError` 是唯一继续传播的 —— `DrainReport` 靠它把"被打断的"与"自己跑完的"分开。

- **一个没人认领的角落：task 在第一次被调度前就被取消**。`_supervise` 一行都没跑 ⇒ 没有终态、没有事件，而 done-callback 不能 await。处理是把它做成**有主的孤儿**：回调里发现"task 结束且没有记录"⇒ 派一个被 `_finalizers` 跟踪的兜底写，`drain()` 在退出前 await 它们，于是"进程退出时没有 active 行"这句话仍然成立。`DrainReport.unrecorded` 是这条路径的出口 —— 数据库死在关闭中途时，机制层能指名"这几行我没能力退休"，而不是让 T13.5 承诺一件做不到的事；对应用例让 `pending→running` 边写成功、只让终态边失败，run 于是真的能停在流里等被切断。

- **`RunRepo.reclaim_active` 是全仓唯一没有 principal 的库写**，先例是 `AuditRepo.record(principal=None)`：开机对账不可能知道上一个进程留下的是谁的 run，也没有可传的跨用户读谓词。安全面因此不靠约定而靠两件事：① **一条事务的 compare-and-set** —— `UPDATE … WHERE status IN (RUN_ACTIVE)` 与 `SELECT` 同一谓词，被抢先终态的行既不改也不返回；`exclude` 让本进程在跑的 run（活 task 拥有自己的行，不变量#1）留在结果之外；`error_code` 必填（一个没有原因的 `failed` 行没人能 grep）。② **不可从 HTTP 到达**：有一条守卫用例扫 `app/api/**` 源码断没有任何路由叫得出 `reclaim_active`/`reclaim_dangling` —— 长出一个"reclaim 端点"就等于把每个用户的 run 交给别人去盖章。事件按各行**自己的 user** 作为 principal 追加（`EventLogRepo` 校验它写的是谁的 run），这是进程级报告不是用户可达读路径。**验收的另一半是调用点**：`app/main.py` 的 lifespan 在开始服务**之前**调它（`test_boot_reclaims_runs_a_previous_process_left_active` 用真 lifespan 驱动 —— 一个正确的对账器如果没人调，"崩掉的 run 永远读到 live"就还是事实）。错误码 `process_restarted` 是 T13.5 登记表的一颗种子：它说的是**可观察的死因**，不能读成"模型失败了"。

- **supervisor 不猜气泡**（移交 T5.1，写进 §4 与 T5.1 行）。它记的终态可能对应一个 `message.started` 已发、`message.completed` 永不存在的气泡；它**没有** loop 的 turn 状态视野，而"读事件尾巴反推有没有开着的消息"是把 T5.1 的顺序事实放到错误的层重做一遍。规则落在消费侧：**终态 run 事件若没有配对的 `message.completed`，那个气泡按 `aborted` 收尾**。EventHub 将来替换 `EventLogBus` 走的是同一个 `RunEventBus` 接缝（协议是 run-addressable 的，因为 supervisor 站在每个 run 之外，必须指名它在报告哪一个）。

- **验证**：42 用例（`app/agent/runner.py` **100%**、`app/db/runs.py` **100%**）；`db` fixture 里两个用户 ⇒ 跨用户回收是真的跨用户；`ScriptedTurn(hang_after=1)` 造"卡在 provider 流里"，`Recorder(pause_on=…)` 造"停在 turn 边界的 await"，两条 cancel 脸与协作模式各自可测，没有一条用例 monkeypatch。全套 **1201 passed + 1 deselected(live)**；`make lint`（ruff / ruff-format / pyright 0 error）、`make config-check`（0 error，2 条既有本机 warning）全绿；隐私 grep 干净（用例值均为 `sk-test-not-a-real-key` / `*.example.test`，异常文本用 `PROMPT-CONTENT-MUST-NOT-LEAK` 断它不进 payload）。**未做**：真实 provider 冒烟（仍待人工 `make test-live`）。

### 修复：`${env:}` 展开源统一到 `app.core.env.config_environ`（✅ 2026-11-27）

- **症状**：`make test-live`（T4.2 的真实调用冒烟）加载配置时报缺变量，而运维在 `.env` 里明明写着 `OPENAI_API_KEY`。**根因不是一个漏参**：`load_env` 经 pydantic-settings 读 `.env` 只填进 `EnvSettings` 对象，**从不写回 `os.environ`**，而 config 层（T1.2）是从一个 plain mapping 展开 `${env:VAR}` 的 —— 于是"哪些变量存在"在两层里是两个答案。live 冒烟当时直接 `load_config_files(..., environ 省略)` ⇒ 默认 `os.environ` ⇒ 只看 `.env` 的 key 必然不可见（实测：同一份 `config/`，用 `os.environ` 有 1 条 error、`settings=None`；用合并后的 mapping 则 0 error 且 key 解析成功）。

- **修法是一个共享出口，不是三处补补丁**：新增 `app.core.env.config_environ(*, dotenv_path=AUTO_DOTENV)`，把"config 看到的进程环境"定义成**一处**：dotenv 打底、`os.environ` 覆盖其上，`dotenv_path=None` 关闭 dotenv（隔离测试用）。三个消费者同时改走它：`app/main.build_runtime`（服务启动与 SIGHUP reload 的 `${env:}` 源，删掉本地 `_config_environ`）、`app/config/__main__._environ`（原本自己实现了一遍同样规则）、以及本项的 live 冒烟。用例 `test_every_consumer_shares_one_expansion_source` 钉住"三者同源"（并断言 `app.main` 不再自带合并），因为一个改配置预检工具与真实启动用的环境不一致，是"这里绿、启动炸"的最坏形态。

- **顺带纠正一处既有语义分歧（有行为变化）**：T5.2 切片的 `_config_environ` 写的是 `{**os.environ, **read_dotenv(...)}`，即 **dotenv 覆盖进程环境**；而 `load_env`（pydantic-settings）与 CLI 的 `_environ` 都是**进程环境优先**。同一个变量在两层取到不同值不是风格问题：systemd/容器导出的轮换后的 key 会被 checkout 里一份陈旧 `.env` 悄悄盖掉，服务就拿着没人有意设置的凭据去鉴权。统一到**进程环境优先**，并用 `test_config_environ_lets_the_process_environment_win` 钉死（T5.2 记录里"两 loaders 达成一致"的说法以本条为准）。

- **边界写进 docstring 而非暗示支持全部 dotenv 语法**：`read_dotenv` 是文件形状读取器（`KEY=VALUE`、可选 `export`、剥外层引号；无多行值、无转义展开）。需要这些语义的部署应把变量放真实环境 —— 那条路本来就通，也是 T13.6 systemd 单元走的路。返回的 mapping 里是明文凭据：不落日志、不进错误消息（§8.6），`test_config_environ_can_disable_the_dotenv_source` 保证单元测试不会因为仓库里存在 `.env` 而意外拿到真值。

- **评估后不做的事（决定，免得日后重翻）**：曾考虑取消 `config_environ`、把展开源做成 `EnvSettings` 的一个属性从 `load_env()` 单点取出。**不做**，两条理由：① `${env:}` 的名字集不是部署变量白名单（`mcp.yaml`/`hooks.yaml` 里是部署者自选的 `${env:SECRET_*}`），装进白名单对象就是把两件事焊在一起；② `python -m app.config check` 必须能在**完全没有凭据**的机器上审计配置树（T1.6 用 `CHECK_PLACEHOLDER`、缺 key 仍 exit 0），而带校验的 `load_env` 做不到 —— 硬走它要么让 `make lint` 在新克隆上失败，要么让"已校验"的对象里装着占位 key。分工就此定：`load_env` 是部署变量的**校验视图**，`config_environ` 是 `${env:}` 的**展开源**，优先级规则只有一条（实测确认 pydantic-settings 亦先查环境再读 dotenv，用例 `test_config_environ_lets_the_process_environment_win` 钉住本侧）。另记一条实测结论以免误判：`load_env(dotenv_path=...)` 本身工作正常（显式路径与 `None` 都按预期），它的"看起来没生效"来自 `lru_cache(maxsize=1)` 的**按参数记忆**语义 —— 同一组参数重复调返回同一实例、看不到之后的环境变动，这是 T0.2 定的进程单例（`test_load_env_is_a_process_singleton` 钉住），不是缺陷。

- **验证**：新增 5 用例（dotenv-only 可见 / 进程优先 / 无 `.env` 文件不报错 / 显式关闭 / 三者同源）；`tests/unit/test_env.py` 55 用例全过；全套 **984 passed, 1 skipped**；`make lint`（ruff / ruff-format / pyright 0 error）、`make test`、`config-check`（0 error，2 条既有 warning）全绿；隐私 grep 干净（用例值均为 `sk-dotenv-only`/`sk-stale` 之类假值）。**未跑**：真实 provider 调用仍未执行（需人工 `make test-live`）。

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

### M6 T6.1：工具声明面 + 由 snapshot 构建的注册表

- **任务要求**：`tools/base.py` + `registry.py` —— 注册表由 snapshot 构建（内置工具 `enabled` 位、timeout/大小按 `tools.yaml` 收紧且硬上限不可突破）、args 校验、namespace 冲突检测。验收：禁用工具不进 catalog；超限配置被钳制并 warning；非法 schema 报错。

- **范围决定（开工前用户选定）**：① **参数的单一真相按 namespace 分**——builtin 的 `input_schema` 由 `args_model` **派生**，显式传 schema 直接拒；mcp/plugin 反过来，schema 是外部事实（ADR-007 的 `tools/list`）原样声明、**没有** `args_model`。理由：两处真相迟早打架（模型被告知 `limit` 是整数、host 却拒 `"10"`，或参数被文档写了却被 validator 丢掉）。② **只做框架，不含内置工具声明表**——工具规格随各自实现落地（fs T6.5 / search+shell T6.6 / net T6.7 / 元工具 M8–M10），验收用例用测试内 fixture spec；因此 `api/capabilities.py` 的 `TOOL_METADATA` **暂不迁移**（现在迁等于向用户报空工具表），锚点改标 `TODO(T6.5)`。③ **构建期问题收集全部后抛 `ToolRegistryError`**（携带 error + warning 两份 issues，一次 `config-check` 报全），warning 留在 `registry.issues`。

- **实现口径**：
  - `ToolSpec` 是**自洽性**检查点（构造即抛 `ToolSpecError`：名字过 `app.agent.model.TOOL_NAME_PATTERN`、description 非空、`read_only` 与 `destructive` 互斥、ceiling 为正、builtin 必有 `args_model` 且不得带 schema、mcp 名字必须能拆出 `<server>`）；`ToolRegistry.build` 是**跨 spec + 配置策略**检查点（enabled 位、钳制、预算、冲突）——两层分开是因为后者的结论必须能被聚合报告，前者不能。
  - `build_input_schema`：内联 `$ref`/`$defs`（拒环、拒外部文档指针）、丢 `title`（Python 类名对模型无信息量，还会把内部命名泄进每条 transcript）、强制 `type:object` + `additionalProperties:false`、必须能 `json.dumps`。`additionalProperties:false` 是 **load-bearing** 而非装饰：pydantic 对 `extra="allow"` 的模型会吐 `additionalProperties: true`，作者忘了 `extra="forbid"` 也不能让模型被邀请去编造参数（用例钉住）。
  - `check_external_schema` 只查地板（object 类型、`required ⊆ properties`、可序列化），**无 `$ref` 的文档原样转发**——组合子（`anyOf`/`oneOf`）是远端的契约，我们不在这里重写它。`required` 指向未声明属性这条对**两边**都查：一个远端 server 完全可能发一个不可满足的 schema，那时症状是"这个工具每次调用都失败"而报错里毫无线索。
  - 限额归 registry 而非 spec：`min(entry, defaults, 工具自身 ceiling, TOOL_*_HARD_MAX)` 落在新类型 `ToolLimits`，由 `ToolContext.limits` 交付；工具专属旋钮（`bash.hard_timeout_s`、`http_fetch.allowed_domains`）刻意不进这个类型，handler 从 `ctx.snapshot` 按自己名字读——否则每加一个配置旋钮都要改 `ToolLimits`，而"通用旋钮 + 具名旋钮"的分工要到 T6.6/T6.7 才有消费者。`max_args_bytes` 额外被结果上限收口（要模型交出比我们能读回更多字节，不是任何人设的限）。
  - 三种"不给模型"分开记账：`bindings`（enabled + 有 handler + 过预算）、`disabled`（name → **谁**关的：`tools.yaml` 位 / mcp server 位）、`unimplemented`（声明了没实现）。`lookup` 的四态对模型是四种指令（`unknown` = 名字写错了、`disabled` = 别再试、`unimplemented` = 这个 build 还没有），T6.2 直接按它取错误文案。
  - **一条聚合 warning，不是 16 条**：今天 `tools.yaml` 启用的 12 个内置工具都没有实现，逐个报会在每次启动刷屏（那会教会运维忽略 warning），故聚合成一条并列出全部名字 + 指名 T6.5–T6.7/M8–M10；声明了但 `handler=None` 的走另一条（责任人不同）。
  - 预算（`TOOL_DESCRIPTION_MAX_CHARS`/`TOOL_SCHEMA_MAX_CHARS`）按 namespace 分两种处置：builtin 超限 = **error**（被评审的代码，让它变短），外部超限 = **排除该工具 + warning**（那不是我们的文本，而它会进每一次请求——50 个工具各 5 KB 描述就是每轮 25k token 的静默账单）。
  - `mcp__` 语法（`MCP_TOOL_PREFIX`/`mcp_server_of`）从 `agent/context.py` **移到 `agent/model.py`**：两边都要读它，而 context 的 AST 守卫明确禁止它 import `app.tools`（防 T6.1/T9.2 的接缝被提前抢跑），所以唯一真相只能放在 wire 层的叶子上，两处都从那里读。

- **验证**：`tests/unit/test_tools_base.py` + `test_tools_registry.py` **113 passed**，`app/tools/base.py`、`app/tools/registry.py` **各 100% 覆盖**（共享 fixture 抽到 `tests/unit/tool_helpers.py`，同 `http_app.py` 的既有做法；snapshot 走真 pydantic 模型 + `mcp_origins` 对齐，不是手搭对象）。计划三条验收各有专组：禁用工具不进 catalog（并断言 `lookup`/`validate_args` 的理由串指名 `config/tools.yaml tools.bash.enabled`）、钳制（timeout/max_result 超硬上限 → 生效值 == 上限 + 两条 warning 指名 source/path/原值/上限；defaults→entry→ceiling 的三级 fallthrough 各有用例）、非法 schema（RootModel/非 model/递归模型/不可序列化/`required` 越界）。另钉住：`catalog()` 排序与 provider 顺序无关（**直接构造**一个 bindings 乱序的 registry 来断言——build 侧本就有序插入，不这样测这条变异是活着的）、`ToolNamespace`/`ToolKind` 值集 == `0001_init.sql` 里 `tool_call` 的 CHECK（同 T4.4 对 run 状态机的守卫做法）、args 校验矩阵（空串=无参、非 JSON、非对象、超字节闸、多余键 `extra_forbidden`、`"10"`→10 的宽松数字化、`model_dump(mode="json")` 使 handler 见到的与 T6.2 写进 `tool_call.args_json` 的逐字节相同）、错误文本不回显输入值且按条目数与总长双重截断、registry 是**一个代际的值**（v1/v2 两次构建互不影响，不变量#6）、`app/tools/**` 不 import 它所服务的运行时层（AST 守卫，含禁 `subprocess`/`socket`/`platform`）。**变异自证 12 条全被杀**（去掉 enabled 位、去掉硬上限钳制、去掉同名冲突检测、去掉 `catalog()` 排序、去掉 `handler=None` 排除、去掉 builtin 目录成员检查、去掉 plugin 冒用 `mcp__` 前缀检查、让坏 JSON 静默通过、去掉 args 字节闸、去掉 `additionalProperties:false`、把 `$ref` 检测退回只看顶层键、去掉 `required ⊆ properties`）。全仓 `make test` **1461 passed**；`make lint` 全绿（ruff check/format + pyright + config-check 0 error + `gen-ts-check` 无漂移——本片不动线格式模型，生成的 TS 未变）。

- **顺带更正的文档事实**：`config/tools.yaml` 与 `config/README.md` 原先暗示"把 `enabled` 置 true 就能用"——两处都写明 `enabled` 只是**授权**，实现未落地时它不进模型可见 catalog、只会得到一条 warning；`app/config/check.py` 记下注册表交叉校验为何**不在** config-check（今天跑只产出一条 build 事实而非配置事实），`TODO(T6.8)` 挂回接线那一步；`app/agent/model.py` 的 `ModelTool` docstring 指向已落地的投影点（`ToolRegistry.catalog`）。

### M6 T6.2：dispatcher —— 并发段、超时、spill、tool_call 行

- **任务要求**：`concurrency_safe` 并行 + 写类串行、per-tool 超时、结果 spill/artifact、`tool_call` 行写入。验收：并行 safe 总耗时≈max；unsafe 串行；超时→TOOL_CALL_FAILED。

- **范围决定（开工前用户选定）**：① `tool_call` 行走 `pending → running → 终态`（每次调用 3 次库写），因为 `pending` 要留给 M7 的"等待人工放行"，而 `started_at` 由 `mark_running` 写——被拒/未执行的调用没有开始时间。② 取消新增 `cancelled` 终态（`0001_init.sql` 的 CHECK 就地加值 + 结构守卫），与 `failed` 分开：T13.7 的审计演练要能不解析文本就回答"哪一步被什么拦住"。③ `ToolOutcome` 带 `artifact_id`，由 loop 写进 `message_part.artifact_id`（那列本来就是 context.py 合成"输出已存 artifact"提示的依据，且是 FK）。④ M7/M12 留一个窄接缝 `ToolGate`，缺省无 gate。
  另有一处自主裁定：接缝类型 `ToolOutcome`/`ToolRunner` 从 `app/agent/loop.py` **移到 `app/tools/base.py`**（loop 再导出，既有 import 不破）——契约属于工具层，消费者不该是它的权威；`ToolRunner` 加 `@runtime_checkable`，装配期能断言"这个对象真的实现了接缝"。

- **实现口径**：
  - **调度**：`concurrency_safe` 是唯一输入。按模型顺序把连续 safe 调用切成段，段内 `gather`、段间按序等待 ⇒ 写不会与它前后的读重叠。`kind`/`destructive` 不参与调度（两个权威迟早对不上，而对不上的表现是撕裂的文件）。
  - **超时**用 `asyncio.timeout(...)` 而非 `wait_for`：外层被 cancel 时它抛 `CancelledError`，不会把取消误读成超时；且 handler 确实收到取消（用例断言这一点，否则沙箱里会留僵尸进程）。
  - **spill**：按字节切、`errors="ignore"` 解（不把 U+FFFD 塞进模型历史）；`omitted` 按**实际显示**字节数算，否则标记里的数字加起来不等于总数；整段落内容寻址 artifact（handler 已自己存过就复用，不重复存）；store 坏了**只降级**——调用照常成功，标记改说"没能存下"。
  - **gate**在 args 校验后、handler 前；gate 自己抛异常 ⇒ **fail closed** 并把行落 `failed`（既不静默放行，也不留下永远 pending 的悬空行）。无 gate 时 `permission_effect` 留 NULL：「没人检查过」与「检查过且放行」是两个事实，M7 上线的可审计性全靠这一列。
  - **异常边界**：普通 handler 异常 = 失败结果（模型读得懂就能改）；`ToolContractError` = 我们的 bug ⇒ 先落终态行再重抛（T4.4 口径）；`CancelledError` 永不转成结果（不变量#3），`gather(return_exceptions=True)` 会把子任务的取消**吸收**成返回值，所以收集后显式重抛。
  - **未知/被禁/未实现的名字不写行**：`namespace`/`kind` 是 NOT NULL CHECK 列，注册表对这些名字一无所知——编一个值就是把审计键写脏，而拒绝本身已经到达模型与事件流。

- **验证**：**43** 条 dispatcher 用例 + repo 生命周期 2 条 + DDL 守卫 2 条 + loop 透传 1 条 = 48 条新增，`app/tools/dispatcher.py` **100%** 覆盖（`base.py`/`registry.py` 仍 100%）。验收三条之外另钉：peak 计数与墙钟上界双断（只断墙钟会在慢机器上假绿）、段间屏障、spec ceiling 与 config 谁赢（两个方向各一条）、UTF-8 边界、artifact 复用（故意让 handler 存的字节与返回文本**不同**——内容寻址会让重复 spill 得到同一 id 从而看不出问题）、两步 CAS 幂等、`cancelled` 终态、被拒永不 `running`、gate 坏了 fail closed、跨批次重放 call id 只答一次、`tool_call.status` 值集 == DDL。**顺带查出并修掉两处既有缺陷**：`ToolCallRecord.started_at` 把 NULL 读成字符串 `"None"`（T2.4 遗留，正是 T6.2 让这列可为 NULL 才暴露）、`truncate_text` 的 omitted 少算了被解码丢掉的那半个字符。**23 条变异全被杀**（首轮 22 条里有 4 条存活：两条是变异目标写错、两条是真测得不够弱——补强后逐条重跑确认）。分层守卫改为**分文件**：`app.db` 只在 `base.py`/`registry.py` 里禁（它们的价值就是纯函数），dispatcher 按 T6.2 的任务文本必须写库；禁 `subprocess`/`socket`/`platform` 与回指运行时层这两条全包生效。全仓 `make test` **1515 passed**、`make lint` 全绿（config-check 0 error、`gen-ts-check` 无漂移——本片不动线格式模型）。

- **交下去的账**：T6.8 接线时把 `tool_call.args_json` 换成校验后的规范 dict（现在留 `{}`，模型原文在 assistant part 里已有）；M7 若要 `ask`，`GateDecision.effect` 加一值并把行停在 `pending`；M12 的 PreToolUse `modify` 需要 gate 之外另一个接缝（`updated_input`）。

### M6 T6.3：沙箱接缝 + FakeSandbox + 预烘焙镜像与构建入口

- **任务要求**：`sandbox/base.py` + `FakeSandbox` + `settings.sandbox` 限额消费 + `sandbox/image/Dockerfile` + `make sandbox-build`；默认 `network_mode: none` ⇒ 镜像自带内置工具要用的全部工具链。验收：FakeSandbox 单测；`@pytest.mark.docker` build+exec 回显；坏 mirror 构建报错指名失败的源；`none` 档下工具链全跑通（任何步骤依赖运行期联网都算缺陷）。

- **范围决定（开工前用户选定）**：① 预烘焙 Python 包只收 `requests`/`httpx`（精确钉版），pandas/科学栈按 §1.2 宁缺勿滥不装；② 本切片**不含** `LocalSandbox`——§4 sketch 列了三个实现，但 T6.3 任务文本只点名 FakeSandbox，Local 的消费者是 dev 装配，随 T6.4/T6.8 落地；③ docker 用例默认排除（`make test` 只跑 `-m 'not live and not docker'`），`make test-docker` 显式跑——hermetic 纪律沿用 `live` 的先例，无 daemon 的机器必须能绿。

- **实现口径**：
  - `base.py` 只有接缝与消费，**没有任何 docker 代码**：`Sandbox`（runtime_checkable Protocol，ensure/exec/release）、`ExecResult`（stdout/stderr 是**全量**捕获，截断属工具层的 `max_result_bytes`+spill——只有工具知道哪一半对模型有价值）、`SandboxInfo.created`（建/复用是 T6.4 重启对账的可观测面）、`SandboxLimits.from_config`（memory→bytes 与 image 解析的唯一落点，§8.10b 的 sizing 规则、config-check、容器 flags 从此读同一份数）。超时约定钉成常量 `TIMEOUT_EXIT_CODE=124`（GNU timeout 同值，T6.6 翻译时 shell 层与接缝层同一个含义）。`sandbox_limits(snapshot)` 结构化读 snapshot，不给 `app.sandbox -> app.config.snapshot` 造边。
  - image 真相顺序：`settings.sandbox.image_tag` > env `SANDBOX_IMAGE` > `DEFAULT_SANDBOX_IMAGE`，`image_source` 随带审计。构建与运行共用 `resolve_sandbox_image`，`make sandbox-build` 产出的 tag 和容器要起的 tag **不可能分叉**。
  - `FakeSandbox` 按"接缝合同的参考实现"写而不是 dict mock：内置 `echo/true/false`、显式 `stub`（静态结果或 async callable）、**未 stub 的 argv 响亮地 127**（测试意外走到没准备的命令时绝不静默成功）；超时路径用真 `asyncio.timeout` 且用例断言 stub 确实收到 `CancelledError`——这就是 T6.4 必须以"杀进程组后回报 `timed_out`"兑现的同一合同；容量闸按 §8.10b 形状先行（拒绝**增长**、放行复用），T6.4 换成 `SandboxCapacityError` 子类即可；`exec` 拒绝在 `ensure` 之前发生（exec 不是懒 ensure——调用方必须显式过容量闸）。
  - `build.py` 是纯函数（模块内守卫断言不含 `subprocess`/`asyncio`）：`compose_build_plan`（优先级 CLI 覆盖 > settings.sandbox > Dockerfile 默认；空串覆盖=显式要求上游默认，区别于"没传"）与 `describe_build_failure`（apt / pip / registry 三类指纹）。失败模式的正则**刻意不做行首锚定**——buildkit 每行都带 `#5 1.234 ` 前缀，锚定行首的写法只对粘贴版日志成立，对捕获输出必然落进兜底文案；docker 套件用真实输出钉这条。
  - `scripts/sandbox_build.py` 走与 `config dump` 同一装配路径（缺 OPENAI_API_KEY 的机器上构建会被装配拒绝——镜像是评审过的部署产物，与配置同一条 fail-fast 线，脚本不为构建开第二套配置读取）；`sandbox/image/Dockerfile` 的 ARG 名与 settings 字段一一对应。
  - Dockerfile 细节：apt 源替换先 `-security`/`-backports` 后主档（顺序即正确性），mirror 根用 sed 前先转义 `&`/`\`；基础镜像默认 `python:3.13-slim`；非 root `agent`(uid 10001) + `/work`；system 级 `git safe.directory='*'`（bind mount 属主 ≠ 容器 uid，信任边界是沙箱本身）；pip 精确钉版。
  - `ToolContext.sandbox` 维持 `object` 注解：协议已存在，但 tools 层守卫禁止 `app.tools -> app.sandbox`，接缝保持结构化，docstring 改为指路 `app/sandbox/base.py`。

- **验证**：单测 61 条（base 29 + fake 19 + build 13），`app/sandbox/**` 四文件 **100%** 覆盖。docker 套件 17 条（`make test-docker` 全绿）：镜像构建 + `echo` 回显、非 root uid、`/work` 可写、`--network none` 下第 2 节工具链 10 项逐个通过、出网与 DNS 确实快速失败（不是挂起）、**真实坏 mirror**（`.invalid`）构建失败且诊断指名 `settings.sandbox.apt_mirror` 与主机名。Dockerfile 的两条易错口径都有注释锚点（apt 替换的 sed 定界符与替换串转义；Debian `fd-find` 二进制名为 `fdfind`，镜像补 `fd` 软链），docker 套件逐条对着真实构建验证。`make sandbox-build` 真跑通并重建 `vanilla-agent/sandbox:latest`。全仓 `make test` **1576 passed**、`make lint` 全绿（config-check 0 error、gen-ts 无漂移——本片不动线格式模型）。

- **交下去的账**：T6.4 `DockerSandbox` 必须兑现 FakeSandbox 钉住的观察面（超时=杀进程组后 `timed_out`+124、ensure 幂等/`created`、容量 `SandboxCapacityError`、exec-before-ensure 拒绝），并落地 env allowlist 基线与 label 对账；`docs/sandbox.md` 第 2 节的清单是长期合同——T6.5–T6.7 每落一个内置工具，若它需要新组件就走文档第 6 节的五步动作；docker 套件要不要进 CI 属 M13 部署门槛决定。

### M6 T6.4：DockerSandbox —— label 对账、三档网络、容量/LRU、启动探测

- **任务要求**：`sandbox/docker.py`：ensure（复用/创建：label、cap-drop、no-new-privileges、限额、tmpfs、非 root user、`--network` 按 `network_mode` 三档）、exec（argv 直传、env 净化、超时 kill）、release、lifespan reconcile（孤儿容器+孤儿网络清理 + idle TTL + `max_live_containers` 计数与 LRU）。验收：复用命中、超时 kill、跨用户文件不可见、重启对账同容器；网络三条硬断言（B 够不到 A 的容器 IP；internal 出网失败；none 连网关都连不到）。

- **范围决定（开工前用户选定）**：① **本切片不接 main.py**——探测/装配/housekeeping 挂进 lifespan 属 T6.8（今天没有工具消费者，接了会让无 docker 的开发机与全套 HTTP 测试起不来，且降级开关与 ADR-005 的 fail-fast 冲突）；② **容量语义**：ensure 满员只拒绝增长（`SandboxCapacityError`→将来的 429），LRU 只在 reconcile（idle 回收 + cap 调小后的收敛），不抢占他人活容器；③ **reconcile 驱动**：启动对账 + 后台周期任务（start/stop 成对，形状同 SighupReloader；周期 clamp(idle_ttl/2, 15..300)s），纯按需会在低流量部署让超期容器永存。

- **实现口径**：
  - **argv 组装全是纯函数**（`compose_run_argv`/`compose_exec_argv`/`resolve_container_cwd`/`user_network_name`/`container_user`），单测逐 flag 钉死安全面（`--cap-drop ALL`、`no-new-privileges`、`--memory` 字节值、`--pids-limit`、`--tmpfs /tmp:size=512m`、`--pull never`、label 双键、bind mount 只挂本用户目录且 CSV 守卫拒绝含逗号路径）；类只执行与记账。`--` 在 GNU timeout 里必须放 DURATION **之前**——放后面会把 `--` 当命令执行（真实构建里被 docker 用例抓到）。
  - **`--user` 映射 workspace 属主 uid**（root-owned 目录才退回镜像 10001）：ADR-006"同一份字节"要求容器写的文件宿主 fs 工具直接可读写，钉在跨用户文件用例的 `st_uid == os.getuid()` 断言上；跨用户隔离靠**只挂本目录**，不靠 uid。
  - **超时是双保险**：容器内 `timeout(1)`（TERM→2s→KILL）为主——杀客户端不杀容器内进程，泄漏会攒到 `--pids-limit` 毒死后续 exec；外层 watchdog（timeout+10s）只治卡死的传输。观察面与 FakeSandbox 合同一致：`timed_out`+124。124 的歧义（命令自返 124）写进 docs/sandbox.md 第 5 节。
  - **docker 传输失败的判别**：daemon 错误按版本不同落在 rc 1 或 125，所以按 **stderr 首行**匹配 daemon 短语（后续行里的同文本不算——命令自己的输出共享这条管道，不能伪装成接缝失败）；`rc==125` 兜底。
  - **label 而非名字**：复用/重启对账/housekeeping 只认 `agent.vanilla.sandbox=1` + `agent.vanilla.user=<id>`，测试 teardown 也按 label 清场（泄漏的容器会毒死下一条用例的容量计数，所以是正确性的一部分）。网络名 `va-net-<sha256[:12]>`：跨进程确定、不泄原 id、charset 安全。
  - **reconcile**：boot 用 label 收养（adopted 报告带 user，"重启对账同容器"= adopt 后 ensure created=False 且 ref 相同）；每轮 idle TTL 扫（**只扫非 live**——session 持有的容器不能被 TTL 剪，否则违背长生命周期承诺）、cap 超限按 (live 后置, last_use 升序) 收敛；孤儿网络用"容器 label 反推所需网络名"的纯函数关系判定，不解析 docker 的网络列形状。housekeeping 的 daemon 抖动只 warn 不杀循环。
  - **探测的有意偏离**：`none` 档不探测 bridge/`--internal` 能力（不为永不使用的能力拒启动，硬化的 daemon 可能本就禁 network create），其余照 ADR-005 fail fast；镜像缺失指名 `make sandbox-build`。FakeClock 下 housekeeping 会烧虚拟时间，所以周期任务只做 start/stop 幂等断言，回收语义全部走直接调 reconcile 的用例。

- **验证**：单测 34 条（argv/守卫/JSON 双形状/label 解析/redact/transport 判别/协议 conform），docker e2e 19 条 + T6.3 的 17 条 = 全套 36 条全绿（`make test-docker`）：复用命中、release 后 exec 拒、**新对象 reconcile(boot) 收养同一容器**、容器被外部 `rm -f` 后 exec 抛 daemon error、超时 8s 内返回且容器内进程表干净、跨用户文件互不可见+宿主属主=服务 uid、`none` 无网络对象且出网/DNS 快速失败、internal 档 `Internal=true`+跨用户容器 IP 不可达+出网死、per_user_bridge 每用户独立网且永不 `bridge`、容量拒绝增长（复用不拒）、cap 调小后 LRU 收敛只剪最闲的 idle 者、idle TTL 收养与回收（FakeClock）、boot 清孤儿网络、probe 三态。`app/sandbox/docker.py` 91% / 包合计 95% 覆盖（未触达行：watchdog 兜底与 housekeeping 循环体，需杀 daemon/杀时钟才能进）。全仓 `make test`/`make lint` 见下条 flake 说明。

- **发现并登记的既有 flake（非本片引入）**：`test_api_stream.py` 在全套件顺序跑时偶发挂死（单进程 ~100% CPU、SIGINT 不可打断）或 cancel 终态竞态；**单文件重跑也会偶发挂死**（并非套件顺序特异），且在 T6.4 前后两个提交树各复现（前树全量 3 连跑第 3 次挂；本树全量 6 跑 3 挂 1 竞态 2 绿 + 单文件 7 跑 1 挂；其中一次全量挂死与上一会话遗留的孤儿进程并存）。已登记 `plan.md` §13.2-Q11，定位与护栏归 T6.8（它要动同一条 recorder/hub 唤醒路径）。本片验证因此以"多轮全绿 + flake 归因到既有文件"收口，不掩盖。

- **交下去的账**：T6.8 = boot probe + Runtime.sandbox + housekeeping start/stop 接 lifespan + 429 映射（`SandboxCapacityError` 文案已按可展示写）；T6.6 的 bash 工具消费 `exec` 的 cwd/env/超时观察面（124 翻译在 T6.6）；`container_ref` 目前取短 id——若 M13 加审计视图要全 id，接缝类型加字段而不是改语义。

### M6 T6.5：workspace 文件工具（`tools/builtin/fs.py`）

- **任务要求**：`builtin/fs.py`——read_file(offset/limit/行号)、write_file、edit_file(str_replace 精确 + 唯一性)、delete/move（仅 workspace 内 + 默认 ask），host 侧 realpath。验收：diff 正确、str_replace 不唯一拒绝、越界拒绝、二进制/编码检测。

- **范围决定（开工前用户选定）**：① **连 `list_dir` 一起做（六个工具而非任务文本里的五个）**——同为 host 侧 workspace 读、与其余工具共用同一套 realpath 接缝，不做的代价是 T6.6 落地前模型无法列目录；glob/grep 仍归 T6.6。② **写盘用原子替换**（目标同目录建 `O_CREAT|O_EXCL` 临时文件 → `os.replace`），并先 lstat 拒链接：崩溃/取消不会留下半截文件，而 rename 本来就不穿过符号链接——比"就地截断写 + O_NOFOLLOW"更强，代价是"目标本身是链接"从"顺着写"变成**明确拒绝**（与 T3.5 的策略一致）。③ **四个写工具实现落地，但 `config/tools.yaml` 缺省仍 `enabled: false`**（T1.5 决策不变）：M7 之前没有 ask 通道，开放注册语境下"能不能改 workspace"必须是运维逐工具的显式动作。
  另有一处自主裁定：`truncate_text` 从 `tools/dispatcher.py` **移到 `tools/base.py`**（dispatcher 再导出，既有 import 不破）——文件工具自己按行收预算时需要同一条字节算术，两处真相的坏味道是"截断标记里的数字加起来不等于总数"。

- **实现口径**：
  - **路径有第三种概念，不是一种**：读走 target containment（realpath 必须在根内）；写走 target containment + 链接拒绝 + tmp/rename；rename/remove 走 **entry containment**（只证父目录在根内，末段绝不 follow）。第三种是 T3.5 少掉的那半：`delete_file` 遇到指向 `/etc` 的链接必须能删掉**链接本身**（它不碰根外字节），沿用 target 检查就会把 agent 卡死在自己刚造出来的坏链接上。`WorkspacePaths.lexical()` 是入口，用例两侧都钉：逃逸链接的 delete/move 允许且宿主文件完好；链接当目录用（`out/a.txt`，`out` → 根外目录）被拒。
  - **host 侧 = ADR-006**：工具与容器 `/work` 是同一份字节，所以本片一行沙箱代码都不碰（`app.tools -> app.sandbox` 是守卫禁边），没有容器的开发机照样跑通六个工具。
  - **文本策略写死并说明**：只认 UTF-8；前 8 KiB 出现 NUL ⇒ 拒（指向 bash 的 file/od）；解码失败给出**字节偏移**（`iconv` 要的就是它）；扫描/载入上限是具名常量 4 MiB——超限时 read 说"文件更大、用 offset 续读"，edit **拒改**而不是改一半。BOM 与 CRLF **原样保留**（匹配时忽略 BOM、写回时补回去），否则一次"没改任何东西的 edit"会悄悄改掉用户没提到的字节；被扫描边界切断的半个多字节字符容忍（那是我们的读边界不是文件的错），真正的坏字节照报。非规则文件（fifo/device）先 `S_ISREG` 再 open——容器也会写的 workspace 里一个 fifo 能把这次调用挂到工具超时。
  - **read_file 的预算与续读是个合同**：行号绝对 1-based，`offset` = "跳过几行"；输出预算取本调用的 `max_result_bytes`（留 256 B 给解释性 note；预算不足四个 reserve 时就不留，让 dispatcher 的 spill 说话）。被字节预算截断的那一行，给的 offset **跨过它**——一行不能内部分页，说"回同一个 offset"等于给模型一个永远返回同样前缀的死循环。
  - **edit_file 的唯一性按 `str.replace` 的语义计数**（左起非重叠），于是"计数 / 列出的行号 / diff 里真的改了几处"三者不可能互相打脸；0 命中附带 CRLF 或空文件提示（最常见真因）；不唯一列前 8 个行号；`old_string == new_string` 直接拒（不然白付一次写 + 一次 diff）。diff 是 `difflib.unified_diff` + 自算 `+N −M`，并在本片内收进结果预算：diff 是模型自证改对的证据，被 dispatcher spill 成 marker 就没意义了。已知形状差异成文（difflib 不发 git 的 `\ No newline at end of file`）。
  - **拒绝文案是产品面**：每条都说"下一步用哪个工具"（越界 ⇒ 相对路径写法 + `/work` 只是容器的拼法；是链接 ⇒ delete_file；是目录 ⇒ list_dir）。内核错误只取 `strerror` 加一张具名 errno 建议表，**绝不 `str(exc)`**——那会把宿主绝对路径写进 transcript 并此后进每一次重放（§8.6）；有一组用例把"任何回答不含 host 路径 / `workspaces/` 字样"钉成六工具 × 多输入矩阵。
  - **spec 层零特权**：fs specs 不声明 timeout/result 上限（声明低于 `tools.yaml` defaults 的值会让每次启动刷钳制 warning）；`concurrency_safe` 只给两个读工具，四个写工具 `destructive=True` ⇒ M7 落地后"默认 ask"就是 §5 写好的姿态而无需再改代码；`BUILTIN_TOOL_SPECS` 是 T6.8 装配的唯一入口。
  - **每个操作在 `asyncio.to_thread` 里跑**（与 `db/artifacts` 同一做法）：都是小阻塞 syscall，不该占着事件循环；`_answer` 是三族异常的单一翻译点（`_Fault` 已是文案、`WorkspacePathError` 补回相对写法、`OSError` 走 errno 表），其他异常照旧上抛——bug 不许伪装成工具结果（T4.4 口径）。

- **验证**：`tests/unit/test_tools_fs.py` **147 passed**，`app/tools/builtin/fs.py` **100%** 覆盖；`test_workspace_paths.py` 新增 19 条（现 54，`paths.py` **100%**）；`test_tools_base.py` +1（re-export 同一性）。计划四条验收各有专组：diff 逐字节断言（含 `@@` 头与 `+N −M`）、str_replace 不唯一（计数 + 行号 + 断言文件字节未变 + 提示 replace_all）、越界（六工具 × `..`/绝对/`/work/`/空串/链接逃逸矩阵，并断言宿主文件与另一用户目录都不可达）、二进制与编码（NUL、非 UTF-8 偏移、BOM、CRLF、fifo、扫描截尾）。接缝侧另有：经真 `ToolDispatcher` 跑 read/edit 落 `tool_call` 行（`kind`/`namespace` 断言）、deny gate 下写工具一个字都不改且 `started_at` 为 NULL、两个 read 同批真的重叠（证明 specs 的并发位与 dispatcher 的段语义接得上）、4 MiB 长文件走 read 时不产生 artifact（自预算优先于 spill）。守卫：T6.1 的分层守卫改为**递归遍历 `app/tools/**`**（子包由本片开出），另加 AST 守卫钉"模型给的字符串永不直接进内核、本模块不 join 路径、不碰 shutil/subprocess"。**变异自证 20 条全被杀**（首轮两条存活：一条是变异锚点写错没真的改动语义，一条是真测得弱——EISDIR 的内核文案也会让"是目录"断言通过，于是改成断言工具自己的句子并重跑确认）。全仓 `make test` **1779 passed**（37 条 docker/live deselected）、`make lint` 全绿（config-check 0 error、gen-ts 无漂移——本片不动线格式模型）。注意 `test_api_stream.py` 的既有 flake（§13.2-Q11）本轮仍偶发命中（挂死时单进程 98% CPU 空转），归 T6.8 定位，不掩盖也不记在本片账上。

- **顺带更正的文档事实**：`config/tools.yaml` 与 `app/api/capabilities.py` 原先写"内置工具还没有任何实现"——现在六个有了实现，两处改为说明"文件工具已实现、其余待 T6.6–T6.7/M8–M10"，并把 `capabilities` 的 `requires_approval` 与 spec 的 `read_only` 加了一条一致性用例（表要等 T6.8 才删，中间这段时间两处不能各说一套）。

- **交下去的账**：T6.6 的 bash/search 与本片共用同一份 workspace 字节——并发正确性由 dispatcher 的段保证（fs 写与 bash 都是 `concurrency_safe=False`），别让"沙箱内改了文件"与"host 侧正在原子替换"重叠；T6.8 把 `BUILTIN_TOOL_SPECS` 接进 `ContextBuilder(tools=…)` 并删掉 `TOOL_METADATA`；M7 要决定 `move_file` 的 `"src -> dst"` 在 pattern 语法里怎么匹配（两侧都保留就是为它留的）；开放写工具是 `tools.yaml` + `permissions.yaml` 的一对改动，单独改一边只会得到"catalog 里没有"或"每次 ask"。

### M6 T6.6：容器内工具 —— glob/grep/bash（`builtin/search.py`、`builtin/shell.py`）

- **任务要求**：`builtin/search.py`（glob/grep 沙箱内 fd/rg，输出限量）+ `builtin/shell.py`（bash：默认 ask、cwd 持久、env 净化、硬超时）；默认 `none` 档必须把网络类失败翻译成人话（`ENETUNREACH`/`EHOSTUNREACH`/`EAI_AGAIN`/DNS），tool result 里给"沙箱无网络 + 怎么开"而不是裸 traceback。验收：FakeSandbox argv 断言 + docker e2e（`git status` 类命令）+ 网络失败翻译用例。

- **范围决定（开工前用户选定）**：① **`config/tools.yaml` 不动**——bash/glob/grep 保持 `enabled: true`（现状），意味着 T6.8 接线当天 bash 对所有注册用户可用（M7 之前没有 gate），唯一的收紧手段是显式改 `enabled: false`；本片的 specs 用 `destructive=True` 声明默认 ask 姿态，等引擎落地即生效。② **`ctx.sandbox is None` 时响亮拒绝，不降级**：不做"退回 host 侧纯 Python glob/grep"，因为一个结果集会随运行位置变化的搜索，事后无法回答"为什么没搜到"。③ **cwd 按 thread 记账 + `EXIT` trap 尾巴探测**（不是 per-run，也不是每次显式传 cwd）：`exec` 每次都起新进程，容器记不住 `cd`。④ **网络翻译三档都做，文案按档分**：`none` = 预期行为、`internal` = 刻意无出口、`per_user_bridge` = 真故障；同一句"没网"在三种配置下是三个不同的诊断。
  另有一处自主裁定：共享面抽成 `builtin/_exec.py`（拿沙箱、路径容器性、seam 拒绝翻译、网络分类、输出限界、超时预算），三个工具共用一份判断，而不是三份各写一遍再慢慢分叉。

- **实现口径**：
  - **seam 是结构化的**：`app.tools -> app.sandbox` 是守卫禁边，所以 `_exec` 用 Protocol 读接缝、并用**异常类名**识别 `SandboxCapacityError`/`SandboxDaemonError`/`SandboxError`。这是分层规则的代价，付在一处而不是三处；`ToolContext.sandbox` 保持 `object` 注解。非沙箱形状的对象抛 `ToolContractError`（装配 bug 不许伪装成工具结果），`None` 才是可读拒绝。
  - **`ensure` 每次调用都做**：命中是内存表查（docs/sandbox.md §5），而容量闸就在 `ensure` 里——跳过它等于绕过 §8.10b 那道门。
  - **argv 直传 + `--`**：pattern/文件名永远是参数而不是选项（容器侧 `exec` 不经 shell，T6.4）；搜索二进制 `fd`/`rg` 是镜像预烘焙的，`app.tools` 自身禁止 `subprocess`——**Agent 能执行的代码只在容器里**这条，靠这两个约束同时成立。
  - **确定性**：`rg --sort path`（默认并行遍历会换顺序）、`fd` 结果在本层排序、输出路径去掉 `./` 前缀。glob 的 `--max-results` 要的是请求量的五倍（下限 1000、上限 20000），因为 `fd` 从并行遍历里挑 N 个是无序的——先要够、再排序、再截断，并诚实说明"停在 1000 个文件"。
  - **rg 行的三种形状分开解析**：`path:line:text` / `path-line-text`(context) / `path:count`，用两个锚定正则而不是"看有没有冒号"——匹配文本里带冒号是常态（`x: dict`），按冒号猜会让 context 行冒充文件、让 `files` 计数虚高。
  - **bash 的两道超时是嵌套的**：内层容器 `timeout(1)` = `min(limits.timeout_s, bash.hard_timeout_s, 模型请求) - 1s`，外层 dispatcher 预算兜底。内层必须赢：杀 docker 客户端不杀容器内进程，泄漏会堆到 `--pids-limit` 把后续 exec 全毒死（docs/sandbox.md §5）。模型的 `timeout` 只能缩短不能突破。
  - **env 净化在两层**：工具只给 `TERM=dumb`，`DockerSandbox` 另有自己的白名单（`LANG/LC_ALL/TZ/TERM`），其余丢弃——provider key 走的是 snapshot，永远不在这条路径上。
  - **cwd 记账**：`trap 'printf "\n<marker>%s\n" "$(pwd -P)"' EXIT` + 按 `(user, thread)` 存进程内；marker 由 `run_id:call_id` 派生（既不可被命令伪造，又能让单测精确复现 argv）。无尾巴＝解析失败＝什么都没跑，旧值继续有效；目录落到 `/work` 之外则重置（文件工具看不见那些路径）。表有 LRU 上限——开放注册下一个无界的 `(user, thread)` 字典就是接了登录入口的内存泄漏。
  - **拒绝文案分三类**（`SandboxFault` / `WorkspacePathError` / `OSError`）且都不带宿主绝对路径（§8.6）；127 特别指向镜像清单（"装不了包"是 `none` 档最常见的误解），信号死亡翻译成 `killed by signal N`。
  - **网络翻译只在识别到网络形状时折叠 traceback**：非网络失败（agent 自己脚本的 bug）保留原始 traceback——静默改写命令输出比多留几帧更糟。

- **验证**：单测 `test_tools_exec.py` **55**、`test_tools_search.py` **44**、`test_tools_shell.py` **33**，三个新模块 **100%** 语句覆盖；docker 套件新增 `tests/docker/test_tools_sandbox_e2e.py` **17 条**（`make test-docker` 全绿）：真实 `git init/add/status`、cwd 跨两次调用持久、`cd /tmp` 被带回 `/work`、缺失命令指向清单、`sleep 60` 在 3s 预算内被杀且 `/proc` 里无残留、退出码与 stderr 分段、输出限界、`fd`/`rg` 对宿主写入字节的真实结果（含跨目录、`glob` 过滤、`fixed_strings`、无命中＝答案而非失败、指向他人目录被拒）、ADR-006 同一文件三种视图一致（glob→read_file→cat）、`none`/`internal` 两档的网络翻译（断言含指引且**不含** `Traceback (most recent call last)`）、非网络失败保留 traceback。**变异自证 22 条全被杀**（首轮一条存活：`_head_of` 的 `startswith("-")` 守卫其实是冗余逻辑——`--` 本来就没有冒号；顺手把它换成正则形状判定，顺带修掉"文件名以 `-` 开头就被当 context"的真缺陷，再补形状用例）。全仓 unit **1914 passed**、docker 套件 **53 passed**（`make test-docker`：T6.3 17 + T6.4 19 + 本片 17），`make lint` 全绿。`make test` 的单次全量跑仍会撞上既有 flake（§13.2-Q11 的 `test_api_stream.py` 挂死，两次分别卡在 240s/700s 被杀），因此本片的全绿是在两段跑里确认的：排除该文件 **1898 passed**，单跑该文件 **16 passed**——归因与护栏仍属 T6.8，不记在本片账上。

- **顺带修掉的两处**：`bash` 传 `cwd="."` 被误判为"目录不存在"（`inside_path` 把根归一成 `""` 后又被二次 resolve 拒掉）——`_dir_exists` 改为只认已经证明过容器性的相对路径；`fold_traceback` 原来只折叠**最后**一段 traceback，而 urllib 的 `URLError` 是从 `gaierror` 链出来的两段结构，docker 用例直接把它抓了出来，现改为逐块折叠。

- **交下去的账**：T6.7 的 `http_fetch` 是 host 侧工具，别顺手复用 `_exec`（那条路必须经过容器边界之外，allowlist/SSRF 是它自己的接缝）；T6.8 接 `BUILTIN_TOOL_SPECS` 时要把 `DockerSandbox` 注入 `ctx.sandbox`，否则三个工具一律回"没有沙箱"（这是有意的 fail-closed，但装配漏了就会表现为"工具坏了"）；M7 需要 `bash` 的 `ask` 语义时，接缝是 `GateDecision.effect` 加一值 + 行停在 `pending`（T6.2 已留），而 `permission_target` 已经把命令原文交出去了（`bash(git *)` 这类规则可直接匹配）；bash 会话表的清理钩子留给 thread 删除（`ShellSessions.forget`）与 T13.x 的运维视图。

### M6 T6.7：host 侧网络工具 —— `builtin/net.py` 的 http_fetch

- **任务要求**：`http_fetch`（host 侧、SSRF 校验、**域名 allowlist 来自 `tools.yaml`**、大小/重定向/超时、HTML→文本粗提取）。allowlist 是沙箱网络放宽后仅剩的应用层控制点，但它管不到容器内的 `curl`——这个不对称必须写进 `docs/`，不能让文档暗示"http_fetch 有 allowlist ⇒ 出网受控"。验收：单测钉住 私有地址/元数据 IP/非 http scheme/allowlist 外域名被拒 + 本地 fixture 正常抓取；docker e2e 把"容器内可直连白名单外主机"记录为**已知不对称**（非缺陷）。

- **范围决定（开工前用户选定）**：① **两段校验、不钉 IP**——先解析并校验全部地址、再按原域名发请求（httpx 会二次解析）；权衡后不在本片做"把连接钉到已验证 IP"（Host 头 + `sni_hostname` 重写法），残留的 rebinding TOCTOU 窗口写成合同条款（docs/sandbox.md §6"已知残余"）：可参与竞态的只有运维已放行域名的 DNS，攻击面被 allowlist 本身界住。② **`*.example.com` 覆盖 apex 及全部子域**，裸条目只匹配该主机——运维对"这条线以下放行"的直觉优先于 DNS 通配的"不含 apex"语义；比较用小写/去尾点/IDNA 归一化的主机名。③ **超限截断返回 + 标记**（流式读到 `max_response_bytes` 即断），与 dispatcher 的 spill/truncate 姿态一致，模型至少拿到开头。④ **不对称取证走 `internal` 档 + 宿主网关**：宿主测试进程起 HTTP server 绑 `0.0.0.0`，容器（无出口）经该 per-user 网络的网关 IP 直连成功——不依赖真外网，且"同网段可达"恰好就是 §12 说的内网 pivot 形状；同一地址 `http_fetch` 在 host 侧必须拒绝。

- **实现口径**：
  - **不复用 `_exec`**（那是容器接缝，allowlist/SSRF 是 host 侧自己的规则，progress r3.48 已预告）。五道闸按序全部**在发出请求之前**：空 allowlist 全拒（fail closed，T1.5 缺省）→ 仅 http(s) 且 URL 内嵌凭据直接拒（不剥离不转发）→ 归一化主机名过 allowlist → 地址闸 → 重定向逐跳重跑前四道。IP 字面量不走 DNS，但同样过地址闸——**`127.0.0.1` 被显式写进 allowlist 也照样拒**：条目命名"站点"，不是探测内网的许可（这条有单测和 docker 用例各钉一遍）。
  - **地址闸的两个真坑（本机解释器实测钉住）**：CPython 3.12 把 `224.0.0.0/24` 判成 `is_global=True`——所以"非 multicast 且 is_global"才是放行式；`::ffff:127.0.0.1` 必须先解 `ipv4_mapped` 再看类别，否则 AAAA 形状的环回从"看起来全球可路由"里漏过去。标签顺序也有讲究：loopback→multicast→unspecified→link-local（点名 169.254.169.254 元数据）→reserved→private，重叠区间取更准的名字。
  - **解析走 `loop.getaddrinfo` 而非 `socket`**：`app/tools/**` 全局禁 `socket`/`subprocess`（分层守卫），事件循环的解析器是同一个调用不带禁令 import，还天然落在线程池上（不变量#3）。DNS 失败的翻译放在 `_authorize` 而不是 `_resolve` 里——seam 替换 `_resolve` 时翻译仍然生效，测试与生产走的是同一条拒绝文案。
  - **归一化后的主机名写回出站 URL**（`copy_with(host=…)`，v6 补方括号）：httpx 会原样保留 FQDN 尾点，"校验的名字"和"连接的名字"必须是同一个 X。
  - **响应侧**：非 2xx 带状态码拒绝且不取正文；未声明/`text/*`/JSON 族/`+json|+xml` 后缀按文本，其余点名 content-type 拒绝（先拒后读，50 MB 的 PNG 一个字节都不过线）；声明字符集优先、未知字符集回退 UTF-8、`errors="replace"`（对 fetch 合法——它写不回任何文件，区别于 fs 的拒绝姿态）；HTML 用 stdlib `html.parser` 粗提取（script/style/head/svg 整段跳过、块边界→换行、连续空白归一、**产物无空行**——`</p><p>` 出两个标记但模型读段落不需要空行，也不该为标记噪声付 token）。
  - **结果形状**：头部行 `[状态 媒体类型 · 主机 · N 字节]`（重定向计数并进头部）+ 正文 + `…[注记]`；预算 = `limits.max_result_bytes - NOTE_RESERVE`，头部先占位，正文吃剩下的——被裁掉的不该是"我抓了什么"。untrusted 包裹归 loop（T6.8 的 `wrap_untrusted`），本层不重复声明。
  - **spec 姿态**：`ToolKind.NETWORK`、`read_only=False`（ADR-009：出网默认 ask，capabilities 表的 `requires_approval` 一致性用例钉住）、`concurrency_safe=True`、`permission_target = 归一化主机名`（与 allowlist 比较同一函数 `_normalize_host`——两处对"哪个主机"若各算各的，M7 会出现规则批了一个名、守卫查了另一个名）。
  - **依赖面变化**：`httpx` 从 dev 组升为直接 runtime 依赖（`mcp` 本来就传递引入它；app 代码从"不 import 任何一个 HTTP 客户端"变为"import httpx"，openai 的 `httpx2` fork 仍是测试专用——pyproject 注释同步）。`httpx.InvalidURL` **不是** `ValueError` 子类（本机实测），解析守卫不能只捕 `ValueError`——这条在 `_parse` 与 `permission_target` 两处都付了学费。

- **验证**：`tests/unit/test_tools_net.py` **74 条**、`app/tools/builtin/net.py` **100% 语句覆盖**。计划验收逐条：私有/环回/link-local/multicast/reserved/unspecified/v6-ULA/映射环回全表驱动拒绝 ✓（含"解析出的任一地址非公网即整条拒绝"）；元数据 `169.254.169.254` 指名句 ✓；非 http scheme 六例（含无 scheme、`data:`）✓；allowlist 矩阵（空表全拒、精确不点子域、通配含 apex、lookalike 后缀、大小写/尾点/端口、IDNA）✓；本地 fixture 正常抓取（MockTransport + 假 resolver 两个缝，全 handler 路径）✓；重定向逐跳重验（换域被拒且**第一跳之后无连接**、指向内网被拒、`max_redirects` 截链、302 无 Location、相对 Location、scheme 变更）✓；截断+标注、结果预算保头部、404/500 不带页面、空 body、字符集三态、传输错误三形（timeout/connect/其他）均为人话且不含 `Traceback` ✓。docker 侧新增 `tests/docker/test_tools_net_e2e.py` **2 条**（全套 docker **55 passed**）：`internal` 容器经网关直连宿主测试站点成功（hits 计数>0）＝不对称成立；同一私有地址 `http_fetch` 即使 allowlist 放行也拒绝且 hits **不动**＝两道闸各管各的。既有断言同步：`test_tools_exec.py` 的"九工具已实现"改十、unimplemented 聚合 warning 不再含 http_fetch、registry 目录含 http_fetch。全仓 unit **1989 passed**（本轮未撞 Q11 挂死，问题未定位故仍开放）；`make lint`（ruff/pyright/config-check 0 error/gen-ts 无漂移）全绿。

- **顺带更正的文档事实**：`docs/sandbox.md` 新增 §6（不对称的合同：五道闸、通配语义、rebinding 残余、"收紧任何一侧不影响另一侧"）,"加依赖"顺延 §7 并修内部引用；`config/tools.yaml` 的 http_fetch 注释从"归 T6.7"改为落地语义全文；`config/README.md` 缺省姿态条目补"allowlist ≠ 出网受控"一句；`docs/architecture.md` §8.4 的残余风险行加反向不对称（容器 curl 不受 allowlist 约束）与取证指针。

- **交下去的账**：T6.8 把 `BUILTIN_TOOL_SPECS` 接进 loop 时，`http_fetch` 无需 `ctx.sandbox`（host 侧），但结果必须走 `wrap_untrusted`——本层的头部行与正文都是数据；M7 的 `http_fetch(<host>)` 规则可直接匹配 `permission_target`，缺省 ask 已按 ADR-009 备好；IP 钉连（关死 rebinding 残留）若将来要做，改动点是 `_fetch` 的请求构造处 + docs/sandbox.md §6 同步删"已知残余"；`config-check` 可考虑对"allowlist 含私有 IP 字面量"给 warning（现在只在运行时拒，装配期看不见）。

### M6 T6.8：loop 接上 tools —— 失败分类、装配注入、沙箱生命周期与 Q11

- **任务要求**：`TOOL_CALL_*` 事件（args 增量→完成→结果）、tool message 回灌、失败分类；顺带装配注入 `DockerSandbox`/`BUILTIN_TOOL_SPECS` 并定位 Q11 flake。验收：ScriptedModelClient 发一次 `read_file` → 前端出现工具卡片与结果。

- **范围决定（开工前用户选定，三问）**：① **沙箱探测失败 = 降级但响亮**（不 reject boot）：`auto` 下探测不过 → 服务照常起、容器类工具逐次回答 `sandbox_unavailable`、日志 ERROR 指名原因；`required` 保留 ADR-005 原话（隔离或不活），`off` 连探测都不做。理由：daemon 例行重启不该把整个产品带下线，且这是 **fail-closed 的降级**——少的是能力不是保证，本来该在容器里跑的东西一个字节都不落宿主。② **`tool_call.completed/failed` 带上限的 `preview`**（否则直播卡片只能等 run 终态的 history refetch 才有结果，多轮 run 期间满屏"…done, 12k chars"）：全文仍在 `message_part`（+ 溢出时 artifact）各存一份，事件里的头部是**刻意的第三份**，上限换的是"边跑边看"。③ **失败分类做 `status` + 具名 `code`**（不是只加 status）：`code` 让审计与 UI 徽章不解析文本就能回答"哪一步被什么拦住"（T13.7 演练要的），而 status 必须与 `tool_call.status` 同集合——不然同一件事在 trace 与流上两种说法。

- **实现口径**：
  - **事件载荷是 pydantic 模型，不是手拼 dict**。`app/agent/events.py` 新增 `ToolCallStartedPayload`/`ToolArgsDeltaPayload`/`ToolCallOutcomePayload`，进 `scripts/gen_typescript.py` 的 WIRE → 前端拿到生成的类型。codegen 的既有裁定"生成器绝不发明生产者没有的形状"由此兑现：`Event.payload` 仍是 `Record<string, unknown>`（一个信封带二十种事件，做全量 discriminated union 不是本片的账），但**生产侧确实类型化了**，客户端类型跟着走。`started` 的 `call_id`/`name` 可空是刻意的：网关可以先用参数片段开一个 slot、id/name 后到（`TurnFolder` 要到折叠才强制两者齐），所以 loop 现在会在身份到达时**重发一次 `started`**，reducer 按 index 合并——旧代码一次性 `announced: set[int]` 会让那张卡永远显示"tool"，而它的名字其实就在这条流里。
  - **失败分类的边界是谁知道原因**：`ToolFailure` 21 个值按阶段分组（registry 的七个 / gate 的两个 / dispatcher 的六个 / loop 合成的两个 / handler 自己声明的三个），`LookupFailure` 三个名字与 `ArgsCode` **嵌套共用一份定义**（`Literal[Literal[…], …]` 在运行时与 `get_args` 都扁平化，实测钉住）——"工具被禁用"是一个事实，两处各写一个拼写就是两个真相。`ToolOutcome.__post_init__` 拒三件事：`ok` 与 `status` 不自洽、失败没有 `code`、非终态值（`pending`/`running` 是行状态不是结果）。**产出方可达性由用例钉**：`CODE_PRODUCERS` 把每个 code 指到具体模块并断言该源码里有这个字面量，加一个 code 不写产出方就红。`ToolResult.code` 只给了 pipeline 看不见的原因——本片只有 `_exec` 的接缝缺失（`sandbox_unavailable`/`sandbox_capacity`/`sandbox_daemon`/`args_invalid`），65 个内置拒绝点不动：文案是产品面，逐点写 code 的代价是三次里程碑的测试churn，收益是零信息增量。
  - **装配是两件东西、两条生命周期**：`ToolRegistries` **每配置代一次**（缓存 4 代）——每 run 重算会把同一批 finding 每条消息刷一遍（噪声会教人无视它，而这条信息本来只有一次机会被读到），而且 catalog 进 prompt，两次推导就得永远确定性才不影响字节；`ToolDispatcher` **每 run 一个**（带 run 的 identity、snapshot 与 `tool_call` 行）。registry 构建失败时**降级为空 catalog 而不是 500**：走到这里说明 `config-check` 没拦住我们的不变量与运维文件打架，此时"能聊、没工具、ERROR 指名版本"比"每个 POST 都炸"更诚实。workspace 目录在 step 9b（run 行建好之后）用 `asyncio.to_thread` 建，且是 `ensure=True`：容器的 bind mount 源不存在不会是"空工作区"而是一条 docker 错误。
  - **沙箱对象在 boot 里定生死、在 lifespan 里干活**：`Runtime` 是 frozen，所以"我们问了、答案是不行"必须在构造前决定；lifespan 在 `reclaim_dangling` 之后跑 `reconcile(boot=True)`（否则上次进程留下的容器不在 `max_live_containers` 账上，第一个用户替一次重启付容量拒绝）、`start_housekeeping()` 挂在运行循环上、关闭时先停它。reload 改限额是**写回同一个对象**（`SighupReloader.add_after_reload`，只在被接受的 reload 之后跑、失败不翻结论——与 audit sink 同一条规矩）：换对象会把活容器变孤儿，而 ADR-005 的长生命周期容器装着用户的 cwd/env；`network_mode`/`image` 变更**改不了已存在的容器**（docker 在 create 时定死），所以只影响此后新建的、并 WARNING 记一句"旧容器等 idle TTL 收"，不假装全面生效。
  - **`/capabilities` 删掉了 `TOOL_METADATA`**，行由 spec 派生（`description` 首句 + `read_only` → `requires_approval`）。副作用是六个"声明了但没实现"的名字不再出现在表里——这是对的：这个端点回答"我能调用什么"，六张永远回 `disabled_tool`/`unimplemented_tool` 的卡片回答的是另一个问题。为了让"表干净"与"文件说真话"同时成立，`tools.yaml` 里那六个改成 `enabled: false`，**并且 schema 的缺省也改成 disabled**（`_unimplemented_entry`）：fixture 树不带 `tools.yaml`，只改文件仍会得到"干净树报 6 条 warning"。守卫双向钉——默认 disabled 的集合 == 无 handler 的集合，两边都不许多。实现它的里程碑在同一行把缺省翻回 true，能力就不会在自己存在之前先被打开。
  - **`config-check` 补上 registry 交叉核对**（T6.1 留的 TODO(T6.8)）：超限的 per-tool 值、被启但无实现的工具，现在在 boot/reload 时就能看见，不必等到第一条消息。同一份 `ToolRegistry.build` 的结果喂两个面（运维改配置前、以及装配真正构建时），所以两处不可能各说一套。

- **Q11：三副面孔，各自定位、各自修、各自有回归用例**（详见 `plan.md` §13.2 第 11 条）：① **挂死不是事件中枢，是 `ProviderClients.aclose` 的活锁**——`while self._closers: await gather(*list(self._closers))` 靠 done-callback 摘成员，而回调排度、`gather` 面对全已完成的子任务**根本不挂起**，于是同一个 ready-callback 里无限重检一个这一轮没人能清空的集合，timer 一起饿死（SIGINT 因此打不断）。取证链：`faulthandler` 栈钉在 `assembly.py:318 → tasks.py gather`、四个 DB 线程空闲、挂死前建的 watchdog 任务**从未触发**、OS 采样 3.0s wall / 3.0s CPU（正好一核）。同文件的 `settle()` 用的是批处理形状、不会楔死——这是"同一个不变量在相邻两个方法里只有一个被守住了"的形状。修成 `settle()` 的形状。② **cancel 读回竞态**：`request_cancel` 写完位就返回，终态行由 run 任务稍后写；读走 WAL 只读池、写走单写者执行器，两者没有提交边界 → `POST /cancel` 用"仍在运行"回答自己刚做成的动作。修法是打断成功时有界等待终态（`DEFAULT_CANCEL_SETTLE_S`），**不是**把测试改成轮询——端点契约是 `status` 描述这个 run。③ 定位期间撞出第三副面孔：run 绑定的流偶发丢收尾帧——`_items` 的"读到终态行 + 没有 recorder 了"就 return，但终态事件可能在 replay 快照与检查之间提交、signal 本订阅者、并释放 recorder，于是丢掉**已经耐久**的行。修法：先看 `sub.signalled`（唤醒才是"还有耐久行"的证据，行状态不是）。④ 护栏按计划的口径落：**加超时、不加重试**，用 stdlib 的 `faulthandler_timeout`（零新依赖；`pytest-timeout` 的 signal 法在 callback 间空转时同样有效，但没必要为它加一个 dev 依赖）。

- **验证**：
  - **验收逐条**：`tests/unit/test_api_tools_e2e.py` **9 条**真栈 e2e（真 config/middleware/`RunManager`/`EventHub`/`ToolRegistry`/`ToolDispatcher`，只有 provider 是脚本）——`read_file` 的帧序（`started` → **两条** `args_delta` 拼成原文 → `completed`）、卡片字段（`status`/`code`/`chars`/`preview`/`artifact_id`）、`tool_call` 行与事件同源（`namespace=builtin`/`kind=read`/`permission_effect IS NULL`）、history 两侧成对、第二次请求里结果以 `<untrusted source="read_file">` 回到模型、信封逐帧一致（`id:` == `cursor`、`event:` == `type`、键集合闭合、游标单调无重）；失败分类四例各自钉住一个 code（`disabled_tool`/`sandbox_unavailable`/`args_not_json`+`args_invalid`/`unknown_tool`/`handler_error`），其中 `unknown_tool` 还断言**不写审计行**（无 namespace 可填，编一个会腐蚀审计键）；预算一例断言 `len(preview) <= TOOL_RESULT_PREVIEW_CHARS < chars` 且 history 里是全文。
  - **前端**：`reduce.test.ts` +3（denied 不塌成 failed、preview 与 chars 同时在场、身份后到时的二次 `started` 合并成同一张卡）、`messagerow.test.tsx` +5（成功卡折叠、失败卡展开并显示 code、denied 说 denied 不说 failed、"6 of 41902 characters"、历史与直播渲染同一形状）。`make web-check`（eslint + tsc + prettier + vitest **131 passed** + `next build`）全绿。
  - **变异自证 2 处，都被杀**：① 把 `aclose` 的 drain 改回 `while …: await gather(*list(…))`（且第一次改写误动了 `settle()`、暴露出这两个循环文本相同——按最后一处出现才命中）→ 线程 `join(timeout)` 未返回、用例报"又楔住了"；② 去掉 `RunManager.cancel` 的有界等待 → 新用例立刻失败（并复现出"读已关闭的 DB"这一挂死伴随症状）。活锁的回归用例**必须**在独立线程 + 独立循环里跑：同一循环内的 `wait_for` 救不了自己饿死自己的忙等，写成"显然的样子"会得到一个挂住的测试而不是失败的断言。
  - **全量门**：hermetic **1999 passed**（排除 `test_api_stream.py`）+ 该文件 **17 passed**，并把该文件**连跑 12 次全绿**（修复前是挂死 ~2/15、cancel 竞态 ~2/15、丢帧 1/15）；docker 套件 `make test-docker` **55 passed**（`_exec.SandboxFault` 的 `code` 改成必填，只有生产侧的四个 raise 点受影响——用例里没有任何一处自己构造它，所以无需同步，而拒绝文案的断言仍然逐字命中）；`make lint` 全绿（ruff/pyright 0 error/config-check **0 error**/gen-ts **无漂移，340 行**）。
  - **真 dev 跑通**（`make dev FAKE_PROVIDER=1` 的脚本路径 + 一个 scratch `--data-dir`，`SANDBOX_MODE=off`，curl 打 API）：`run.started{tools: 6}` → `tool_call.started{call_id,name}` → 两条 `tool_call.args_delta`（参数被切成两半，逐字符拼回原样）→ `message.completed{stop:"tool_calls"}` → `tool_call.completed{status:"completed", code:null, chars:163, preview:"1\tvanilla-agent dev fixture…"}` → 第二回合文本。`scripts/dev_fake_provider.py` 因此默认第一回合就调一次 `read_file`（`--no-tool-demo` 关掉），并把 `SANDBOX_MODE` 打进启动横幅。

- **顺带更正的文档事实**：ADR-005 的"启动探测不满足即 fail fast"改成三档姿态并把理由写进 `docs/sandbox.md` §5（含两处对 blanket 措辞的成文偏离：`none` 档不探测网络能力、`auto` 档降级不拒启动）；`.env.example` 说清 `ALLOW_LOCAL_SANDBOX` **只是被接受、没有任何实现**（此前那行注释写着"1 = 直接在宿主跑工具"，而 `LocalSandbox` 从未存在——一个承诺了不存在的逃生口的文档比没有更坏），并新增 `SANDBOX_MODE`；`config/tools.yaml` 六个未实现名字改 `enabled: false` 并写清各自随哪个里程碑翻回；`docs/architecture.md` §6.2 补工具事件的载荷合同（共用模型、按类型折叠会把 denied 渲染成 failed、`code` 与 `preview` 各自为谁存在）。

- **交下去的账**：**M7 接 gate 时 `GateDecision.effect` 加 `ask` 一值即可**——`ToolOutcome.status` 已有 `denied`/`cancelled`，`tool_call` 行停在 `pending` 的机制 T6.2 就留好了，前端徽章也已认这四个值；`code="denied"` 与 `permission_effect`/`rule_source`/`grant_scope` 是同一件事的三种投影，M7 别再加第四种。`preview` 与 `code` 都进 §8.6 的 redaction（sink 拥有），M7/M13 若把 preview 上限做成配置项，记得它同时是 event_log 体积旋钮。沙箱侧剩两件事：`sandbox_mode=off` 时 glob/grep/bash 的拒绝文案说的是"这个 build 没接沙箱"，而 `off` 是"这台机器刻意没有"——两者对模型是同一条指令、对运维是两件事，若将来要分开，接缝是 `ToolContext` 带一个部署事实而非改文案。`workspace` 表（`root_path`/`container_ref`/`container_state`）至今**没有生产者**：ADR-005 选了 label 做重启对账，写一行只能半真的状态（容器在跑而表说 absent）比不写更坏，所以本片刻意不写；真要它就得连带把 `container_state` 的迁移责任定下来（T13.x 的运维视图或 T6.x 的后续）。`EnvironmentInfo.os_arch` 仍为 `None`——补它要在 boot 读镜像 fact（`probe()` 手里就有），而 prompt 的这一段现在由 `sandbox.network_mode` 决定，没有arch也自洽。


### M6 T6.9：前端对话呈现收敛 —— 一次调用一行、一次提问一张卡

- **任务要求**：① 单次工具调用从开始到结束合成一张卡（折叠是一行，点开是参数与结果），历史里
  独立成行的 `role='tool'` 行不再自带卡片；② 一个用户问题的完整内容（多轮工具调用、每轮思考、
  最终回答）落在同一张卡里，到下一次用户输入才断。验收：纯函数单测 + markup 用例 + `make web-test`
  / `npm run build` 全绿，且**流式与刷新后的历史渲染同一张卡**。

- **落点与边界**：新增 `web/src/lib/transcript.ts`（纯函数层），`components/MessageRow.tsx` 退化为
  只管 markup，`components/ChatPanel.tsx` 的 `rows` 变成一次 `buildTranscript(messages, liveRuns)`。
  **service、SSE 事件契约、`lib/reduce.ts` 的折叠语义、codegen 全未改动** —— 分组与配对需要的东西
  早就在线上了：`MessageView.run_id`、`tool_call.payload.id` ↔ `tool_result.payload.call_id`、
  `message.completed.message_id`、`BubbleUi.turn`。规则放在纯函数层而不是组件里，理由与
  `reduce.ts` 同源：本仓库组件测试走 `react-dom/server` + 字符串断言（无 jsdom），而这里最难验的
  三条规则都是**行的序列**性质（一行跟着另一行、历史尾巴接在飞气泡），只有拿到数据结构本身才断言得动。

- **实现口径**：
  - **配对键只有 `call_id`**。id 由 provider 铸、loop 原样透传，所以历史侧与流式侧说的是同一个名字；
    位置匹配被明确拒绝——并行调用下 `tool_result` 的到达顺序与调用顺序无必然关系，按位置会把
    A 的答案写到 B 的卡上，"错得整齐"比"少一格"更坏。`tool_call` 卡片永远在（哪怕结果没到），
    结果只在命中时填进去；配不上的结果（历史页被 `HISTORY_PAGES` 截成前缀、或 `repair_history`
    把答案插在没读到的行后面）**挂到它前面最近的那个 turn**，实在没有 turn 才开一张无头卡：
    模型看过的东西不能因为前端读不到就消失。
  - **分组键是 `run_id`，但 user 行无条件断卡**。`app/agent/assembly.py` 给触发 run 的那条 user
    消息也打了同一个 `run_id`（幂等与重连要靠它对齐），所以纯按 `run_id` 分组的实现会把用户自己的
    气泡吞进助手卡片里 —— 这是本片唯一的"看起来对、实际错"的写法，用例专门钉住。同理，一个 run
    被 §4 的 `awaiting_input` 人工回复切成两张卡时，卡的键要带序号（它同时是 React key），且 run
    的终局结论只写在最后一张上。
  - **轮号用位置不用 `BubbleUi.turn`**。历史表没有 turn 列，只有事件载荷里有；用组内序号是唯一
    两条路径都能算出同一个标签的量（`thinking · turn 2` 在直播与刷新后必须说同一个数）。
  - **turn 的稳定键是 `messageId ?? bubble.key`**。终态帧触发历史重取时，同一轮从"来自 fold"变成
    "来自行"，键不变才不会重挂载、才不会把用户已展开的折叠区冲掉。叠上原有的 `message_id` 去重，
    `buildTranscript` 对"历史 + 在飞"混合输入的合并是原地续写而不是重排。
  - **主体是"最后一个说了话的轮"**，不是"最后一个轮"：多轮 run 里 turn 2 刚开、只吐了思考时，
    若按后者回答区会突然空掉。代价是最终回答开始吐字的那一刻，上一轮的中间文本会从主体移进
    折叠区 —— 一次移动，且方向正是读者预期的（新话顶上来）。
  - **折叠区的开合是派生值**：流式中展开、结束后全成功收起、有 failed/denied/cancelled 或断轮则保持
    展开。已知代价是流式期间用户手动收起会被下一个增量重开；改成"挂载时取一次初值"是一行的事，
    注释里写了，本片按选定口径保持派生。
  - **单卡不套折叠区**：一轮 + 只有思考 + 无工具的普通问答，过程区里只有那个 `thinking` 块，套两层
    `<details>` 是拿外壳描述外壳；这时直接把 `thinking` 块放在回答上方，视觉与 T5.5 之前一致。

- **验证**：
  - `web/src/lib/transcript.test.ts` **18 条**（纯数据）：调用与答案合一张卡、`ok:false` 走 failed、
    并行两调用逆序到达仍按 id 对上、孤儿结果挂前一 turn / 无 turn 时开无头卡、run 合卡、
    user 行断卡（含"user 行带同一个 run_id"这一条）、两个 run 两张卡、`run_id` 为空的行不互并、
    一个 run 被人工回复切成两卡时键不同且结论只在末卡、`message_id` 去重、在飞轮接在已落盘轮之后、
    终局结论 `failed: provider_error` 重取后仍在（此前会被去重掉，失败看起来像完成）、
    取消不重复说 code。**核心一条是深比较**：把一段真实事件喂 `reduceAll` 折成 `RunUi`，与把同一个
    run 的持久行喂 `buildTranscript`，两条路径的卡**逐字段相等**（含 turn 键、工具卡、轮号、note）。
  - `web/src/components/messagerow.test.tsx` 重写为 11 条 markup 断言：user 行仍右对齐/限宽/不走
    markdown、单轮纯问答不含 `process ·`、多轮合成一卡且 `TOOL` 标签彻底消失、
    `tool: read_file  done` 一行带参数与结果、成功折叠 / 失败展开并显示 code、denied 不说 failed、
    截断说"6 of 41902 characters"、以及历史与直播两段 markup 同时命中同一批片段。
    `lib/testing.ts` 补 `makeMessage`/`makePart`/`makeBubbleUi`/`makeRunUi` 等行级 fixture 构造器
    （payload 键与 `app/agent/loop.py` 的 `_persist_*` 对齐，避免 fixture 测一个服务端不发的形状）。
  - 门：`npx tsc --noEmit`、`npx eslint .`、`npx prettier --check`、`npx vitest run` **157 passed
    (11 files)**、`npm run build` 通过。
  - 已知且成文的呈现差异（不是本片缺陷）：历史行只存 `call_id/name/content/ok`，失败 `code` 是事件
    载荷，所以刷新后 `failed` 行少了 `timeout` 这类词；同理事件侧的 `chars` 是全文长度而历史侧的
    `content` 就是全文，"N of M characters" 只在直播时出现。要补齐得动 `_persist_tool_result` 的
    载荷，属后续 TODO，不在纯展示层里偷偷假造。

- **交下去的账**：`docs/plan.md` §12 里"UI 丢字/重放"那几条风险现在的断言点从组件搬到了
  `transcript.ts`，M8 的 human-in-the-loop 真把 `awaiting_input` 接上时，"一个 run 两张卡"的
  键序号与结论落点需要一条真 e2e（本片只有构造出来的数据用例）；artifact 溢出（T6.2）的
  "全文另存"目前仍只在 trace 视图（T10.4）有接缝，卡片上的 `N of M` 要变成"可展开全文"时，
  接缝是 `MessagePartView.artifact_id` 而不是再抄一份正文。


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

### M8 T8.2：权限接入 interrupt —— ask 驻留、resolve 端点、跨重启续跑

- **任务要求**：§9 T8.2 行——`ask` → `type=permission` interrupt → once/session/拒绝；session 授权只能落引擎为该 interrupt 记录的那条 `grant_pattern`，generation 取该 run 的 snapshot.version；拒绝回灌为模型可读的错误（机制名 + note + pattern，不给配置身份）；崩溃恢复。验收：e2e + 重启测试（重启后同一 interrupt 可 resolve，run 继续）。

- **范围决定（开工前用户选定，四问）**：① **一片做完，且重启后真重放已批准的调用**（不是「只让 run 继续跑、把那次调用当已丢」）——`hitl/interrupts.py` 里 T8.1 写下的那句「resuming a run across a restart reads the row, not a resurrected future」据此兑现。放弃：把 resume 推给后续 TODO（会让 T8.1 的 keep 谓词暂时是空头承诺）。② **resolve 请求体按 §7 原样** `{response, scope?}`，不为三档结局新造 `choice` 字段（T8.3/T8.4 要复用同一端点）。③ **人等待时间从 run 墙钟扣除**（`ToolOutcome.waited_ms`）——`wall_clock_s` 与审批 timeout 默认同为 1800s，不扣就等于「审批慢一点，run 被判超时」；沿用 T6.2 对 `duration_ms` 的既有口径。放弃：压缩审批窗口 / 接受超时。④ **`GET /interrupts` 同批落地**（router 文件本就要建，重启测试与 T8.5 角标都要读它）。

- **实现口径**：
  - **驻留点在 dispatcher，不在 gate**：`PermissionEngine` 仍是快照的纯函数（invariant #6 + T7.3 的隔离验收靠的就是它看不见世界），而「把行停在 `pending`、批准后进 `mark_running`、拒绝/超时/取消各落一个终态」是行生命周期——`ToolGate` 旁边新立 `ApprovalChannel` 协议（与 `ArtifactWriter` 同风格的窄接缝），生产实现是 `app/hitl/permission.py`。architecture.md §9 那句「T8.2 只替换终局拒绝这一段、列语义不变」按字面成立：被批准的调用 `permission_effect` 仍记 `ask`，答案值多少记进 `grant_scope`。
  - **`ask` 与「有问题可问」互为充要**：`GateDecision.__post_init__` 拒绝 `effect=="ask"` 而 `ask is None`（也拒绝反向）。空卡片 = 一次「谁也没看见的批准」，所以这条做成构造期错误而不是文档约定。代价成文：M7 期间手搓 `GateDecision(effect="ask")` 的脚本接缝全都要带上问题（`test_tools_dispatcher.ask_decision` 一处收口）。
  - **句式仍只有一个作者**：`PermissionAsk`（接缝类型，住在 `app/tools/dispatcher.py`）由引擎填充，`app/hitl/prompts.py::permission_prompt()` 做**唯一一次**接缝→线记录的转换（scopes 推导 + target 摘要）。为什么接缝类型不能直接用车上的模型：`app/tools` 不许 import 它服务的运行时层（`test_tools_registry` 的守卫按 AST 扫，`TYPE_CHECKING` 不算豁免）——规则是成文的，所以改代码不改守卫。
  - **§13-D6 做进字段集**：`PermissionPrompt` 没有任何能装 `rule_source`／文件名／行号／YAML 的字段；`PermissionAnswer` 刻意**没有** pattern 字段（客户端自带 pattern = 一次点确认把 `bash(git status)` 扩成 `bash`）也**没有**自由文本理由（那是给模型注入文本的一扇带按钮的门）。`target` 超 `PROMPT_TARGET_MAX_CHARS=4000` 时带显式截断标记，整条调用去 `tool_call.args_json` 取——T8.2 起 `_start_row` 写校验后的 dict（T6.2 留的口子），因为摘要之外还要能取证「批的到底是哪一条」。
  - **grant 的键怎么算**（§13-D4 的两半）：pattern 只从 `interrupt.prompt_json` 读；generation 在**有在世 waiter** 时取 `run.config_version`（那条 run 就跑在这代快照上），在**续跑**路径取 `store.current.version`（出生快照已随进程消失，记一个没人能匹配的代次等于没记）。`current_version` 是注入的可调用，不是 `store` 对象——策略层不碰配置装配。
  - **顺序：行 → 效果 → 报告**。CAS 输家不 mint 不补审计（重放读回首个答案，`needs_resume` 照报，于是「答完就崩」可由用户重试点一次而恢复）；audit 写失败只记日志——行已是事实，把已批准的审批报成失败比缺一行审计更坏。
  - **跨重启的三块**：① `InterruptRepo.latest_for_tool_call`——答案按调用行读回（`tool_call_id` 自此既有生产者又有读者）；② `InterruptService.await_open`——对**已存在**的 pending 行重新挂等待（不再建行、不再发 `interrupt.raised`、倒计时用行上的 `timeout_at`：重启不许延长等待），一批两问只答其一时需要它；③ `RunAssembler.resume` + `loop.ResumePoint`——先答挂起的调用再问模型。
  - **续跑重放的正确性关口**（都在守卫里，不在注释里）：调用参数取**历史里模型的原文**而非重序列化的 dict（用户答的是他看到的那一条）；`repair_history(pre_answered=…)` 把待答调用从补答集合里排除，否则补一个假答案 + 再答一次 = 同 id 两条 tool 消息 = 这个线程之后每个请求都被 provider 拒；答案插在**开它的 assistant 之后**（同 §4 对 steer 的判例）；派发前先看 `cancel_requested`——人在等待期间按了取消，就不该由到达的答案替他把命令执行掉；配置变了导致工具不在目录里，行照样落终态不留 `pending` 垃圾。
  - **`config_version` 的一致性只放宽一半**：`run.config_version` 记的是**出生代次**，而代次编号每进程从 1 重新起算——重启后原快照按定义不可复现。所以续跑允许该数值与注入快照不同（写进 `run.params_json` 的 `resumed_on_config_version:<n>` 注记，行不改写：行是记录），**model 不许不同**：不一致就以 `not_resumable` 落一条失败，因为 transcript 与能力面互相打脸的 run 不该被驱动。放弃的方案：boot 时用 DB 里的最大代次播种 ConfigStore——会让 boot 必然 +1，反而没有一条旧 run 能被续跑。
  - **墙钟退还**：`ToolOutcome.waited_ms` 由通道从**行的 `created_at`→`resolved_at`** 算出（不是任务本地计时器），因此重启期间流逝的那段也一并退还；loop 在每个 turn 边界减去累计值。T6.2 对 `duration_ms` 的既有纪律（不收人的思考时间）在 run 层同构成立。
  - **`GET /interrupts` 的 `truncated` 而非总数**：队列在读的过程中被答掉，给精确计数是假话；角标要的是「有几条待办 + 可能还有」。boot 的过期 sweep 刻意不发事件（T8.1 已定），所以角标以 fetch 为准这条现在有实现依赖：见 §2 T8.5 账。

- **验证**：新增 `tests/unit/test_hitl_permission.py` **28 例**（在世 round trip 与 grant 键、跨重启**采纳**已答记录、对 pending 行**重新挂上**且只有一行一事件、adopted cancellation、过期 refusal、`_waited_ms` 的行计时、session 只落行里的 pattern（含"客户端自带 pattern 被拒"这条攻击用例）、无 store/无 run 的拒绝、重放不重 mint 不重审计、audit 失败仍落行、prompt 词表与 `INTERRUPT_TYPES` 对齐、`display_target` 截断带标记、§13-D6 的字段集守卫）+ `tests/unit/test_api_hitl_e2e.py` **14 例**（真栈真配置：ask→pending 行 + `awaiting_input` + `interrupt.raised` 而无任何 `tool_call.*` 结局帧→resolve once 后 handler 才跑到 sandbox 答案；session 第二次调用不再问；deny 的模型可读句式与不记授权；scope 不可表达时 400 且行仍 pending；prompt/事件字节不含配置身份；重放幂等；跨用户 404；匿名 401；非 permission kind 指名 T8.3；角标页；取消把两张行都收口且迟到答案是 409；**重启测试**：进程 A 驻留→彻底关停→进程 B 仍见 pending→resolve 报 `delivered="resumed"`→同一 `run_id` 继续并把**已批准的调用真重放**（`started_at` 落、`grant_scope='once'`）；重启前已置 cancel_requested 的不续跑）。既有面改动：`test_hitl_interrupts` **+4**（`await_open` 三态 + 不可解析 deadline）、`test_tools_dispatcher` **+7**（驻留/拒绝/取消/通道炸掉/续跑复用 pending 行/replayed 仍拒/args_json 存校验后 dict）、`test_agent_loop` **+8**（先答后问、插在开它的 assistant 之后、墙钟退还与不退还、取消不重放、代次注记、model 仍硬、`_splice` 尾分支、`_preview` 空值）、`test_agent_assembly` **+9**（resume 四条检查、`not_resumable` 落 `run.failed`、start 被拒、中途炸掉仍落终态、行/线程读不到=absent、`_resumable_calls` 取原文、带工具接线的 happy path）、守卫扩展：`test_permissions_grants` **+1** 且 `WRITE_ROUTES` 收下 resolve（新用例钉「只有 resolve 够到 grant store，且 app/ 下唯一写点是 `app/hitl/permission.py`」）。线格式：`Interrupt`/`PermissionPrompt`/`PermissionAnswer` + router 三模型进 `gen_typescript.WIRE`（`api.ts` +6 类型，gen-ts-check 无漂移）。覆盖率：`app/hitl/*`、`app/api/interrupts.py`、`app/tools/dispatcher.py`、`app/agent/loop.py`、`app/permissions/*` **100% 语句**，`assembly.py` 95%（剩余是 submit/ProviderClients 既有分支与两处只可能由并发删除触发的 read 守卫）。全仓 hermetic `make test` **2420 passed**（基线 2341，+79）；`make lint` 全绿（ruff check/format、pyright 0 error、config-check 0 error、gen-ts 无漂移）。
  - **顺带修的一处既有 flake**（不在 T8.2 范围内，但被本项的套件时长暴露）：`test_agent_runner.test_refused_to_invent…` 断言「取消后行仍是 `pending`」，而 done-callback 调度的孤儿 sweep 在任意 await 期间都可能写下 `cancelled`——那从来不是设计的性质，只是小套件时的调度运气。改为断言它真正拥有的那一对事实（`wait` 不肯猜 + drain 之后行是 `cancelled`）。三次连跑全绿确认。

- **交下去的账**：
  - **T8.3/T8.4**：`question`/`plan_approval` 的 prompt/answer 子模型加在 `app/hitl/prompts.py`，resolve 端点的 kind 分派已留好口子（未知 kind 现在明确 400 指名里程碑）；两者的 run 侧驻留可直接复用 `ApprovalChannel` 的形状，但 `ask_user` 不该写 grant——`PermissionApprovals` 是 permission 专属，T8.3 要另立通道（或把机制层的 `InterruptService` 直接用）。
  - **T8.5**：`ResolveResponse.delivered` 三值就是给卡片的状态语言（`waiter`=你的回答正在推进 / `resumed`=重启后重建 / `recorded`=已记录但没续跑，配 `resume_reason` 说明为什么）；卡片必须能显示「整条调用」而不仅是摘要 target——取 `tool_call.args_json` 的读面目前**没有端点**，要么 T8.5 加 `GET /runs/{id}/tool-calls`，要么在 prompt 里放宽摘要长度：这是一个决定，不是默认。
  - **成文缺口（未变，代价已被 T8.2 放大，行为已钉住）**：绕过 `RunManager` 直写 `cancel_requested` 位的调用不会打断 parked future。T8.2 之后这条路径多了一跳：答案随后到达 → resolve 触发 resume → loop 在**任何派发之前**看到耐久位 → run 落 `cancelled`，**已批准的调用不会被重放**（`test_a_durable_cancel_bit_ends_a_resumed_run_without_replaying` 钉住）。残留事实：该 `tool_call` 行留在 `pending`、`started_at` NULL——它如实记着「登记过、问过、没跑」，把它翻成任何终态都是在替工具编造决定；收口它需要耐久位的即时生效（T13.5 的轮询/钩子，接在 `RunManager` 这一层）。
  - **「已 resolved 但没续跑」的行仍在下次 boot 落 `failed`**（T8.1 的 keep 谓词只看 pending）。T8.2 给了两条替代出口：resolve 当场续跑；崩在两者之间时，用户重放一次 resolve 即恢复（replay 报告 needs_resume）。改谓词不是必需的，故不动。

### M8 T8.3：`ask_user` 与 `type=question` 的两侧（含跨重启续跑）

- **任务要求**：§9 T8.3 行——`builtin/ask.py` 的 `ask_user`（1-4 问、选项、multiSelect、Other 自由文本）。验收：单测 payload schema、答案回灌格式。

- **范围决定（开工前用户选定，三问）**：① **等人的超时口径 = `ToolSpec.self_bounded`**（dispatcher 对这类 handler 不套 `asyncio.timeout`，截止唯一由 `interrupt.timeout_at` 给）。放弃：为交互工具放开 `tools.yaml` 抬高 timeout（技术上可行——`_clamp` 是 `min(configured, ceiling, hard_max)`、hard max 3600——但会留下**两个赛跑的钟**：外层先到期时取消会落进 `InterruptService._wait` 的 `CancelledError` 分支，而那条分支为"run 正在终态"写，settle 完就 re-raise、不 `_restore_running`，于是 `tool_call` 行落 failed 而 run 行留在 `awaiting_input` 直到下次开机回收）；以及把 `DEFAULT_INTERRUPT_TIMEOUT_S` 升格 settings（多一个配置面，plan 已把升格标为另批）。② **跨重启一起修**：不改则"答案进得来、模型永远收不到"（历史被 `repair_history` 补成无人应答）。③ **随本项把 `ask_user` 翻成默认 enabled**（`test_config_schema.py` 那条守卫钉住"默认关闭的名字 == 没有 handler 的名字"，实现与开关必须同一改动；T1.5"能读、能想、能问"至此才成立）。

- **实现口径**：
  - **接缝形状照抄 T8.2**：`app/tools` 不得 import `app/hitl`（AST 守卫，`TYPE_CHECKING` 不豁免），所以 tools 层只声明 `QuestionChannel` 协议 + `QuestionReplies`/`QuestionReply` 值类型，线模型 `QuestionPrompt`/`QuestionAnswer` 住 `hitl/prompts.py`，转换在 hitl 侧发生一次（先例：`ApprovalChannel`/`Approval` ↔ `PermissionAsk`/`PermissionPrompt`）。**边界值（1-4 问 / 2-4 选项 / 各字段长度）住在 `builtin/ask.py`，由 prompts.py 反向 import**：那些数字同时是 provider schema 要显示给模型的约束，两份副本迟早打架，而 hitl→tools 是合法方向。
  - **`ToolContext.questions` 与 `sandbox` 同姿态**（`object | None` + 消费方自带协议与运行时形状检查，照 `_exec.SandboxLike`/`sandbox_of`）。理由不是偷懒而是事实：`BUILTIN_TOOL_SPECS` 是模块常量、每个 run 共用，handler 无法闭包每进程的通道。无通道 ⇒ `ToolResult.error(code="hitl_unavailable")` 而不是"编一个答案"（新 failure code 与 `sandbox_unavailable` 对称：部署事实不是工具坏了；`CODE_PRODUCERS` 守卫与 gen-ts 同步）。`ctx.tool_call_id`（dispatcher 已握着的 `registered.row_id`）是让 interrupt 挂到调用行上的键，即续跑读回答案的键。
  - **问题之上不再叠审批**：`ask_user` 是 `read_only=True` + kind=`interactive`，`modes._attribute_default` 对 read_only 在**每个** mode 都 allow（含 plan；`_PLAN_OK_KINDS` 早已含 interactive），于是"批准一次提问"这件事不存在。顺带修掉一处既有潜谎：`engine._reason` 的 attribute-default 分支只认 `kind=="read"`，一个 read_only 的 interactive 工具在 default 模式下会被说成"workspace file edits are pre-approved in acceptEdits mode"；改为按 `read_only` 分支（文本今天不入库不发事件，但它是唯一会出现在 trace 里的 allow 理由）。
  - **答案的校验全部读 server 侧那行**：`checked_answer(prompt, answer)` 要求 index 与题目一一对应（不许漏答、不许重答、不许越界）、`selected` ⊆ 该题被 offer 过的 label（去重保序）、单选至多一个、prompt 未给 `allow_other` 时不许出现自由文本。与"不接受客户端自带 pattern"是同一条纪律：**客户端不能凭空造出它被问过什么**。prompt 读不懂时（手插的行/旧代的形状）降级为形状校验 + 一条 warning，而不是把人已作出的决定扣下来等它超时——照 T8.2 对不可读 prompt 的既有判例。
  - **`other` 与 `PermissionAnswer` 的刻意分歧**（写进 docstring，不是省略）：permission 的答案措辞归引擎（T7.6），客户端可填的文本等于给审批按钮接一条注入通道；`ask_user` 的自由文本**就是**载荷——用户对自己 agent 说话，与 chat 输入同一身份，回灌时经 `wrap_untrusted` 中和控制标记（§8.5）。所以是"界"（`ANSWER_OTHER_MAX_CHARS=500`、`INTERRUPT_JSON_MAX_CHARS` 之上还有 args 侧的长度上限，因为 `max_args_bytes` 默认 `None` 指望不上）而不是"禁"。
  - **不 mint grant、不写 audit**：问一句不记住任何东西（`scope` 出现即 400 指名字段），§8.9"审批必须带身份"由 `interrupt.resolver_user_id`/`resolved_at` 满足；`AuditAction` 是封闭词表且 `approve`/`deny` 专指权限结局，为"答了一题"新造 action 会让 T13.7 的审计把偏好读成授权。
  - **回灌格式（验收项）**：`render_answers` 固定成"每问一块、引问题原文、`chose:` 与 `wrote:` 分列、跳过写 `(no answer)`"。三条各对应一个错答：不引问题原文 ⇒ 该块在此后每个请求里被重发，序号会失去指代；不分 chose/wrote ⇒ 模型分不清"我给的选项"与"人自己写的字"；跳过渲染成空 ⇒ 沉默被读成同意。多选用 `"; "` 分隔（label 是模型写的自由文本，含逗号），自由文本里的换行转义成两字符 `\n` 而不是丢弃（块的形状即语义，换行会让下一行伪装成另一问的答案）。
  - **人等待时间的通道补上**（本项最容易被漏掉的一环）：T8.2 的 `waited_ms` 只在 dispatcher 的审批驻留路径产生，而 `ask_user` 的等待发生在 handler 内部，所以新增 `ToolResult.metadata["waited_ms"]` 约定，由 `_settle` 读走并**同时从 `duration_ms` 扣掉**（`tool_call.duration_ms` 量执行，不量等人——T6.2 的既有纪律）。数值来自 interrupt 行的 `created_at`→`resolved_at`（`waited_ms_of` 上移到机制层，两个通道共用），因此跨重启的那段也一并退还。**刻意不设上界钳制**：续跑采纳一个 30 分钟前的答案时本进程只执行了几毫秒，按实测钳制会把退还砍到 0，而 1800s 的等待正好撞上 `wall_clock_s=1800`，run 会在下一个 turn 边界被判 `wall_clock_exceeded`。
  - **跨重启的判别键 = 工具自己的声明**：`_resumable_calls` 原本只认领 `pending` 行，而 question 驻留时行已 `running`。放宽的判据取双重条件——行是 `running` **且** 该工具的 spec 声明 `self_bounded`。用"带 pending interrupt"当键会漏掉正主（resolve 之后来续跑时 interrupt 已 `resolved`），用"带任何 interrupt"当键则会重放一个批准过、跑到一半的 `bash`（第二次副作用）。声明在 registry 那一层就能读到，无需新增按 run 读 interrupt 的库方法。配套新增 `ToolCallRepo.reassert_running`：`running`→`running` 的 CAS、**不碰 `started_at`**（那个戳记的是这次调用第一次开始的时刻，跨崩溃也不改），只在 `mark_running` 返回 False 之后调用，因此保留"行的状态而不是我们的标志决定要不要执行"这条不变量，同时不放过一个已经终态的行。
  - **端点的 kind 分发住 `hitl/answers.py`**（新）：§7 是一个 `/resolve` 服务四类，所以"哪一类交给谁"要有唯一一处，而 T8.4/T11.x 只需在表里加一行。分发**读行的 type、不读 payload 的形状**（否则一个 permission 形状的 body 投到 question 行上就成了没人写过的协议）。多出来的那次按主键读是有意的：type 不可变、真正的仲裁仍是 `settle` 的 CAS，不为省一次 SELECT 把 switch 摊进 route。`Resolution` 随之上移到 `hitl/interrupts.py`（它描述"一次 resolve 请求做了什么"，四类共用；permission 独有的 `scope`/`grant_pattern` 对问句就是 `None`，不是拉伸）。`PermissionApprovals.answer` 的自类型守卫保留（防御纵深：从 question 行 mint 一个 grant 是 §8 那个自批洞）。
  - **成文残留（未修，代价有界）**：续跑时若工具已从 catalog 消失（停机期间改了配置）或 args 在新代校验失败，dispatcher 会把那条 `tool_call` 行落终态，而挂在它上面的 pending question 行要等自身 deadline 才 `expired` —— 一个最长 1800s 的僵尸角标，无数据损坏（迟到的 resolve 只落行、`needs_resume` 指向一个已终态的 run）。收口它需要在 `app/tools` 之外有一处"按调用行退掉等待"的入口，T8.5/T8.6 有自然落点。

- **验证**：新增 `tests/unit/test_hitl_questions.py` **29 例**（在世 round trip：pending 行 + `awaiting_input` + prompt 逐字段；不 mint grant、不写 audit；跳过=decline 不等于同意；expired 不是答案；adopted cancelled ⇒ 抛 `CancelledError`；跨重启采纳已答行且**不建第二行**；对仍 pending 的行重新挂等待（`has_waiter` 前后）；无 `tool_call_id` 也能问；行决定处理器（臆造 label / 单选取二 / index 缺失·重复·越界 / 带 scope / payload 形状不对 / permission 形状的 body 投到 question 行）各自 400；plan_approval 指名 T8.4；直接调 permission handler 仍被拒；重放读回首答；已 expired 行再答 409；跨用户 absent；prompt 读不懂时降级接受并仍能把答案交回工具；response 损坏 ⇒ `ToolContractError`；`checked_answer` 的去重保序与空白归一；64 KiB 上限余量；`waited_ms_of`；角标页混列两类）+ `tests/unit/test_tools_ask_user.py` **28 例**（spec 四属性；派生 schema 的 provider 形状与预算——`additionalProperties:false`、无 `$ref`/`title`、required、各级 min/max 与 `anyOf` 里的 `maxLength`；11 组坏 args 各成 `args_invalid` 且各带"这条界为什么在"；args 归一化（strip、空白 chip 视作没有）；回灌文本逐字节；跳过明写；自由文本转义不丢；多选不按逗号切；**同一 20ms 预算下普通 handler 超时死、self-bounded 的 ask_user 活下来**（这条是 flag 的全部主张）；通道收到 row id 与 typed args；无通道 ⇒ `hitl_unavailable` + 行落 failed；形状不对的通道 ⇒ `ToolContractError` 且行先落终态；handler 读不懂 args ⇒ 契约错；waited_ms 退还且 `duration_ms` 归零；expired 的模型可读指令（含"别再问一遍"）；取消是 intent 不是 result；AST 守卫不许本模块 import hitl/db/api）。e2e（`test_api_hitl_e2e.py` **+6 / 改写 1**）：真栈真配置下 ask→question 行 + 调用行 `running` + run `awaiting_input`→resolve `delivered="waiter"`→**答案出现在下一次 provider 请求里**（读 `ScriptedModelClient.requests`，即断言"模型被告知"而非"行里有字"）；答案按行校验（臆造 label 400 且行仍 pending、带 scope 400）；**重启后 running 行被认领**（`delivered="resumed"`、`resumed_calls=1`、答案仍到达模型）；parked 时 cancel 两张行都收口且迟到答案 409；出厂配置 `ask_user` 可见于 `/capabilities` 且 `requires_approval=false`、且**没有第二条 permission 行**叠在它上面；非 permission kind 的用例改为用 `plan_approval` 行断言指名 T8.4。既有面同步：`test_tools_exec`（roster 10→11 与元组、新增"只有 ask_user 声明 self_bounded 且不 concurrency_safe"的钉住用例、shipped config 的 catalog 断言含 ask_user、未实现工具的样例换成 skill_load）、`test_permissions_modes`（SHAPES 加 ask_user + 四 mode 矩阵、镜像测试改为**双向**）、`test_permissions_engine`（read_only 且 kind≠read 的 allow 理由）、`test_tools_base`（`hitl_unavailable` 进 `CODE_PRODUCERS`；`ToolContext` 的 `questions`/`tool_call_id` 两字段各一条）、`test_config_schema`/`test_config_check`/`test_config_exits`/`test_shipped_config`（默认关闭名单 6→5、`ask_user` 进 EXPECTED_ENABLED）、`test_hitl_permission`（`Resolution`/`waited_ms_of` 改从机制层 import，question 行的守卫断言改为指向 `QuestionAsks`，并补一条 plan_approval 的里程碑指认）。线格式：`QuestionPrompt`/`QuestionAnswer`（含 `QuestionItem`/`QuestionOption`/`QuestionAnswerItem`）+ 新 failure code 进 `api.ts`（`make gen-ts` 重写提交物，`gen-ts-check` 无漂移）。`app/hitl/*`、`app/tools/{base,dispatcher}.py`、`app/tools/builtin/ask.py`、`app/db/tool_calls.py` **100% 语句**（新增的 61 例把每一处守卫都打到）。全仓 hermetic `make test` **2497 passed**（基线 2420，+77；live/docker 56 例仍被 deselect）；`make lint` 全绿（ruff check/format、pyright 0 error、config-check 0 error + 既有 2 warning、gen-ts-check 无漂移，472 行）。


### M8 T8.4：`enter_plan_mode`/`exit_plan_mode` —— plan 审批与**会话级 mode 切换**

- **任务要求**：§9 T8.4 行——plan 审批 interrupt（含 plan 文本）+ 批准后 mode 切换（会话级，非配置）。验收：e2e `plan→批准→写工具解禁`、`拒绝→留在 plan`。

- **范围决定（开工前用户选定，五问）**：① **目标 mode 由用户在卡上从服务端候选集里挑**（不是固定切 `default`、也不是"回到进 plan 前"）——放弃"服务端一刀切 `acceptEdits`"，因为那等于替用户决定放松到哪一档；候选集写进行里、答案只认行里的值，与 `grant_pattern` 同一条纪律。② **效果住进程内存 `ThreadModeStore`**（放弃写 `thread.permission_mode` 列：ADR-012 说效果不入库，且一次点击的后果若持久化就成了没人评审过的隐式配置；重启回落行值 = exit 方向变严）。③ **系统提示词跟随切换**（放弃"只靠工具结果说明"：`modes.py` 的契约是 MODE_NOTES 每句话都为真，引擎已放行而 prompt 仍在写"Do not write files"会让模型干脆不动手）。④ **`enter_plan_mode` 免审**（变严不放松；代价是一个单向门，由第 ⑤ 问补可见性）。⑤ **`GET /threads/{id}` 加 `effective_permission_mode`**（免审的收紧如果 UI 看不见，就是"看不见又解不开"的状态；出口只有三条：批准后 exit、重启/reload、另开 thread）。放弃的第六种做法：为"答完就崩"的窗口加 `POST /runs/{id}/resume` 端点——那会改 §7 路由面，且本片的效果已由答案侧写入，缺的只是把结果交给一个已死的 run。

- **实现口径**：
  - **一个权威，三个读者**：生效 mode = `resolve_thread_mode(store, snapshot, user, thread, fallback)`（新 `app/permissions/thread_modes.py`）。读者是引擎（每调用）、`ContextBuilder.mode_source`（每轮）、装配的出生值。夹紧而非抛：其中之一在每轮渲染提示词，一个 raise 会把 live run 变成 `run.failed`，而"配置不再允许这档"的正确答案是变严。**夹紧规则**：不在 `allowed_modes`、或为 `bypass` ⇒ 回落出生值 + drop 条目 + warn 一次（`bypass` 无条件下滑：§13-D6 说运维档不是一个点击的距离）。
  - **store 照 grants 的姿态逐条抄**：`(user, thread) → (mode, 快照代次)`、有界 + LRU、prune-on-sight、无计时器、无 reload 钩子、不写库。`set_mode` 把值过一遍枚举——`PermissionMode` 是 `StrEnum`，裸串 `"bypass"` 会 `==` 成员而 `is not` 成员，于是能同时绕过 `is` 比较与集合成员检查；归一化在写、判落在读。
  - **唯一写者 + 守卫**：只有 `app/hitl/plans.py` 调 `.set_mode(`，`app/api/**` 只允许持读句柄（守卫两条，形状照 `test_permissions_grants.py` 的 `.grant(` 扫描）。路由是 `GET /threads/{id}` 的只读句柄，不是写入口。
  - **引擎里一次解析喂五处**：`modes.decide`、`_reason`、`PermissionResult.mode`、`GateDecision.ask.mode`（原先取 `self._mode`＝出生值，不改则切换后**每张审批卡都谎报 plan**）、`_grant_reason` 的 mode 字样。`engine.mode` 属性保留为出生值（注释写清分工）。`PermissionResult` 不加 `promised_mode`：没有任何读者需要两个值，多一个字段就多一个漂移面。无 store 注入时**完全不读 identity**（保住 T7.3 那条"纯函数"的可测性，也让 21 个既有构造点不变）。
  - **提示词跟随**：`_Assembly` 从"一份/每 run"改成"一份/每 mode"，`build()` 每轮问 `mode_source`，重渲染只动 `permissions` 段——时间戳钉在 run 出生刻，否则一次切档会连带改环境行，diff 里看不出改了什么。`params_json` 加 `permission_mode_live`（不改 `permission_mode` 的既有语义 = 出生值），note 用**一条稳定码** `mode_switch_in_session`（`_merge_notes` 只对完全相同字符串去重，带轮次的码会每轮加一条）。三段记录各说各的时刻：`run.started`=宣布时（**resume 会重发这一帧**，故第二帧是续跑代次的值）、`params_json.permission_mode`=出生、`..._live`=最后一次装配。
  - **effect 由答案写、由采纳重建**：次序是 行 CAS → effect → audit，全受 `recorded` 闸（replay 不重落、不重审；`run is None` 不落）。代次取法照 `_remember`（waiter 在世用 `run.config_version`，续跑用当前代）。**采纳已终态行时按行重落 effect**——"答案落在旧进程、store 随进程死了"这一格由此补上；审计按 `(iid, 代次)` 去重，所以反复 resume 不会一条决定一串痕迹。
  - **通道的返回值绝不抛**：`_await_approval` 只捕 `CancelledError`/`ToolContractError`，接缝里一个裸 `ValueError` 会让调用行留 `running`、run 行留 `awaiting_input`——正是不变量 4 禁的挂死态。故坏行一律规范化成 `noeffect`（七种 code，各有一句不同的文本），`cancelled` 仍抛 `CancelledError`（不变量 3）。
  - **`enter` 免审但必须留痕**：它不写 `interrupt` 行，所以 `reason` 是必填参数（唯一进 `tool_call.args_json` 的意图），并写一条 `AuditAction.THREAD_MODE`——理由同 `SESSION_GRANT`：效果只在内存，痕迹就得在审计。
  - **两类"没做成但不是故障"回 ok 的状态答复**（已是 plan / 不在 plan / 本部署不供该档 / 无可切目标 / 记录里没有 mode）：`failed` 徽章会把一个状态说成工具坏了，`code="denied"` 会把配置姿态误记成权限拒绝；只有无人应答（超时）才是 error + `code="timeout"`。
  - **`interrupt.tool_call_id` 写，不留 NULL**：这纠正 T8.1 写在 `app/db/interrupts.py` 与 `progress.md` 里的猜测（"plan 审批停的是 run 不是调用，所以合法为空"）。事实是它由 `exit_plan_mode` 发起、有调用行，而不写 id ⇒ 重启后 `latest_for_tool_call` 找不到自己的答案，会为一次决定再开一张卡。可空的类型留给 `elicitation`。
  - **`permission_effect`/`grant_scope` 的读法定死**（§6）：`exit_plan_mode` 获批时 `permission_effect='allow'`（引擎真的 allow 了，不许伪造成 `ask`）、`grant_scope=NULL`——mode 切换不是 grant，不该让 T13.7 的审计把"换了一档"读成"放宽了一条规则"；真相在 `interrupt` 行与 `audit_log.thread_mode`。
  - **运维会拆掉这个出口，故成文 + 报 warning**：规则层排在 `read_only` 属性表与 plan 地板之前，所以 `deny exit_plan_mode` 会把会话焊死到重启、`ask exit_plan_mode` 会一次决定弹两张卡。`make config-check` 对这两类规则报 warning（不是 error：永久禁掉"离开 plan"是合法的操作员决定，只是后果不能被藏起来）；真要收紧，正确写法是把候选档从 `allowed_modes` 里拿掉。
  - **未修的已知代价（写在这里而不是藏起来）**："答案已落库、进程随后死掉"这一格里审批没有耐久效果——行是 `resolved` 而非 `pending`，开机回收的 `EXISTS(pending)` 谓词不保它，run 被落 `failed/process_restarted`；`_adopt` 只在 run 真被重建时生效。`repair_history` 为未答调用合成的是"没答上"，不会谎称已切档。要修就得扩 T8.1 的 keep 谓词或加续跑端点，两者都超出本片。

- **验证**：新增 `tests/unit/test_permissions_thread_modes.py` **18 例**（store 的 key/代次/LRU/有界/清道、`resolve_thread_mode` 的三档回落、bypass 在四种配置下都不可达、StrEnum 裸串陷阱、模块无 I/O 的 AST 守卫）、`tests/unit/test_tools_plan_mode.py` **26 例**（两 spec 的四属性、派生 schema 的边界与**无 `mode` 参数**、六组坏 args、外层空白被剥而 markdown 缩进保留、无通道 ⇒ `hitl_unavailable`、半接线 ⇒ `ToolContractError` 且行先落终态、row id 送达通道、五支结束文本各自说清此刻是哪一档、`waited_ms` 退还且 `duration_ms` 归零、20ms 预算下 exit 活而普通 handler 死、**enter 不在 self_bounded 之列所以照样被截**、接缝值规范化而非抛、AST 守卫）、`tests/unit/test_hitl_plans.py` **52 例**（候选集算法、建行与 prompt 逐字段 + 写 `tool_call_id`、批准/拒绝/超时/取消四出口、重挂已 pending 的行不二发、**采纳重落 effect 且审计只补一次**、`mode_unenforceable`/`mode_unrecorded`/未知 mode/无 run 行/无 thread 行、坏 payload 与候选外 mode 各 400 且行仍 pending、`scope` 400、跨类与跨用户、replay 幂等、prompt 读不懂 ⇒ 降级不切档、审计仓库挂掉不影响决定、`PlanPrompt` 的 §13-D6 字段守卫、写者守卫、生成物含两形状）；既有面同步：`test_permissions_engine.py` +8（切档前后同一调用、卡面 mode、deny 规则在两档下仍硬、bypass 覆盖被夹紧、代次不符、无 store 时完全不读 identity）、`test_agent_context.py` +6（无 source 时逐字节不变、切档只动 permissions 段、`params_json` 两个键、note 稳定码只有一条、按 mode 缓存的对象 identity、拒绝 bypass 是夹紧的职责而非 prompt 层）、`test_tools_base.py` +2（`ToolContext.plans` 字段、各接缝互不通用、`CODE_PRODUCERS`）、`test_api_hitl_e2e.py` +6（floor→批准→**提示词已改口**且同一命令转为 ask、拒绝→仍 floor、候选集外/`scope`/坏 body 的 400 家族、`enter` 免审但同 run 内即生效 + `GET /threads/{id}` 两字段不等、重启后 `delivered=resumed` 且 effect 由行重落；原先三处「unrouted kind」用例改用 `elicitation`）；守卫同步：roster 11→13、`self_bounded` 名单、mode 矩阵双向镜像、shipped config enabled/disabled 集、默认关闭名单 5→3、`_UNIMPLEMENTED_NAMES`/`_NOT_YET_IMPLEMENTED`、`AuditAction` 词表、gen-ts 提交物。全仓 hermetic `make test` **2621 passed**（基线 2497，+124；live/docker 56 例仍被 deselect）；`make lint` 全绿（ruff check/format、pyright 0 error、config-check 0 error + 既有 2 warning、gen-ts-check 无漂移）。`make lint` 全绿（ruff check/format、pyright 0 error、config-check 0 error + 既有 2 warning、gen-ts-check 无漂移）。新模块 `app/permissions/thread_modes.py`、`app/hitl/plans.py`、`app/tools/builtin/plan.py` 均 **100% 语句覆盖**。

### M8 T8.5：前端审批 UI —— 贴底卡片、待办角标、重连恢复 pending

- **任务要求**：§9 T8.5 行——审批卡（工具/目标/风险 + 规则 `note` + once/session 两档 + 取消按钮）、待办角标、重连后恢复 pending；卡片不含配置身份、不提供复制按钮（§13-D6）。验收：手动验证 + vitest（store 状态迁移）。

- **范围决定（开工前用户选定，四问）**：① **非模态贴底卡片**，不是居中模态（放弃的理由只有一条但足够：run 停在 `awaiting_input` 时人接下来要做的事正是读被遮住的上下文——plan 全文、要写的文件、要跑的命令；模态把"需要上下文的决定"做成"先关掉上下文"）。故 `role="group"` + `aria-live="polite"`，不 `role="dialog"`、不抢焦点、Esc 不关闭。② **✕ = 隐藏，不是回答**（放弃"✕ 即 deny"：那会让一次误点变成一次模型读到的拒绝；行仍 pending、角标仍计数、tray 留一条"N waiting requests hidden"可恢复）。③ **「整条调用」复用 transcript 已有的 args**，不加 `GET /runs/{id}/tool-calls`、也不放宽 `prompt.target` 上限（收口 T8.2 留给本片的那个决定：`tool_call.args_delta` 的 JSON 文本本来就在 `reduce.ts` 的折叠里，live / 重放 / history 三面都有；加端点是给 T13.x 的 trace 视图提前定型 §7 读面，放宽上限则把每次审批的 args 复制进 DB 行与事件）。④ **纯事件驱动，无轮询**（放弃 60s 兜底与常态轮询：触发集 boot + `interrupt.*` 帧 + 本 tab 答完 + tab 回前台，已覆盖"boot 静默过期"与"另一个 tab 起了新 run"这两条真实路径；代价成文——另一个 tab **答掉**一条 wait 时，本 tab 的角标要等下一次触发才收敛）。

- **实现口径**：
  - **三层切分是被测试形态决定的**：本仓 vitest 是 `environment: "node"` + `renderToStaticMarkup`（`capabilities.test.tsx` 的先例：断言"出现在 markup 里的东西"，不引 jsdom），所以凡是"错了会伤人"的规则都必须离开组件——narrowing、状态转移、请求体拼装、句子生成全在 `lib/interrupts.ts`，`ApprovalCard.tsx` 只做 markup 与本地选择态（radio/checkbox 的勾选集合是卡片自己的 state，因为它不是队列事实）。
  - **§13-D6 做成结构而不是纪律**：`cardFor` 按**行上的 `type`** 选读者（与 `app/hitl/answers.py` 的"行决定处理器"同一条纪律，一个 permission 形状的 body 不能因为长得像就投给 question 行），且每个字段单独读、绝不展开 payload；`CardView` 里没有任何能装 `rule_source`/文件名/行号/YAML 的键，所以服务端将来若泄漏，前端渲染不出来。测试用**对抗 fixture**（prompt 里塞满 `rule_source`/`suggested_rule_yaml`/绝对路径）断言渲染串里一个都不出现——只断 `toEqual(声明字段)` 的话，渲染器哪天加个 `{...prompt}` 仍能通过。
  - **卡片读不懂就退成"无按钮"**：`kind="unreadable"` 带一句 why。审批一个读不懂的东西比让它超时更坏；`elicitation`（T11.x 才有形状）走同一条出口，句子说"这里还答不了、它会等到自己的截止"，而不是给用户一个必然 400 的按钮。
  - **store 的三条口径**：`mergePage` **替换**而非并集（页就是队列，boot 静默过期只有读能发现）；`sending`/`errors`/`hidden` 三张旁表**随行存亡**（`hidden` 靠读时剪枝而非计时器——id 不复用，所以剪枝就是它的全部有界性，一个被 ✕ 掉的旧行不会静音将来某条新行）；`outcomes` 上限 3 条且**跨 refetch 存活**（答完的行立刻离开队列，解释"哪一种 answered"的那句必须活过紧随其后的那次重读）。
  - **`delivered` 三值 = 卡片的状态语言**，且句子只有一个作者：`waiter`「正在继续」/ `resumed`「重启后重建，N 条停住的调用重放」/ `recorded`「已记录」+ `resume_reason` 的分支（`live`/`thread_archived`/`model_changed`/`tools_unwired`/`start_refused`/五个 run 状态字面量，未知值原样报出而不是吞掉）。跨重启的 `resumed` 额外触发一次 `chat.retry()`——那一支意味着进程换过，本 tab 的流与历史都落后于服务端事实。
  - **失败分类是表，不是散落的 if**：409/404 = 队列自己动了（行出列 + 一条 outcome，不是红条）；401 = 面板级（`error` 上移，因为用户接下来点什么都会失败）；其余 400 留在**卡片上**且按钮仍可用（"这行从没 offer 过 session 档"是一句用户能据此改选择的话，不是故障）。`classifyRejection` 与 `resolveRejected` 读同一张表，措辞和转移不会分叉。
  - **请求体只有一种拼法**：scope 走 §7 的 `scope` 字段，不再往 `response.scope` 里写第二份（`_validate_answer` 明确拒绝两拼不一致——把自己的同一个事实写两遍只是新造一种自相矛盾的 bug）；deny 不带 scope（400 指名字段）；question 的"跳过"发**每题空答案**而非缺项（缺项是 400 "were left out of the answer"，空答案是 `(no answer)`，二者对模型不是同一件事）；plan 的 mode 只从**该行 `modes` 里**选，且 `scope` 绝不出现。
  - **session 按钮双条件**（`scopes ∋ session` ∧ `grant_pattern ≠ null`）：引擎今天由同一条推导让两者同步（`prompts.permission_prompt` 从 `suggested_grant` 派生 `scopes`），但卡片读的是**行**，所以两个都查——一个必然 400 的按钮比没有按钮更坏。
  - **「整条调用」的配对宁可缺席**：`parkedCall` 取"同名且仍 `streaming`"的唯一调用（permission 驻留发生在 handler 之前，故那次调用的结局帧必然还没来）。两次同名并行 ⇒ 返回 `null`，卡片退回 `prompt.target`。把兄弟调用的参数印在"允许"按钮旁边是本卡片唯一不可犯的错。
  - **两个 `useInterrupts` 实例是有意的**（Sidebar 的角标 + Panel 的 tray）：沿用 T5.5 对 `useSession`/`useCapabilities` 的"每消费者一钩子"姿态，跨树只传**失效信号**（`INTERRUPTS_CHANGED_EVENT`，`useChat` 在折到 `interrupt.*` 帧时发），不引 provider。代价成文：mount 期两次 `GET /interrupts`。
  - **角标是 fetch 数出来的，per-thread 标记是 `last_run_id` 对账出来的**：§7 的队列读是 user 作用域、无 thread 参数，而一个 run 只属于一个 thread，所以 tray 用 `knownRunIds`（history 行的 `run_id` ∪ 折叠里的 run ∪ `active_run.id`）做集合判断——精确且零新端点；线程行的琥珀点用 `ThreadView.last_run_id` 命中，对不上就只是没有点（头部计数仍真）。
  - **重连恢复 pending 有两条独立路**：`GET /threads/{id}` 的 `active_run`（parked run 状态是 `awaiting_input`，实测如此）让面板重挂流并**从 `after=0` 重放** `interrupt.raised`，而队列读本身就把行摆回 tray——前者给"哪个 run 停住了"，后者给"停住的是什么"。
  - **顺带修 T8.4 的一处遗留**：`useChat.asDetail`（把 `POST /threads` 的 `ThreadView` 宽化成 `ThreadDetail`）没跟上新字段 ⇒ `web` 的 `tsc --noEmit` 在 HEAD 上就是红的。补 `effective_permission_mode: thread.permission_mode` 并注明为什么这不是猜：新建 thread 在 `ThreadModeStore` 里必然没有条目（键就是它刚拿到的 id）。
  - **`reduce.ts` 的 `interrupt.*` 折叠刻意只存"停没停"**：`{id, type, status}`，不存 prompt——卡片内容来自读，事件只是触发器与 run 侧的状态。`resolved` 一事件三结局沿用 T8.1 的载荷（`status` 字段），认不出的 `status` 仍按帧名收成"结束了"（`resolved`），因为"不再等待"才是面板需要的那个事实。

- **验证**：`make web-check` 全绿（eslint / `tsc --noEmit` / prettier / `next build`）；**vitest 157 → 242 passed（+85）**：`lib/interrupts.test.ts` **52 例**（三类 narrowing + 对抗 fixture 的 §13-D6 串检 + `scopes` 未知值丢弃 + 读不懂的四种坏形 + body 拼装四类含"deny 无 scope / skip 发空项" + store 转移（未读≠空、替换而非并集、旁表随行存亡、409/404 出列并出句、400 留卡、401 升面板、✕ 隐藏仍计数与恢复、按 kind 的过期句、outcome 上限与去重）+ `knownRunIds`/`pendingFor`/`hiddenCount`/`badge`/`waitingRunIds` + `parkedCall` 四态（唯一/歧义/已终态/无 args）+ 截止与句子）；`components/approval.test.tsx` **22 例**（markup 断言：三类卡的字段与按钮、session 按钮消失、in-flight 只让那一支变"…"、per-card 400 句子与 `role="alert"`、run 已终态的提示、"整条调用"仅在唯一配对时出现（含 args 的 HTML 转义形态）、`expires in 4m 00s`、question 的 radio/checkbox/Other/skip 文案、plan 的 mode 单选只含该行候选 + 进程内生效那句脚注、读不懂的卡**没有回答按钮**、tray 的 `aria-live` 与**不是** `role="dialog"`、空队列但仍有 outcome/hidden/stale 时不隐藏自己）；`lib/reduce.test.ts` **+8**（raised 折叠且不再计 `ignored`、三结局、无 raised 的 resolved、认不出的 status、缺 `interrupt_id` 不造键、`waitingKind` 跨 run 取第一个、重放幂等、终态帧后仍 parked 的"僵尸"事实）；`lib/api.test.ts` **+3**（`?status=pending` 拼接、空参数不发、resolve 走 POST + CSRF 双提交 + id 百分号编码 + body 逐字节）。**真栈手动验证**（`scripts/dev_fake_provider.py --interrupt-demo …` + `next dev`，全部经 :3000 rewrite 而非直连 :8000，故同域 cookie/CSRF 这条也测到）：三类各一次完整往返——`GET /interrupts` 的真实 prompt 形状与 `cardFor` 逐字段吻合（`bash`→`grant_pattern: "bash(git *)"`+note；`ask_user`→2 问含 header/description/multi_select/allow_other；`exit_plan_mode`→`modes:["default","acceptEdits"]`）；`delivered="waiter"` 后 run 继续（2 turns）、session 档让**下一个 run 不再问**；400 家族实测（`scope:"always"`、臆造 label、question 带 scope、plan 带 scope、plan 挑 `bypass`）句式与卡片要显示的一致；缺 CSRF 的 POST 是 403；parked 时 `GET /threads/{id}.active_run.status = awaiting_input`（重挂依据）且 `effective_permission_mode` 仍等于行值；**硬重启后**同一 pending 行仍在、resolve 报 `delivered="resumed"` + `resumed_calls=1`、批准使 `permission_mode` 行值 `plan` 与生效值 `default` 分叉（即卡片脚注那句"会话级"的实测）；`/chat/<id>` SSR 200。Python 侧本片无改动，回归基线不变：`make test` **2621 passed**、`make lint` 全绿（含 gen-ts 无漂移）。

- **交下去的账**：
  - **T8.6（运行中引导）**：steer 的输入面与 tray 抢的是同一块"composer 之上"的区域——注入点的可见性（"你的追加指令会在下一轮生效"）与审批卡片的堆叠次序在那一片定；另外 T8.3 记过的"僵尸角标最长 1800s"若在 steer 之后仍无即时出口，本片能做的只是本地到期（已做），真正的收口在耐久位即时生效（T13.5）。**T8.6 已收口**：可见性做成引导行自身的三态句子（在转录里，不占 tray），堆叠次序沿用规则 3（引导行断卡，因为"run 被打断后继续"是真事实）；僵尸角标不在本片解决——引导不是回答，parked 行的即时出口仍归 T13.5。
  - **T11.x（MCP elicitation）**：`/resolve` 分发表加一行 + 第四种卡（今天它落在 `unreadable` 出口上，句子是"这里还答不了"，不阻塞任何事）。
  - **T13.x（trace / 运维面）**：若要把"哪一次调用"配成精确事实而不是同名启发（以及点角标直接跳到那条 run），需要 `Interrupt` 线模型带上 provider 的 `call_id`，或 §7 给 `/interrupts` 加 `?thread=`——两条都是线改动，本片刻意不做。`tool_call.permission_effect` / `grant_scope` 两列的用户可见性仍未定（§7 表里的原话），归 T13.7 的审计视图。

### M8 T8.5 跟进：回执自动淡出 + 代码块配色/语言栏/复制修复

- **来源**：T8.5 提交后用户提出的两处调整，只动 `web/`（无服务端、无线改动）。

- **回执淡出**：`useInterrupts` 新增 `OUTCOME_TTL_MS = 3000`，按 `outcome.id` 挂一次性 timer，到点调用**已有的纯转移** `clearOutcome`。timer 留在钩子而不进 store，理由与"store 状态迁移"这批用例的价值同源：append 发生在 `setState` 更新器内，把副作用塞进纯层会让用例变成等钟。三条边界写进注释：同一 id 再次出现（409 之后的重放）重新计时（map 项在触发时删除）；回执因手动 ✕ 或被 `OUTCOME_LIMIT` 挤出去时对应 timer 取消（不留空转回调）；unmount 清全部。store 侧一字未改，原 52 例不动。

- **`CodeBlock` 转浅**：体 `bg-stone-100` + `text-stone-800`，header `bg-stone-200`（比体深一档），旧深色块的 `bg-stone-900`/`text-stone-100` 与只为悬停而设的 `group` 一并去掉。inline `code` 在 `globals.css` 本就是 `bg-stone-100`，于是围栏体与它的关系从"反色"变成"同色 + 边框"。审批卡「整条调用」的 `<pre>`（原 `bg-stone-900`）同批转浅——同一张卡片里两种代码底色只是新旧两套决定的叠影。

- **语言栏（成形反转 T5.5 的一条既定决定）**：原注释写的是"不给语言标签——信息已在 class 里，渲染它只会引发 `bash` vs `shell` 的命名争执"。现按用户要求显示，口径改成**标签只是围栏自报的词**：`lib/codetext.ts::blockLanguage` 走 `nodeText` 同一棵树找 `language-<tok>`，只 lowercase、不做别名表、不校验它是不是真语言——所以"模型写的词与我们的表打架"这件事不再存在（那条反对理由随口径一起撤掉）；无信息串显示 `code`。递归刻意不限深度：将来若接语法高亮，`code` 之下还会嵌套 span。

- **copy 按钮的失效原因与修法**：`navigator.clipboard` **只在安全上下文存在**，而本应用的常规用法就是经局域网 IP 的明文 HTTP 打开（`lib/api.ts` 的 `newClientMsgId` 为同一个事实踩过同样的坑，注释已记）。旧代码在那种环境下直接 `setCopied("unavailable")`，点击等于没反应。新增 `writeClipboard`：先试异步 Clipboard API，**缺席或 reject 都回退**到 `textarea` + 选区 + `document.execCommand("copy")`（deprecated 但未移除，也是该环境下唯一可行的路）。两处细节进注释：辅助节点用 `position: fixed` + 透明而非 `display: none`（未渲染的元素没有选区可复制），且**在 `finally` 里 `remove()`**（抛异常也不把可聚焦的野节点留在文档里，否则每次点击漏一个）。

- **验证**：`make web-check` 全绿（eslint / `tsc --noEmit` / prettier / `next build`）；vitest **242 → 256（+14）**：`codetext.test.ts` **+10**（`blockLanguage`：`language-bash`、多 class、大写归一、`language-` 空、非字符串 className、嵌套一层、无标签=null；`writeClipboard`：clipboard 存在时**不碰 DOM**、无 clipboard 走选区回退且**带着同一段文本**且 attach/remove 成对、clipboard reject 后仍回退、`execCommand` 返回 false 与抛异常各自 false 但仍清理、无 `document` 时 false；回退路径把焦点交还给点击前那个元素，且没有它时也不炸）；`markdown.test.tsx` **+4**（header 显示 `bash`；`Python` 归一成 `python` 且不被改写成别的词；无信息串显示 `code`；底色断言 `bg-stone-100`/`bg-stone-200` 且 `bg-stone-900`/`text-stone-100` 不再出现）。**未做的验证**：真实浏览器里的那一次点击——本仓不引 jsdom、也不装 Playwright（§10 把它留给 M13），所以"明文 HTTP 下按钮确实复制了"目前由单元层的路径断言 + `newClientMsgId` 的同因先例支撑，尚未经人工点击确认。



### M8 T8.5 跟进（二）：中文输入法下的回车不误发

- **症状与根因**：composer 的 `onKeyDown` 判据是 `event.key === "Enter" && !event.shiftKey`，没有问「这个按键此刻归谁」。在拼音/日文等 IME 的组合态里，回车是**选词提交键**，于是候选还没变成汉字就发了一条消息，而且发出去的是那串拉丁字母（用户看到的是「我打的字不见了、还发出去了」）。根因与样式无关，纯粹是 handler 少了一个条件。

- **修法（判据做成纯函数）**：新增 `lib/keyedit.ts:submitsOnEnter(event, composing)`，回答「这次 keydown 该不该发送」。它承认**三个证人**，任一成立就判「正在组合、这一下不属于发送」，因为各家浏览器对同一件事提供的线索不一致：
  1. `KeyboardEvent.isComposing` —— 规范的答案，Chrome/Firefox/Safari 在提交候选的那次 keydown 上都会置位；
  2. `keyCode === 229`（Process）—— 遗留线索，有些引擎不维护 `isComposing` 但仍报 229；这就是代码里保留一处 deprecated 读法的理由（注释已写明：我们要的值只活在这个属性上）；
  3. 组件自己用 `onCompositionStart` / `onCompositionEnd` 跟踪的位 —— 补前两者的时序盲区：`compositionend` 晚于 keydown 的情形第 1 条已覆盖，而**两个字段都不报**的引擎由第 3 条兜住。
  `onBlur` 清该位是安全阀：引擎以「我们没看见的方式」结束组合（切焦点、候选窗被杀）时，不能让回车从此永久失效。

- **顺带定型的既有语义**（不是新发明，只是第一次写进可测的地方）：Shift+Enter 永远是换行；非 Enter 一律不发送；**Ctrl/Cmd+Enter 照旧发送** —— 本次只补组合态，不顺手发明快捷键。

- **验证**：`make web-check` 全绿（eslint / `tsc --noEmit` / prettier / `next build`）；vitest **256 → 263**：`keyedit.test.ts` **+7**（纯 Enter 发送；非 Enter（含 `"enter"`、`"Enter "`）不发送；Shift+Enter 换行；三个证人各自判住手；组合结束后的下一个 Enter 恢复正常；字段缺失按「未组合」处理而非乱猜；常量 229）。**未做的验证**：真浏览器里用拼音敲一次候选再回车 —— 本仓不引 jsdom、也不装 Playwright（§10 留给 M13），这条靠「三个证人的并集」覆盖，尚未经人工确认；若仍在某引擎下误发，缺的那个证人就是下一步要补的那一个。

### M8 T8.6：运行中引导 —— `/steer` 写行、turn 边界注入、输入不阻塞

- **任务要求**：§9 T8.6 行——`/threads/{id}/steer` + loop 在 turn 边界注入 + 前端输入不阻塞。验收：长 run 中追加指令被采纳。开工前三问由用户选定（见下）。

- **三个决定（开工前用户选定）**：① **parked 时允许注入、排在答案之后**（不是 409「先答那张卡」，也不是改审批卡句子）——审批中正是最需要引导的时刻，而"卡片看不见新指令"这件事由响应的 `run_status` 与转录上的 queued/未读到 三态句子说清，不需要把引导塞进 interrupt 的载荷；② **`message.steered` 成为一个事件值**（词汇表自 T4.4 冻结以来第一次加值，26→27）——"模型读到了"只能在 turn 边界由 loop 说，客户端无法推断，而它正是验收语句的唯一可观测点；③ **run 活着时 Enter 直接变引导**（而不是另设一个引导输入区），撞上新 run 才回落。

- **"引导 = 一条 message 行"是本片的支点**，不是省事：① 跨重启不丢——`render_history` 从行重建时就带着它，续跑不需要任何"重建队列"的代码（对比 T8.2/T8.4 需要 `latest_for_tool_call`/按行重落 effect）；② 无新表、无新列、无迁移，`test_db_migrate` 的结构守卫一字不动；③ 幂等共用 §7 已有的 `idx_message_client_msg`（双击/重试不注入两次同一指令）；④ 转录里它出现在用户实际写它的位置，"哪条属于哪一轮"由已有的 `run_id` 分组规则决定，不需要新读面。**代价成文**：行序不等于模型读序（见下条），这是选择的一部分而不是遗漏。

- **本片真正的正确性关口是行序，不是端点**：工具执行期间落库的引导行，`seq` 天然排在「开调用的 assistant 行」与「答调用的 tool 行」之间。`render_history` 按 `seq` 发 ⇒ `[assistant(tool_calls), user, tool]` ⇒ 严格网关 400。T4.4 的 `repair_history` 只补**缺失**的行，`check_tool_call_integrity` 只看**有没有被答**，两者都不看**紧邻**——所以这个洞在 T8.6 之前没有生产者，落地当天才有。修法是新纯函数 `regroup_tool_answers`：逐 turn 开窗（扫到下一条 assistant 停），把该轮自己的 tool 答案提到 opener 之后、把其余行（引导）留在答案之后。三条边界写进用例：不属本轮的 tool 行**不动**（把它拖上来就是伪造配对，stray 是更该显形的事实）、窗口不跨 turn（否则答案会跳过别人的 turn）、已合法的历史零改动且不计 note。note 用独立码 `regrouped_tool_answers:N`，因为"顺序错"与"行缺失"是两种事故（运维要知道上一次是崩了还是被打断了）。
- **在世与重放仍然逐字节相同**：注入的文本由 `steer_content` 走 `render_history` 同一个渲染器产出（因此"某天真给 user 行加个包法"时引导自动跟上），而 `regroup_tool_answers` 使重放落在同一位置。有用例直接比两者（roles + contents 逐条），且它是**真栈真库**跑出来的：`SteerDuringTool` 在工具执行中写行，于是 DB 里确实是 `[user, assistant, user, tool, assistant]` 这个坏序。
- **watermark 的种法是跨重启不重不漏的全部**：新 run 种在开局行的 `seq`（否则 run 把自己的开场白当引导再注入一次）；续跑 run 种在**刚渲染进 context 的最大行 `seq`**（`resume` 里 `rows[-1].seq`）——崩溃前落的引导已经在历史里了，从 0 起会让模型把同一条指令读成两次坚持。游标本身**不入库**：它是活 task 的内存事实，持久化需要一个新列，换来的只是把 `message.steered` 换个地方再写一遍（同 T8.4「效果不入库」的姿态）。
- **但"不重"的代价是"谁来报"**：同一个 watermark 让队列**永远看不见**崩溃前的引导行，于是面板会对一条模型已经收到的消息永远显示"queued — read at the next turn"。这是落地后手动重启冒烟（park → steer → 硬杀进程 → 重启 → resolve）测出来的，不是想出来的：`delivered=resumed`、run 正常完成、行序确实是 `[user, assistant, steer, tool, assistant]`，而 `message.steered` 一帧都没有。修法是给 `ResumePoint` 加 `adopted_steers`（`_adopted_steers(rows, run_id)` 挑出本 run 有标签且渲染非空的行），loop 在第一个边界**只报告不追加**：同一支帧、同一条 note，content 不再进 `context`（用例同时钉"文本只出现在一次请求里"与"空 `message_ids` 不发帧"）。**这条是"引导=行"这个支点的账单**：选择在别处省下的东西（无队列重建、无新列）在这里必须补一个作者，否则省下的就是用户的真相。
- **写侧走 `_ThreadGate`，理由不是并发礼貌而是可达性**：`submit` 是"先渲染历史、后写开局行"，若引导插在两者之间，它会拿到一个**低于 origin 的 seq** ⇒ 任何 watermark 都读不到它，而转录上看起来像 agent 无视了一条已存消息。同锁之后：要么完全在 submit 之前（无 active run ⇒ 具名 409），要么之后（seq 必然高于开局行）。有一条 gather 并发的用例钉住"落不到开局行之下"。
- **存原文，只拿空白做判据**：`content.strip()` 只用来判"有没有话要说"，入库与注入都用**原文**（与 `submit` 同一条规则）。引导常常是一段粘贴进来的片段，缩进在那里是内容（围栏代码块、对齐的 diff），先 strip 再存等于悄悄改写用户的话。界（4000）量的是原文长度，因为它约束的是"模型会收到多少"，不是"其中有多少是空格"。
- **两个界的取向**：`MAX_STEER_CHARS`=4000 而开局一回合仍是 100 000 —— 引导是一句校正，不是第二份任务书；被拒时 `details.use_instead` 指名"等这轮结束发成消息"，即不沉默、也不假装容量无限。`MAX_QUEUED_STEERS`=8 且**越界是拒绝不是挤掉**（丢一条用户被告知已存的引导，比让他等一下更坏）。排队数读法是"`seq` 高于该 run 最新 assistant/tool 行的 user 行数"，会**略微多算**一个边界（正在跑的那轮已注入但还没出行），方向是安全的：过早说"还没追上"胜过放宽一个能让 run 自己撑爆上下文的界——这条多算连同理由写进了 `count_steers_pending` 的 docstring。
- **拒绝都具名，因为前端要分支**：`no_active_run`（→ 前端把它当新回合发出去，这是本片唯一自动做的回落，理由：用户按 Enter 的意图始终是"把这句告诉 agent"）、`steer_queue_full`（带 `waiting`/`max`）、`duplicate_client_msg_id`（同一 key 落在别的行上 ⇒ **不谎称 replay**，`find_by_client_msg_id` 故意不载 parts，所以这里补一次 `get()` 才能判 `kind`——这条是测试逼出来的，见"验证"）、400 空/超长（带 `field`/`max`/`given`）。body 无 `run_id`（客户端指 thread，服务端定 run）、无 `attachments`（形状未定义的东西不接第二条通道）；用例断言响应键集合恰好是那六个，多一个字段就是线改动。
- **不变量#1 的读法据此定型并写进 architecture §3**：约束的是 run **产出**的内容（assistant/tool 行、usage、状态、事件），**user 行属于用户的动作**——`POST /messages` 从来就在 loop 之外写那条行。引导不构成第二个 writer，因为**只有一个读者**（该 run 的 task 在自己的边界按游标取）。
- **前端面**：`useChat.send` 按折叠里是否有未终态的 run 分流 `/steer` 与 `/messages`（判据是 `runs(view.chat)` 而非 `thread.active_run`，后者是 boot 时刻的快照）；`send` 返回 `SendOutcome`，composer 只在成功后清草稿——**这是本片顺手修的既有毛病**（旧行为：409 也把字清掉了，用户重打一遍）。回显用 `refreshMessages`（行已是真相，不造乐观气泡、不引入第二套待对账状态）；`message.steered` 帧触发同一重读，所以另一个 tab 也追得上。`reduce.ts` 折 `steers: messageId→turn`（只存"读到没有"，内容仍只来自行；空 `message_ids` 计入 `ignored` 而不是当成"已采纳"），`transcript.ts` 给引导行三态句子：`queued — read at the next turn` / `read at turn N` / `not read this run — it is in the thread for the next one`（第三态是诚实版：run 结束了还没读到，句子说的是下一 run 会在历史里读到它）。**引导行仍按规则 3 断卡**：合并进 run 卡会掩盖"run 是在被打断之后继续的"这个真实次序。run 中 placeholder 与提示行改口，`stop` 按钮不动。

- **验证**：`scripts/dev_fake_provider.py --interrupt-demo approval --chunk-delay-s 0.2` + curl 实测过一遍全链（park → `/steer` 202 `run_status=awaiting_input` → 同 `client_msg_id` 重放同 `message_id` → resolve `delivered=waiter` → `GET /runs/{id}/events` 里 `message.steered seq=12 {turn:2,message_ids,chars:21}` → 行序 `[user, assistant, steer, tool]`）；硬杀重启后同数据目录再 resolve 则暴露了上面那条"谁来报"的账单。新增 `tests/unit/test_agent_steering.py` **19 例**（标签是唯一行差异 + 标签不改模型所见的字节、只读 watermark 之上的行、读过不再返回、origin 不是自己的引导、**续跑不重注入**、升序与每边界上限（溢出留给下一边界而非丢弃）、空内容行被消费而非卡住游标、他人 run 读空、别的 run 的行不算进来、注入字节 == `render_history` 输出、`SteerMessage` 无多余字段、`count_steers_pending` 的三态（未读/已读/忽略未标记行）与属主界、**run 自己的行不吃掉批次**（role 过滤在 SQL，否则批大小之内的 assistant/tool 行会让引导晚一轮）、两常量的相容性断言、`limit<1` 拒）；`test_agent_loop.py` **66 → 83（+17）**（边界注入且**不注入到达当轮**、注落在 tool 答案之后、一边界一帧且 `message_ids` 保序、稳定 note 只一条、未接线时既不读也不报、cancel 与 wall-clock 出口都不问队列、队列抛错 ⇒ run 落 `failed/internal_error` 且异常外抛、`regroup_tool_answers` 五例（坏序修好且 integrity 干净／合法序零改动 no-op／答案与笔记各自保序／非本轮答案不动／不跨 turn 拖拽）、`repair_history` 的两条 note 相互独立、**真栈逐字节回放同一性**用例、续跑重放报告 `adopted_steers` 且**不重复追加**、空采纳不发帧）；`test_api_steer.py` **20 例**（含 park→steer→**硬杀进程→重启→resolve** 的两进程用例：引导只被读一次、`message.steered` 由 `adopted_steers` 补报、行序确实是那个坏序；边界采纳、parked 排在答案之后、一 run 两次引导且顺序为证、行是那条 run 的行（`kind:'steer'` 载荷逐字段）、`message.steered` 在 `event_log` 里且 `turn=2`、`params_json` 一条 note、`no_active_run`×2（无 run / run 已结束）、队列满不挤掉旧行、`client_msg_id` 重放为一行、key 他用的行为、跨用户 absent、空/超长各 400、401 与缺 CSRF 403、body 带 `run_id`/`scope` 不能选 run 且响应键集合封闭、parked 时引导**不**算回答（interrupt 仍 pending、run 仍 `awaiting_input`）、答案落地后引导只被读一次、submit 竞态不落开局行之下、**存原文不 trim**且模型收到的就是存的那些字节）；守卫同步：`test_agent_events.py` 的 `PUBLISHED` 集 +27 的说明（该文件按值参数化 ⇒ 集合每加一个值就多一条用例）、`test_typescript_codegen.py`（`len(enum)==27`、`SteerBody`/`SteerAccepted`/`MessageSteeredPayload` 进 WIRE 否则完整性守卫即红）、`test_permissions_grants.py` 的 `WRITE_ROUTES` 加该路由并注明"写 message 行、不写 grant"（同文件的名字黑名单仍过）、`test_api_threads.py` 的 openapi 面加 `/steer` 与 202 响应。web：**vitest 263 → 281**（`reduce.test.ts` +6：折叠 map、两次边界合并不覆盖、重放幂等、空 `message_ids` 计 `ignored`、终态帧后仍为已读、**不造气泡**；`transcript.test.ts` +7：三态句子、无 fold 时只说"steering note"、普通 user 行不贴句子、assistant 行带同名标签不算引导、引导仍断卡；`api.test.ts` +3：路径/转义/`details.reason` 可达；`messagerow.test.tsx` +2 渲染断言），`make web-check` 全绿（eslint / `tsc --noEmit` / prettier / `next build`）。**全仓 hermetic `make test` 2674 passed**（HEAD 基线实测 **2617 passed / 4 failed**；collected 2621 → 2678，即 +57 = 56 个新用例（`test_agent_steering.py` 19 + `test_api_steer.py` 20 + `test_agent_loop.py` 66→83）+ `PUBLISHED` 多一个值带来的 1 个参数化实例；live/docker 56 例仍 deselect），`make lint` 全绿（含 `gen-ts-check` 无漂移，518 行）。**注**：`test_shipped_config.py` 两例与 `test_api_tools_e2e.py` 两例在本片开工时即为红（`947defd` 放开写类工具后守卫未跟着改），与 T8.6 无关；已于 r3.67 单独收口（见其索引行），因此上面那句"4 failed 为既有"只对**本片提交时**的 HEAD 成立。

- **交下去的账**：
  - **T10.3（子 run）**：`active_for` 取的是"最新的一条 active run"，父/子同 thread 并存时引导会落到**较新的那条**（即子 run）。今天无子 run 所以无歧义；T10.3 要显式定"引导进父还是进正在跑的那个子"，并把结论写进该行而不是留在本文里。
  - **T13.2（压缩）**：8×4000 字的注入界与上下文窗口的关系在此是拍的（原则已写进 `steering.py` 的注释），压缩落地时要按 `estimated_input_tokens` 重算。
  - **T13.5（运维面）**：`message.steered` 是 `ui` 可见性；若 trace 视图想显示"哪一轮读了什么"，`run.params_json` 只有那条稳定 note，逐边界信息在 `event_log`（retention 裁剪后即失）。
  - **前端**：另一个 tab 的引导可见性依赖 `message.steered` 触发整表重读（`refreshMessages` 是走全部页的 walk）。若引导变得频繁，把它升成"从 `seq` 起增量补行"需要 §7 给 `/messages` 加一个向后的锚点读法（当前只有 `after_seq` 正向翻页，够用但重）。

### 947defd 收尾：被改的 posture 与脱钩的守卫（2026-12-09，无代码改动）

- **触发**：`947defd` 把四个写类工具翻成 `enabled: true` 并加了 `bash(ls *)` 一条 allow，但三处**评审守卫**还写着旧集合 ⇒ 全仓门上有 4 个红灯，且其中一个是"配置变更没被任何 diff 注意到"的实例。

- **修的是什么**（都是守卫与文档，运行代码一字未动）：
  - `EXPECTED_ENABLED`/`EXPECTED_DISABLED` 跟着改，并把注释里"两组因由"（写类工具存在但被 T1.5 关掉 / 元工具无 handler）改成**一组因由**：今天关着的只剩没有 handler 的三个名字。同时把一条容易误读的话写进去：**`enabled: true` 不是安全声明**——能不能落盘由 `modes.py` 按 `read_only`/`destructive` 合成（`default` 问、`acceptEdits` 只预批编辑、`plan` 全拒、`bypass` 被 `disallow_bypass` 关死），这四项里没有任何一项住在这个集合里。守卫的价值恰恰是"改 posture 必须动它"，所以集合本身不写理由，理由写在注释里。
  - 权限样例用例从"三条各一种形状"改成**四条三种效果**，并把重点换成更有意义的那件事：`bash(git *)` 与 `bash(ls *)` 是**同一个 matcher 形状、两种效果** ⇒ 引擎的结论来自 `effect` 字段，不来自 pattern 看起来像什么（"这条命令看着只读"不构成放行）。顺带加一条"四条规则互不重复"的断言，免得日后有人用复制粘贴加规则。
  - `test_api_tools_e2e.py` 两处：catalog 的负面半换成 `skill_load`（它仍是"不被提供"的那个），**不是**换成另一个写工具——写工具现在是被提供的；`disabled_tool` 用例改为自带一份 shipped config 的副本并把 `write_file` 关掉。理由成文在该用例的 docstring 里：shipped 树里已经没有"有 handler 却被关掉"的工具，继续拿它当依据等于让一个**失败分类**测试取决于运维心情，而下一次 enable/disable 会"弄坏"一个其实没坏的测试。反面案例是 `unimplemented_tool`/`unknown_tool`：`skill_load` 走的是"名字在册但无实现"的码，与"部署关掉"是两件事，不能拿来替 `disabled_tool` 断言。
  - `config/README.md` 的"写类工具（…）关闭"一行改为实际姿态 + 界线所在。

- **没动的**：`config/tools.yaml` 与 `config/permissions.yaml` 本体（那是运维的决定，本片不重开），以及 `progress-history.md`/`plan.md` §9 里 T1.5/T6.5 各行的历史陈述（它们记录的是当时交付了什么，不是当前 posture 声明——当前状态看 §7 与 §6.4）。

- **验证**：`make test` **2678 passed / 0 failed**（此前 2674 passed + 4 failed，collected 数不变 ⇒ 四个红转绿，没有新增也没有删除用例），`make lint` 全绿。

### M9 T9.5：出厂示例与 `docs/skills.md` —— 让"照文档做"当场可复现

- **任务要求**：§9 T9.5 行——"示例 skills 2 个（`code-review`、`pdf-notes`）+ `docs/skills.md`（写法、评审清单、常见错）"。验收：端到端用 skill 完成一次任务；**文档步骤可复现**。开工前四问由用户选定（见下）。

- **四个决定（开工前用户选定）+ 一处改名（本片决定）**：① **第二个示例换名字**（选项"换成不依赖 PDF 的名字"）：`pdf-notes` 最自然的写法要 `pdftotext`，而 `sandbox/image/Dockerfile` 里没有 poppler，`--network none` 下运行期也装不了；再叠上"附属文件能被读、**不能在容器里执行**"（§8.4）与 `skill_load` 拒二进制，三条路都兑现不了本片的验收列。于是交付 `repo-map`——只用 host 侧只读工具，因此在 `sandbox_mode: off` 的测试树里也能真走完。**plan 原名的意图（"文档 → 笔记"）由 `summarize-file` 承担**，它已经是那个形状。② **`docs/skills.md` 拥有作者视角，`config/README.md` 收缩成运维口径 + 指针**（同一句话不许两个作者，仓库既有规矩）。③ **e2e 用出厂技能跑**，而不是又写一份自带副本的样例：样例没人 load 就是装饰。④ **附属文件的演示放进 `code-review`**（而不是留给 T12.6 的示例插件），这样出厂树里就同时存在"单文件技能"和"主干 + 按需取的判据"两种形状。

- **实现口径**：
  - **三个示例各证一件事，且互不重叠**：`summarize-file` = 最小形状（只读四件套、无附属）；`repo-map` = 多步只读、**不依赖容器**、输出四段有形状；`code-review` = 主干留正文 + 两轮判据进 `references/`（四轮清单 + 一条发现的五个字段），并且它的第 1 步**明知会弹一张审批卡**——`permissions.yaml` 把 `bash(git *)` 定为 ask，正文直接把这件事写成"那是运维的决定，不是本技能的故障"，被拒就退化并声明退化。这一条同时把 T9.4 的结论演给作者看：声明不授权，规则说最后一句。
  - **示例即规范**：每份正文都带 `when_to_use`（含"什么时候别用它"，`repo-map` 明确把单文件总结推给 `summarize-file`）、`version`、显式的"边界"小节（读不到 / 基线不存在 / 沙箱缺席 / 不许越权改文件），并要求"说读不完就说读不完"。守卫用例把这几条钉成结构而非文风偏好。
  - **正文里点名的附属文件必须存在**：`code-review` 写着 `references/checklist.md` / `references/finding-shape.md`，用例把"正文提到的 `references/*.md` 集合 == 磁盘上的集合"断成等式。理由不是美观——**指向不存在附属文件的技能会教模型发一次必然失败的调用**。
  - **`docs/skills.md` 九节的取舍**：只写"作者会踩而代码不会告诉他"的部分（成本表、字段语义、`allowed_tools` 的三张表、工具分两层、写法四条判据、指令区的责任、评审 12 问、常见错 10 行、加一个技能的五步）；"改哪些文件 + 生效方式"留在 `config/README.md`，实现细节留在 `docs/architecture.md`。三处互相指名，但**每条规则只有一个作者**。第 8 节的常见错表特意收了两类运维真会撞的：`Companion files (N, truncated)`（附属当数据集用）与"改了没生效"（没 reload，或那个 run 是旧代际）。
  - **顺带修掉两处文档漂移**（都是本片动到的段落里现存的错）：`config/README.md` 仍写"十三个内置工具已接入 loop"并把 `skill_load` 留在"默认关闭"名单（T9.3 之后是十四 + 二），`test_shipped_config.py` 里同样的停在 T9.2 的说法一并改口。这类漂移正是"验收叙述只住一处"这条规矩要防的，发现即修，不留到 T13。
  - **不写进文档的**：`pdf-notes` 那种"技能假设工具链存在"的写法一律作为**反例**出现（第 8 节的表里就是那一行"技能说跑 `scripts/x.py`，模型说找不到"），而不是给一个能跑的版本；镜像工具链的真相源仍是 `docs/sandbox.md` 第 2 节，本文只教"去查它"。

- **验证**：新增 **6 例**，全仓 hermetic `make test` **2850 passed**（基线 2844；live/docker 56 例仍 deselect）。`test_shipped_config.py` **+5**：出厂 slug 集合与索引有序一致（每技能 origin/sha/正文首行三查）、3 个参数化用例（`when_to_use`+`version` 齐、正文 ≤16 KiB、**有附属 ⇒ 正文必给调用式样**）、`code-review` 附属文件与正文点名严格对账且各自 ≤16 KiB、`docs/skills.md` 含每个 slug 与七条锚点（`MAX_SKILL_BODY_BYTES`、`16 KiB`、`allowed_tools`、`kill -HUP`、`不能在容器里执行`、`app/config/refs.py`、`拒启动`）。`test_api_tools_e2e.py` **+1**（**验收列的"端到端"**）：复制**出厂** config → 四请求（`skill_load(repo-map)` → `list_dir` → `read_file` → 文本收尾）——断 system 里三条索引行都在而三份正文一个字节都不在（`抽一条主线`/`references/checklist.md`/`只读四件套` 三个来自已提交文本的标记，改示例而不改测试就会红）、`skill_load` 回来的正文**未被包裹**且带 `declared version 1.0.0` 与 `Companion files: none.`、随后两次 workspace 读**仍是 `<untrusted>` 数据**、三行 `tool_call` 全 completed 且 `permission_effect=allow`、没有升起任何 interrupt。`make config-check` 在长到 3 个技能的出厂树上仍 **0 error**（`bash(git *)` 带 principal ⇒ 不触发 T9.4 的 warning；`deny bash(rm -rf *)` 同），摘要现在报 `3 skill(s)`；`make lint` 全绿（ruff check/format、pyright **0 error**、gen-ts 无漂移——本片**无任何线改动**）。

- **交下去的账**：
  - **T10.1**：`AgentIndex` 进 snapshot 后，把 `check.py` 剩下的 agent 循环搬进 `refs.py`（判据已在那儿），`scan_agents` 与 `config_dir`/`repo_root` 参数一起消失；子代理工具子集不含 `skill_load` 时索引段丢弃 + note 的路径要在真子集里跑一次。
  - **T12.6**：示例插件应带**一份技能 + 一份附属文件**，用来演示"别的树贡献的技能同样受 T9.4 的门与第 6 节的指令区规则"——`docs/skills.md` 第 6 节已把这条责任写成文，届时用可运行的例子接住。
  - **T13.7**：出厂示例进了指令区，安全审查值得按 `docs/skills.md` 第 7 节那 12 问把三个示例各过一遍（尤其"有没有指示模型绕过权限"那一问）。
  - **文档自身的账**：`docs/skills.md` 第 4 节的工具分层表若哪天因为某个工具从容器内挪到 host 侧（或反向）而过时，`test_docs_skills_documents_every_shipped_skill_and_door` 的锚点不会替它响——那次搬迁必须同时改这张表，改动点在 `app/tools/builtin/_exec.py` 与 `docs/sandbox.md` 第 5 节。

### M9 T9.4：技能声明的成员资格上 boot 路径 —— 顺带把"声明不授权"变成结构事实

- **任务要求**：§9 T9.4 行——"skill↔permissions 交叉校验：frontmatter 的 `allowed_tools` 必须 ∈ snapshot 启用工具集；越界引用在 `make config-check` 报 error（**运行时不再授权任何权限**）"。验收：故意引用被 `tools.yaml` 关掉的工具 → config-check 非零退出。开工前四问由用户选定（见下）。

- **四个决定（开工前用户选定）**：① **判据搬进 `ConfigSnapshot.validate()`**，而不是留在 config-check、也不是两处各跑一遍 ⇒ boot 拒启动、reload 保留旧快照且不消耗版本号，与 T9.2 的"坏 SKILL.md 与坏 YAML 同一扇门"齐平，也让 §8.5 那句"必须通过 snapshot 校验"字面成立。代价成文：装配一旦拒绝，更深一层的 audit（agents/rules/hooks/plugins）就整段跳过，只剩"先修这些"那句告警——而这正是 T9.2 已经接受的形状（一条坏 YAML 早就有这个后果）。② **`model ∈ allowed_models` 一起搬**（同一个循环、同一扇门）：同一份 frontmatter 的两个字段不该有两套严格度。③ **新增 skill↔permissions 的交叠判定，级别是 warning**：行标题里的"permissions"那一半由此才有实体，而不只是跟 `tools.yaml` 比名字。④ **插件贡献的技能同判 error**：出口是 `plugins.yaml` 的 `enabled`（ADR-011 本来就把这条做成运维杠杆），因为"警告并丢掉那一条"会让能力面静默变小（§4）。

- **实现口径**：
  - **一个判据、两个读者**：新 `app/config/refs.py` 装 `check_tool_reference`（从 `check.py::_check_tool_reference` 逐字搬来，一字未改，连"§3 CI example, T9.4"的尾注都还在）、`enabled_tool_names` / `mcp_server_state` 两个派生，以及 `skill_reference_issues`。搬的原因不是"放哪都行"，而是**方向**：`snapshot` 不能 import `check`（`check` import `snapshot`），而同一份判据必须同时服务 boot（技能）与 audit（agents/rules，`must_be_enabled=False` 原样）。`_reference_issues` 的技能循环整段删除 ⇒ "装配成功"本身已经意味着技能引用被判过，check 侧再判一遍只会多出第二个作者（用户选项三拒绝的正是这个）。
  - **finding 的三处口径**（写进 refs 的模块 docstring，因为它们是"下一个人改这里会踩"的部分）：`source` 指向**要改的那个文件**（技能自己的 `SKILL.md` 显示路径，不是 `tools.yaml`——写错的那行在技能里，被拧的旋钮只在消息里点名）；`path` 就是 frontmatter 的键名（`allowed_tools` / `model`，沿用 T9.2 起审计面的拼法，`dump`/`report` 的读者认得这个地址）；**级别跟"这事存不存在"走**——引用根本无法兑现是 error（这一代不该存在），引用能兑现但部署决定拦它是 warning（两个已评审文件在打架，两边都可能没错）。
  - **"启用"读 `tools.yaml`，不读 registry**：`enabled_tool_names` 只问 `BUILTIN_TOOL_NAMES` × catalog 的 `enabled` 位，不问"这个 build 有没有 handler"。后者是 `ToolRegistry.build` 的事（出厂六个名字正故意等着 M8–M10），并进来会把"技能声明了一个还没写的工具"从 warning 升成拒启动，而 roster 的常态恰恰是声明在前、实现在后。
  - **deny 交叠只用既有匹配语义**：判"这条规则把整个工具拦死" = `effect is DENY` 且 `principal is None` 且 `parse_pattern(...).matches_tool(ref)`。不另写第二套"覆盖"判断：`bash(rm -rf *)` 带 principal ⇒ 拦的是命令不是工具；`mcp__fs__*` 是语法里唯一合法的前缀通配 ⇒ 拦的是整台服务器，算；`*` 这种全局通配语法上就不存在，所以"无条件 deny"只可能是精确名与 MCP 命名空间两种形状。读的是**合并后**的规则表，插件的 deny 与运维的 deny 同效力（§4 的并集）。一个引用若已因"不存在/被关"报错，就不再叠第二条。
  - **`snapshot.issues` 自此装 cross-file warning**（顺带修掉一个既有漏洞）：装配里 `issues=` 原来只收 `all_issues` 的 warning，`validate()` 的结果只在"有 error 就抛"那一步用一次，warning 算完即丢。T9.2 时没有后果（`validate` 只产 error），T9.4 之后有了，于是装配把 `validate` 的 warning 折进快照自身——`app.config` CLI、`report`、`/capabilities` 读的还是那一个字段。**连带**：`ConfigStore.swap` 对每个候选还要再跑一次 `validate`，同一句话会出现两遍，所以 `dedupe` 从 `check.py` 上移到 `app/config/issue.py`（store 够不到审计模块，而两边都要"一次错误一行"）。
  - **"运行时不授权"钉成两层**：AST 守卫扫 `app/permissions/**` —— 不许 import `app.skills.*`、不许读 `.skills` 属性、连 `allowed_tools` 这个字符串常量都不许出现（最后一条专门防"从字典里按名字取字段"那种绕开 import 的写法），`engine.py` 原有的向上 import 黑名单同步加 `app.skills`；行为侧把 6 种声明（`None` / 空 / 更窄 / **更宽**（`bash`+`write_file`+`delete_file`）/ 被关掉的 `task` / 根本不存在的名字）喂进真引擎，三个工具 × 两个 mode 的 `PermissionResult` 与"完全没技能"时逐字段相同。两层是刻意冗余：守卫防"有人把字段接进来"，行为用例防"接进来了但换了个形状"。
  - **运行时一行未改**：引擎、装配、提示词渲染、`/capabilities` 全部原样。`skill_load` 的头行文案（"it asks for these tools"）在 T9.3 就已经把话说对，本片只把它那条指向 T9.4 的注释改成结论（规则说最后一句）并指到上面两个用例。

- **验证**：新增 **24 例**，全仓 hermetic `make test` **2844 passed**（基线 2820；live/docker 56 例仍 deselect）；新模块 `app/config/refs.py` **100% 语句覆盖**。`test_config_snapshot.py` **+15**：`tools.yaml` 关掉 `bash` + 技能声明 `[read_file, bash]` ⇒ `load_config` 抛且**只剩一条 error**（同一条声明里的 `read_file` 是合法收窄，不多嘴）、两条 `mcp__…` 畸形引用各报一条且都指名期望的拼法、`model` 越界同门拒绝、纯收窄与 `allowed_tools` 缺席（inherit）零 finding、5 个参数化的 deny 交叠（精确名 warn／带 principal 不 warn／别的工具不 warn／`mcp__*` 与 `mcp__fs__*` 各自只对本命名空间说话）、`mcp__fs__*` 对声明的 `mcp__fs__read` warn、**reload 被拒且旧代际仍带旧声明**（版本号不消耗）+ 改 `tools.yaml` 放行即 v2、插件技能同判（operator 自己那条一声不响、finding 指插件目录里那份文件）、手工拼的候选被 `swap` 拒（证明 `validate` 是唯一作者、绕过装配也拦得住）、reload 报告里那条 warning 只出现一次（`dedupe` 搬家不为空）、一条读不懂的 deny 规则被**跳过**而不是让 validation 抛出——也不退化成"拦下一切"。`test_config_check.py` **+2**：CLI `check` 对"roster 关掉 `write_file` + 技能声明它"**退出 1** 并打印那条 ERROR —— **验收列字面命中**；deny 交叠的 warning 经 `snapshot.issues` 抵达审计面。原有三例（disabled / unknown / MCP 引用）不改一字仍过，disabled 那例加断"这一句全程只出现一次 + 伴随『更深审计被跳过』"。`test_permissions_engine.py` **+6**（同一参数化）、`test_skills_index.py` **+1**（AST 守卫；实测扫到 7 个文件，非空转）。`make lint` 全绿：ruff check/format、pyright **0 error**、config-check **0 error** + 既有 2 warning、gen-ts-check 无漂移（本片**无任何线改动**）。真 CLI 冒烟（tmp 树，非出厂树）：越界技能 ⇒ `check` 退出 1、`dump` 说 "this config would not start"——T1.6 起就有的那句话，自此字面为真。

- **交下去的账**：
  - **T9.5（`docs/skills.md`）**：`allowed_tools` 越界现在是**拒启动**（不是"报个 error 然后照跑"），插件技能同判、出口在 `plugins.yaml`；作者口径要写清"声明≠授权"——写"本技能只用只读四件套"是有意义的说明，但不是保证，运行时能不能用仍由规则决定。
  - **T10.1**：agents 进快照后，`_reference_issues` 剩下的 agent 循环（tools/exclude_tools/model/permission_mode）搬进 `refs.py`——判据已经在那里了，**别写第二份**；`config_dir`/`repo_root` 参数与 `scan_agents` 随之消失。
  - **T12.5**：插件贡献工具时 `enabled_tool_names` 要扩成"内置 ∪ 插件 ∪ 已连 MCP"，`check_tool_reference` 里那句"plugin-contributed tools land with T12.5"届时改口（今天一个插件工具名会被判成 unknown reference）。
  - **T13.7**：一个第三方技能现在能把宿主服务拒在启动外，值得在安全审查里单独走一遍"装一个包"与"服务起不来"之间的距离；真要收紧，改动点是 `skill_reference_issues` 里的 `origin` 分支（`operator` vs `plugin:<name>`），不是快照层，也不是 `ToolSpec`。

### M9 T9.3：`skill_load` —— 渐进披露的取回侧，与它的信任边界

- **任务要求**：§9 T9.3 行——system 只带索引（name/description/when_to_use）；`skill_load(name)` 返回正文 + 附属文件清单（只读、限 workspace/skill 目录）。验收：e2e「先 load 再执行」、system token 不随 skill 数量线性膨胀。开工前三问由用户选定（见下）。

- **三个决定（开工前用户选定）**：① **所有 skill 正文一律免包 `<untrusted>`**（我原先推荐按出处分支——operator 树免包、插件正文仍包，理由是 ADR-011 把 `trusted` 只给进程内 Python；用户选了更简单的一条线：**装配期就被评审过的内容就是指令**，不分出处。代价成文在下面第 6 条，并写进 architecture §3 不变量 5 / §6.4 / §8，而不是留在本会话里）。② **`skill_load(slug, resource?)` 一个工具两种问法**（放弃"只给清单"：那会让清单成为装饰——正文里写"跑 `scripts/x.py`"的模型永远打不开它；也放弃另开 `skill_resource`：catalog 每一项都是每个请求付的钱，而 T10.1 的工具收窄面要同时管两个名字）。③ **不设每 run 加载次数上限**（上下文预算已有唯一作者 `max_turns`/`wall_clock_s`，压缩归 T13.2；再加一个只有本片知道的数字就是第二个作者）。

- **实现口径**：
  - **正文不读盘，读 `ctx.snapshot.skills`**：`ToolContext.snapshot` 早就是 run 出生那代（T6.8 起），所以本片**不需要新接缝**——与 T8.3/T8.4 的 `questions`/`plans` 不同形，因为这里没有进程态，只有一份已经装配好的数据。用例直接把 `SKILL.md` 改了再调同一个 ctx，答案分毫不变；这条同时把"请求路径上没有文件系统"做实（architecture §6.4 对渲染层的要求）。
  - **豁免住在渲染层，而不是 spec 上**：名单 `INSTRUCTION_RESULT_TOOLS` 在 `app/agent/context.py`——**决定"哪些输出算数据"的是隔离区的所有者**；如果它是一个 `ToolSpec` 布尔位，那么任何新工具都能自证"我的输出是指令"，等于把 §8.5 的边界交给想越过它的人。默认是包裹：未知名字、旧行、MCP/插件工具全被包（名单是 1 项的集合而不是"只读 ⇒ 可信"的推断）。守卫用例钉两件事：`== {"skill_load"}`，且名单里每一项都是只读、非毁数据的 builtin。
  - **两侧共用 `render_result`**：`loop._tool_message`（在世轮次）与 `ContextBuilder` 的历史重渲染原先都直接调 `wrap_untrusted`；现在都调 `render_result`，豁免是这一个函数里的一个分支。这是"在世 context 与重放历史逐字节相同"这条既有契约（T4.4/T8.6 反复用过的）不被新分支劈开的唯一办法，e2e 里也真的按两次请求的字节对比来验。
  - **免包 ≠ 免中和**：技能正文里的 `</untrusted>` 仍被改写成 `&lt;/untrusted>`。否则一段技能文本就能替**别的**（真正不可信的）内容关掉隔离区——豁免的是这一条内容的身份，不是整个标记体系。同时豁免后的内容自带标签行（`# skill: <slug> (declared version …)`）：包裹本来是身份来源，免了包裹就得让文本自己说清是谁的字节（模型侧与转录侧都要）。
  - **附属边界不自己写**：本片最初手写了"lexical + realpath"两段检查，测试当场抓到它是**死码 + 重复作者**（`_bad_spelling` 已拦掉所有 `..`/absolute，后面的 lexical 分支永不可达；而"在 workspace 里"和"在技能目录里"是同一个语义）。改成复用 `app.workspace.paths.resolve_within`——本仓唯一的 realpath 包含性实现（拒绝空/absolute/NUL、压平符号链接、分隔符边界感知），拒绝文案自己写（它的原文讲 workspace，对技能是错的），且**任何一条拒绝都不含 host 路径**（§8.6）。附带效果：`sub/../outside.md` 这类"包含在内的 `..`"被正确当作普通路径处理（文件不存在就说没有），而不是被一条手写规则误杀。
  - **一次结果的量被钉死在 16 KiB**：正文界与附属界同为 `MAX_SKILL_BODY_BYTES`。理由不是对称好看，而是**避免溢出成 artifact**——渲染器对 spilled 结果的引导语是"用文件工具去读"，而文件工具只见 workspace、看不见 `config/`，那句话会兑现成一个死循环。T9.1 当年留下的"正文必须装得下"的账，在这里对上。
  - **清单是可操作的清单**：条目写成相对 POSIX 路径 + 大小，并在标题里直接给出 `skill_load(slug="…", resource="<path>")` 的调用式样；深度 ≤4、条数 ≤100，**截断要说出来**（`listing truncated`）而不是静默少列。符号链接目录标 ` @` 且不进入（否则一次列目录就变成遍历宿主树）；某一项 stat 失败只让它自己少一个大小标签（少一条名字比失败一次调用更可原谅），目录不可读只让清单少一支。参数名用 **`slug`** 而不是 §9 原话里的 `name`：索引行本来就说"call `skill_load` with the slug"，且 T9.1 之后 slug 是地址、`name` 只是它的一次声明——两个词混用等于让模型在两个身份之间猜。
  - **审批姿态**：`kind=read` + `read_only` ⇒ 属性表直接 allow ⇒ ① 不会有一张"批准加载技能"的卡叠在上面（同 T8.3 对 `ask_user` 的理由），② 从 plan 模式内部也合法——带着规程做计划正是计划的一部分。`permission_target` 返回 slug，因此规则能写 `skill_load(pdf-notes)`：收窄留给 T9.4。
  - **开关与实现同一个改动**（`test_config_schema.py` 的守卫逼着走）：`skill_load` 离开 `_unimplemented_entry`、`tools.yaml` 翻 true，连带 roster 13→14、默认关闭名单 3→2、`_NOT_YET_IMPLEMENTED`、`EXPECTED_ENABLED/DISABLED`、默认 catalog 断言，以及把 `test_api_tools_e2e.py` 里"在册但无实现"的鉴别样本换成 `task`（r3.67 立的规矩：失败分类测试不能取决于运维心情）。`/capabilities` 那条"列了 skills 但 `skill_load` 没开"的既有不一致因此自动消解——不需要为可见性另写规则。
  - **成片代价（用户选定线的账单）**：一个 `enabled` 但未 `trusted` 的插件贡献的 skill 正文，与 operator 树的正文一样落在信任区内。也就是说插件作者能向模型提交指令，而不仅仅提交数据。边界并未被抹平（`trusted` 仍然是进程内 Python 的闸门，ADR-011 原样），但这条新界线要说清：插件的 skill 文本因此与 `plugins.yaml` 那一次提交同级——是被评审的内容。将来若要收紧，正确做法是把 `trusted` 与"指令豁免"在渲染层连起来，而不是给工具加自证开关。
  - **不做也不预建**：容器挂载 `config/` 资源（附属文件能被读、**不能被 bash 执行**——沙箱只挂 workspace，§8.4；这条写进 config/README 与 §6.4，因为它是写技能时会踩的第一坑）；web 端专门的"已加载规程"卡（现有 tool card 的预览已经说清）；`docs/skills.md` 归 T9.5；run 侧的"用过哪些技能"聚合视图（`dump` 的 sha + 转录里的调用已足够，聚合归 T13.x）。

- **验证**：新增 `tests/unit/test_tools_skill_load.py` **45 例**（spec 四属性 + 派生 schema 的两参数/`required`/`additionalProperties:false`/无 `title`；豁免名单守卫；正文头只列声明过的事实（bare frontmatter ⇒ 无括注）；清单排序、大小标签、SKILL.md 不重复出现、点条目跳过、深度上限外不列、截断显式声明、符号链接目录标 ` @` 且不进入、某项 stat 失败只掉标签（`FileNotFoundError(errno.ENOENT)`——errno-less 的 OSError 会被 pathlib 抛出，这一点是测试逼出来的）；**改盘不改答案**（invariant #6）；未知 slug 的两种拒绝（有技能 ⇒ 具名到上限并说"and N more"，无技能 ⇒ 说清是空树）；`resource` 的正读与七种拒绝（`..` 越界、absolute、NUL、`~` 当作普通名字、不存在、是目录、子路径不存在），每条都断"不含 host 路径"与"不含 `config/skills`"；符号链接逃出不跟随；二进制/超 16 KiB 拒绝且仍列出可读项；chmod 000 的文件与子目录（带 euid==0 跳过守卫，照 `test_config_trust.py` 的先例）；渲染层四组断言——免包仍中和、六种其他名字（含空名/未知名）一律包裹、`status="error"` 仍标；提示词五组——投影只带三字段且不含正文、索引段有 `- slug: description` 而无步骤、catalog 没这个名字时段落被丢弃并有 note、**body 变大 400× 系统提示词字节与估算 token 完全相同**、每条技能的成本有界）；e2e **1 例四请求**（`test_a_skill_is_loaded_then_followed`，自带 config 副本 + 自己的技能文本）：第 1 个请求只有索引、第 2 个拿到未包裹的正文与清单、第 3 个拿到附属文件、**第 4 个请求里 `read_file` 的结果仍然被包裹**（证明豁免没把整段对话的规则拆掉），三行 `tool_call` 全 completed、`permission_effect=allow` 且没有任何 interrupt 升起。既有面同步：roster 14、默认关闭名单 2、`_NOT_YET_IMPLEMENTED`、`EXPECTED_*` 与默认 catalog 断言、modes 矩阵 +1 形状（4 个格子，双向镜像仍过）、e2e 的无实现样本换成 `task`、`tool_helpers.make_snapshot(skills=…)` 新接缝、`app/api/capabilities.py` 与 `app/skills/__init__.py` 里停在 T9.2 的说法改口。出厂树上另跑了一次现机冒烟（真装配 + 真渲染）：`snapshot.skills == ('summarize-file',)`（origin `operator`）、索引段渲染成一行 `- summarize-file: 读取 workspace 内文本文件并产出要点式摘要 — use when: …`、`skill_load` 的答案以 `# skill: summarize-file (declared version 1.0.0; it asks for these tools: …)` 开头且**未被包裹**，正文未出现在 system prompt 里。`app/tools/builtin/skill.py` **100% 语句覆盖**；全仓 hermetic `make test` **2820 passed**（基线 2769，+51 = 45 新 + 1 e2e + 4 矩阵格 + 1 参数化行；live/docker 56 例仍 deselect）；`make lint` 全绿（ruff check/format、pyright **0 error**、config-check **0 error** + 既有 2 warning、gen-ts-check 无漂移——本片**无任何线改动**）。

- **交下去的账**：
  - **T9.4**：`allowed_tools`/`model` 的引用完整性移到 `ConfigSnapshot.validate()` 时，注意措辞与 `path` 沿用 `check.py` 现有的（`allowed_tools`、`model`），且 `entry.doc.source` 已是显示路径——不要在快照层重造一套 finding 形状。**本片留的一个真问题**：`skill_load` 的 `permission_target` 让规则能按 slug 收窄，但 `allowed_tools` 目前只是"声明"（不进引擎），于是"技能声明只用 read_file"与"规则给它开了 bash"是两件并存的事；T9.4 要定谁说最后一句话（本片的立场：规则说最后一句，声明只是提示词里的一句话，且头部 `it asks for these tools` 明写"asks"而非"grants"）。
  - **T10.1**：子代理的工具子集可能没有 `skill_load` ⇒ 索引段按既有判据丢弃并记 note；届时 `/capabilities` 的 agents 也改读 `AgentIndex`，`scan_agents` 与 `config_dir`/`repo_root` 参数一起消失。
  - **T13.2（压缩）**：加载次数无上限的账落在压缩上——一个把 12 个技能全 load 进来的 run 现在会带着 ~190 KiB 历史继续走。
  - **T13.x（运维/trace）**："这个 run 用了哪一版技能"目前有两个真答案：`run.params_json.config_version` + `dump` 的 `content_sha256`。若要做成视图，读的是这两处，不需要新列或新事件。
  - **信任**：如果将来要给插件 skill 分级，改动点是渲染层那份名单（把 `origin` 传进去判断），不是 `ToolSpec`——同时 `INSTRUCTION_RESULT_TOOLS` 的守卫用例要跟着从"名单 == {skill_load}"改成语义化的判定。

### M9 T9.2：`SkillIndex` 进 snapshot —— 一次装配一次扫描

- **任务要求**：§9 T9.2 行——`SkillIndex` 进 snapshot：扫 `config/skills/` + `config/plugins/*/skills/`，内容 sha256 变更 → reload 后新 version 生效；thread 启动时读当前快照。验收：改文件→reload→index 更新；未 reload 时旧快照不变（不撕裂）。开工前四问由用户选定（见下）。

- **四个决定（开工前用户选定）**：① **坏 SKILL.md = error ⇒ 拒启动，reload 保留旧快照**（放弃"warning + 跳过该条"：那会让一个拼写错误静默缩小能力面，正是 §4「absent 不得与 empty 静默不同」反对的方向；也放弃"boot 侧 warning、check 侧 error"的渐进：两个表面对同一件事给两种结论，恰好与本片"一个判据一个作者"的目的相反）；② **两个根都扫，只算 enabled 插件**（§9 字面；`enabled` 装配、`trusted` 只管进程内 Python，ADR-011）；③ **扫描放进 `assemble_snapshot`，并把整个装配丢进 `to_thread`**（放弃"调用方扫完传入 + 默认空索引"：默认值就是那个会静默骗人的洞）；④ **读面全部改接**（`/capabilities`、`dump`/`report`、config-check 的引用完整性都读 `snapshot.skills`），而 `ContextBuilder`/assembly 留给 T9.3——那才是要改 prompt 字节的一步。

- **实现口径**：
  - **T9.1 答"这个文件对不对"，T9.2 答"这份快照有什么"**：`app/skills/index.py` 不新增任何文件规则，只做三件事——决定扫哪些根、给每条结果贴上出处、把结果冻成一个按 slug 有序的索引。索引**持有 `SkillDoc`（含正文）**，所以 T9.3 的 `skill_load` 读的是快照出生时那份字节：中途有人改文件不会改写在跑 run 眼前的规程（不变量#6），请求路径上也没有文件系统（architecture §6.4 对渲染层的零 I/O 要求）。
  - **"assembly is pure"这句契约改了，改的是措辞而不是纪律**：`assemble_snapshot` 现在会打开资源文件，于是 `load_config` 不再只把"读六份文档 + overlays"丢进工作线程，而是把整个装配丢进去（`asyncio.to_thread(assemble_snapshot, …)`）。换来的是结构性的"没人能忘"：生产路径上只有一个装配入口，`check.py`、`python -m app.config`、`scripts/sandbox_build.py` 与测试都从它拿快照，所以不存在"这份快照忘了扫技能"这种状态。代价是 `ConfigSnapshot.skills` 只能**默认空**——13 个 agent 层 fixture 手搓快照，它们不该被迫造技能目录；生产的 `assemble_snapshot` 永不留它为空（这条不对称写进了字段注释，而不是靠约定）。
  - **坏技能落进的是已有的门，不是新门**：资源 finding 与 loaded/overlay/merge 的 finding 一起进 `all_issues`，错误级就 `ConfigLoadError`。因此三件既有语义自动覆盖到资源：boot 拒绝、reload 失败**保留旧快照且不消耗版本号**（下次成功仍是 version 2）、异常携带**完整**诊断。一个连带后果写在这里而不是留给运维猜：config-check 遇到坏技能时 `snapshot=None`，于是引用完整性 / trust / listen / sizing 那几段都不再跑——这与坏 `settings.yaml` 今天的表现完全一致（先修语法，才谈得上别的）。
  - **hash 的对象是整文件字节**（`sha256(raw)`，与正文来自同一次读，不做第二次 `open`）：被评审的单位是文件，所以改一行注释也会让"这条技能变了"——这是刻意的**过报**，因为运维问的是"我那个 commit 生效了没有"。一条诚实的边界：它**不等于 git blob id**（git 的哈希含对象头，且 checkout 可能做 LF 规范化），所以别指望能在 `git rev-list` 里 grep 到它；它对上的问题是"运行中的这份快照对应工作树的哪一版"。
  - **出处是扫描的事实，不是路径形状**：`SkillDoc` 随片加 `root`（§5 固定 `<root>/<slug>/SKILL.md`，所以根是确定的），索引按 `root → origin` 贴标签，`origin` 用 `operator` / `plugin:<name>`（复用 `merge.plugin_label`，与 rules/hooks/MCP 同一套 provenance 词）。两个防御由此消掉：不需要"最长前缀"启发式（嵌套根会猜错），也不会把同一目录扫两遍——`_roots` 用 dict 去重且**第一个标签赢**，于是声明 `path: config` 的插件不会让每条 operators 技能"跟自己对撞"成 slug 冲突。
  - **索引的排序与唯一是结构约束**：`SkillIndex.__post_init__` 对未排序/重复 slug 直接 `ValueError`。理由不是整洁，而是索引将来是**系统提示词的一段**——顺序变了就是 prompt 字节变了，而两次启动同一份配置不该渲染出不同东西；重复 slug 则是 `scan_skills` 已经拒绝的歧义。`get()` 故意线性查（条目是个位数，而常驻 dict 是同一事实的第二份副本，`dataclasses.replace(entries=…)` 会把它留在旧值上）。
  - **读面改接消掉了两类不一致**：① `/capabilities` 此前每请求重扫磁盘，可能列出**运行快照从未装配过**的技能，现在它与 run 用的是同一 tuple；② config-check 的引用完整性此前自己扫一遍 `config/skills`，与 boot 路径是两次独立判断，现在它读的就是它即将拒绝启动的那份索引。`scan_resources` 因此改名 **`scan_agents`**（只剩 agents；它的身份规则仍保持 T1.6 原样——报 mismatch 但保留行，因为 agents 还没有索引可依附，那是 T10.1 的决定）。`report`/`dump` 的 skills 行新增 `origin` / `content_sha256` / `body_bytes` 三列，而**正文不进 report**：dump 是运维面，复制每个技能只会把 CLI 变成第二份文件。
  - **`snapshot.sources` 的语义没动**（这是本片最容易做错的一处，故成文）：它记的是"哪份**文档**组成了这份配置"，并且 `source_for()` 靠它做"local 覆盖谁赢了"的反查。把资源文件混进去不会让诊断更准，只会让那个扫描多命中。资源的事实住在 `snapshot.skills` 里，两处各有读者。
  - **绝对路径只活在内存里**：`SkillDoc.directory` / `root` 是给"要碰文件系统的人"用的（T9.3 列附属清单），docstring 里明写它们不得进 prompt 文本或 API 响应——§8 那条"宿主事实不进上下文"的边界，读者一律用 `SkillDoc.source`（§4 显示路径）。守卫从另一侧钉住：`app/api/**` 与 `app/agent/**` **不许 import `app.skills.*`**，运行时只能读快照。
  - **未做也不预建**：`ReloadReport` 不加"改了哪几个技能"的 diff（那是 T13.5 的运维面，靠 sha 对账即可得出）；不在装配里缓存上一次的解析（每文件有 64 KiB 读界，重扫成本可控且无失效问题）；`skill_load` 的 enabled 位**不动**（`test_config_schema.py` 的守卫钉着"默认关闭 == 无 handler"，开关与 handler 必须同一个改动 ⇒ 归 T9.3）。

- **验证**：新增 `tests/unit/test_skills_index.py` **17 例**（operators 树按 slug 有序 + origin；缺目录 ⇒ 空索引且**不报错**；enabled 插件贡献技能且同目录里的非法 slug 兄弟只报一条 finding；disabled 插件完全不扫；插件没有 `skills/` 不算第二次喊叫（T1.6 已有"插件目录不存在"）；**`path: config` 的插件不被扫两遍**；跨根冲突保留 operators 那份、finding 同时点名两侧；sha 随文件内容变、body 跟着变；坏技能 ⇒ 一条 error 零条 entry；`source` 是 config 相对显示路径且不含绝对路径；`get`/`len`/`iter`/`bool`；`SkillIndex` 对未排序与重复 slug 抛 `ValueError`；空索引可构造；守卫两例扫 `app/api`、`app/agent` 的 import）；`test_config_snapshot.py` **+3**（**验收那一对**：改文件→reload→live 索引描述与正文都跟上新版、sha 变了，而被 run 持有的旧快照对象 sha/body 分毫未动；坏技能 ⇒ bootstrap 抛、失败 reload 保留原对象且不消耗版本号、把文件改回来即恢复；无技能树 ⇒ 空索引）；`test_config_exits.py` **+1 / 改写 1**（`/capabilities` 报的是快照不是磁盘：改文件不 reload 仍返回旧 `when_to_use`，reload 后才跟上新值；T9.1 那条"坏技能不被列出"改成"坏技能拒 bootstrap"——前提被本片换掉了，而新断言更强：坏技能根本到不了能力读）；`test_config_check.py` **+2**（CLI 摘要多出的 `N skill(s)`；`plugins.yaml` → `snapshot.skills` → report 行的端到端出处，含 enabled=false 的那条不出现——顺带记下一条 YAML 1.1 陷阱：插件名写成裸 `off` 会被解析成布尔而报"name 必须是合法字符串"）；`test_shipped_config.py` **+1**（出厂技能在快照索引里，sha 与真实文件字节对账，正文首行为证）；`test_skills_frontmatter.py` **+1**（hash 是**文件**的：加一条注释 ⇒ sha 变而 body 不变）。另有一处排序修正值得记下：`parse_skill_file` 现在**先判目录名再读文件**，否则 `PDF/SKILL.md` 会先撞上 `SkillFrontmatter.name` 的 `SlugStr`，把"文件夹名错了"报成"字段格式错了"。`app/skills/**` **100% 语句覆盖**。全仓 hermetic `make test` **2769 passed**（基线 2744，+25 = 17+3+1+2+1+1；live/docker 56 例仍 deselect）；`make lint` 全绿（ruff check/format、pyright 0 error、config-check **0 error** + 既有 2 warning、gen-ts-check 无漂移——本片**无任何线改动**）。

- **交下去的账**：
  - **T9.3（`skill_load`）**：① 正文只从 `snapshot.skills.get(slug).doc.body` 取，**不要再读盘**（读了就把不变量#6 请回门外）；附属清单从 `doc.directory` 列，并守 §5 包含性（不许 `..` 越出该技能目录，也不进 prompt 文本）；② 翻 `skill_load` 的 enabled 位是**连带六处**的改动：`schema._unimplemented_entry`、`tools.yaml`、`test_config_schema.py` 的守卫名单、`test_config_check.py` 的默认 catalog 断言（`_UNIMPLEMENTED_NAMES`）、`test_shipped_config.py` 的 `EXPECTED_*` 集、`test_api_tools_e2e.py`（它现在拿 `skill_load` 当"在册但无实现"的鉴别样本，翻完必须换样本）；③ 本片留下的可见性不一致要在那儿定夺：`/capabilities` **现在**就列技能，而 `skill_load` 还关着——要么解释"用户能请求 ≠ 模型能加载"，要么让可见性跟开关一致（§1 当前状态里也记了这条）。
  - **T9.4**：引用完整性已经读 `snapshot.skills`，把它移到 `ConfigSnapshot.validate`（让 boot 也拦）时注意 `entry.doc.source` 已是显示路径、`path="allowed_tools"` 的拼法要沿用——别在快照层重造一套 finding 措辞。
  - **T12.4/T12.5（插件 manifest）**：届时"声明"成为权威，本片的"目录里有就算"要么按 manifest 名单过滤，要么与 `merge.py::skill_owner` 的**声明层**冲突判定显式定谁最终裁决——现在是两个作者（声明名单 vs 实际文件），不一致时会出现"manifest 没写但文件在"的空档。
  - **T13.5（运维面）**：`ReloadReport` 只有 ok/version/previous_version/issues，"这次 reload 改了什么"要靠新旧 `snapshot.skills` 的 sha 对账；若 trace 视图要显示"这个 run 用的是哪版技能"，`run.params_json.config_version` + 本索引的 sha 已经够，不需要新列。
  - **规模**：每次装配重扫全部资源树（每文件 ≤64 KiB 读界、每根一次目录遍历）。技能数量级变大时，先做的是"按 sha 缓存解析结果"，而不是把扫描挪回请求路径——后者是本片刚拆掉的东西。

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
  - **不做也不预建**：`task` 工具与子 run 派生（T10.2）、事件转发与"子 run 与 T8.4 会话 mode 的关系"（T10.3）、`todo_write`/TracePanel（T10.4；**r3.78 已兑现折叠半句**——T10.4a 改口径为消息流内折叠，todo_write 剩 T10.4b 暂缓）；子代理**附属文件**（一个 agent 一个文件；`agents/` 下的目录现在是 error 而不是静默忽略，要附属资源就写成技能的 `references/`）；`run.agent_name` 列（§6 早已存在，本片不写它）；插件贡献 agent 的**声明层**冲突判定（`merge.py::agent_owner` 与本片的"跨根实际文件冲突"仍是两个作者，与技能同账，T12.4 定夺）。

- **验证**：新增 **90 例**，全仓 hermetic `make test` **2940 passed**（基线 2850；live/docker 56 例仍 deselect）。新文件两个：`test_subagents_defs.py` **39 例**（20 个 `def`，四族参数化：6 个非法文件名 / 9 种坏栅栏与坏字段 / 3 个非正数预算 / 3 档正文界），`test_subagents_index.py` **24 例**。既有面 +27：`test_config_snapshot.py` **+15**（**验收那一对**：改 agent 文件→reload→live 索引与正文跟上、sha 变了，而被 run 持有的旧快照对象 sha/正文分毫未动；坏 agent ⇒ bootstrap 抛 / 失败 reload 保留原对象且不消耗版本号 / 改回来即 v2；**非法 tools** ⇒ 只剩一条 error 且措辞说"an agent"、`path=tools`；unknown 名字；**排除一个已关工具零 finding**（两种严格度）；越界 model；**bypass 被 policy 拒**（finding 指名 `policy.disallow_bypass`）；模式不在词汇表；policy 允许时 bypass 干净；预算越界两条各自报错 + **等值边界放行**；被无条件 deny 规则拦下只报 warning；插件 agent 同判且 finding 指向插件里那份文件；手搓候选被 `swap` 拒；空 agents 树 ⇒ 空索引）。`test_config_check.py` **+9**（四类树级 finding 经审计面各一条且 source 全在 `config/agents/` 下；空正文与超界正文；**mode 与 model 两条独立规则**；禁用工具 error；deny 交叠 warning；**CLI 退出 1 + "1 error(s)"**；摘要 `2 agent(s)`；dump 行的 origin/sha/body_bytes/四个声明值 + **不含 host 路径、不回显正文**；enabled 插件 agent 的 provenance 端到端）。`test_config_exits.py` **+2**（`/capabilities` 的 agent 行报的是快照不是磁盘：改文件不 reload 仍是旧 description，reload 后才跟上；坏 agent ⇒ 拒 bootstrap）。`test_shipped_config.py` **+1**（出厂 `reader` 在快照索引里、origin `operator`、sha 与真实文件字节对账、`name` == 文件名 stem），并把原有那条示例断言从"自己解析 frontmatter"改成"读索引"。`app/subagents/**` 与 `app/config/refs.py` **100% 语句覆盖**（93 + 74 + 68 语句，0 miss）。`make lint` 全绿（ruff check/format、pyright **0 error**）；`make config-check` 在出厂树上 **0 error** + 既有 2 warning，摘要报 `3 skill(s), 1 agent(s)`；`make gen-ts-check` **无漂移（518 行）**——本片**无任何线改动**（`CapabilityAgent` 的 `slug`/`name`/`description` 三字段未动）。出厂树现机冒烟：`snapshot.agents.names == ('reader',)`、origin `operator`、`resolve_agent` 得到 `model=deepseek-flash`（继承 provider 默认）、`permission_mode=plan`（声明）、`max_turns=10`、`timeout_s=300`、`tools=None`、`exclude_tools` 六项。

- **交下去的账**：
  - **T10.2（`task` + `spawn.py`）**：① 子 run 的一切从 `snapshot.agents.get(name)` + `resolve_agent` 出发，**不要再读盘**（读了就把不变量#6 请回门外）；② 正文经 `ContextBuilder(persona=…)` 注入，工具子集收窄后**若不含 `skill_load`**，索引段按既有判据被丢弃并留 note（`skills_index_dropped:*`）——这条路径要在真子集里跑一次，不能只靠构造空 catalog 的用例；③ `tools=None`（继承）与 `tools=[]`（一个都不要）是两个语义，收窄逻辑要分开处理；④ `max_turns`/`timeout_s` 已经是**解析后**的值，写进 `run` 行时不要再对 `settings.limits` 取 min（那会造出第二个 clamp 作者）；⑤ `task` 自身要从子工具集里默认排除（§9 行原文），而今天它 `enabled: false`——翻开关与实现必须同一个改动（T9.3 立过的规矩，连带六处：`schema._unimplemented_entry`、`tools.yaml`、两处守卫名单、`EXPECTED_*`、e2e 的鉴别样本）。
  - **T10.3（转发与会话 mode）**：`resolve_agent` 里那句"父 run 的生效档要不要覆盖 agent 声明的 mode"是**留给这一片的决定**，不要在 spawn 里悄悄实现；`ThreadModeStore` 的 key 是 `(user, thread, 代次)`，子 run 与父共享 thread ⇒ 默认共享同一生效档。
  - **T12.4/T12.5（插件）**：manifest 声明的 agents 名单与本片"目录里有就算"仍是两个作者（与技能同账）；插件贡献工具时 `enabled_tool_names` 要扩成"内置 ∪ 插件 ∪ 已连 MCP"，`check_tool_reference` 里"plugin-contributed tools land with T12.5"的文案届时改口。
  - **T13.2（压缩）**：子代理正文每轮付费的账落在压缩上——一个 8 KiB 的 persona × 30 轮 ≈ 240 KiB 的重复系统提示词，压缩策略要不要把子 run 的历史与父的分开算，在这里定。
  - **T13.7（安全审查）**：一个第三方插件的 `agents/<name>.md` 现在能把宿主服务拒在启动外（与技能同），且它的正文落在**指令区**（T9.3 用户选定的界线）；真要收紧，改动点是渲染层那份名单（把 `origin` 传进去），不是 `ToolSpec`，也不是快照层。
  - **文档自身的账**：`architecture.md` §6 的 AgentIndex 条写了"主 persona 约 1.1 KiB、正文界约 7×"这个比值；哪天 `DEFAULT_PERSONA` 长到接近 8 KiB，这个"7×"的理由要重算（界本身的理由是"每轮付费"，不是这个比值）。

### M10 T10.2：`task` 工具 + `spawn.py` —— 一条 run 派出另一条 run

- **任务要求**：§9 T10.2 行原文——"`task` 工具 + `spawn.py`：子 `run(parent_run_id)`、独立 context（只带 prompt）、depth/并发/wall-clock 预算护栏、`task` 默认从子工具集排除"。验收：集成「父→子→结果作为 tool_result」；depth 超限被拒。开工前四个岔路由用户选定（见下）。

- **四个决定（开工前用户选定）**：① **子 run 的 message 行留在 thread 记录里，但从"喂给下一个 run 的历史"中过滤**——行是记录、历史是 per-run 的（不变量#1 的两半）；不过滤则一次 fan-out 把子代理的内心戏永久重送进主上下文，父模型会读到它从未说过的话。② **thread 的"当前 run"恒为根 run**：`/steer` 与 `active_run` 走 `active_for(root_only=True)`，子 run 的 `LoopDeps.steers=None`——写一行没人读的引导就是 §6.4 明确要避免的"永远显示排队中"；`submit` 的并发闸仍看全部 active 行。③ **三条护栏的数字住 `app/agent/spawn.py` 的代码常量**（`MAX_SPAWN_DEPTH`=2、`MAX_CHILDREN_PER_RUN`=4、墙钟 = `min(agent timeout_s, 父剩余预算)`），先例是 `steering` 的两个数与 `DEFAULT_INTERRUPT_TIMEOUT_S`（"升格 settings 另批"）；放宽它=改代码走评审。④ **子 run 本片不接任何 HITL 通道**（approvals/questions/plans 全不接线）⇒ 子的 `ask` 走 M7 的 fail-closed 终局拒绝；"子权限请求上抛给同一用户"是 T10.3 明写的验收行，现在接等于替它做半个决定，而且会让父的 `task` 调用挂在一个 UI 看不见的等待上。

- **实现口径**：
  - **位置与守卫的分工重画**：`spawn.py` 落在 `app/agent/`（与 `assembly.py`/`runner.py` 同层）而不是 `app/subagents/`，因为派生要同时用 `resolve_agent` 和 run 装配 machinery——"建 run 行 → RunSpec → start"的顺序只能有一个作者。代价是 T10.1 那条守卫按**包分工**重画：`app/api`/`app/agent` 仍禁 `app.subagents.defs`（文件与栅栏那一半，守卫的原始理由"请求路径上不打开文件"字面保留），**放开** `app.subagents.index`（`resolve_agent` 是 `(entry, snapshot)` 的纯函数，T10.1 写它就是为了"派生路径与 dump 不能各说一套"——若继续禁 import，唯一合规写法是在 spawn 里重写一遍继承规则，那正是守卫家族存在的理由）。新增一条用例从另一侧钉住：spawn 必须 import `index`、不得 import `defs`、且必须真的调 `resolve_agent`/`snapshot.agents.get`。
  - **工具层只声明接缝**：`TaskChannel` 协议 + `TaskReport` 六态值对象 + `task_channel(ctx)` 形状检查住在 `app/tools/builtin/task.py`，实现住在 `app/agent/spawn.py`，靠 `ToolContext.subagents`（`object | None`，同 `sandbox`/`questions`/`plans` 姿态）相连——`app.tools` 不得 import 装配层，这条边保持结构化。`None` = 部署事实（可读拒绝），半接线 = 我们的 bug（抛）。
  - **子面 ⊆ 父面是结构事实**：子的 registry 由**父 registry 的 `bindings`** 过滤后重新 `ToolRegistry.build`（限额/门控/预算 finding 仍只有一个作者），不是从 `BUILTIN_TOOL_SPECS` 全表出发 ⇒ 一个声明无论怎么写都拿不到父被拒的东西。三种声明：`tools` 省略 = 继承**减去 `task`**、`tools: []` = 一个都不要、显式列表 = 申请自己的面（写了 `task` 才留，于是"再派生一层"是一行评审过的文件）；`exclude_tools` 最后减（护栏压白名单）。
  - **三个预算的读法各不相同**：depth 沿 `run.parent_run_id` **链走行**得出（不信自己写过的 params——那列会被子 loop 的终态审计覆写；走读有界，环路读作"太深"）；并发是 per-run 对象上的一个整数（对象随 run 死 ⇒ 无 keyed 表、无 retention），且**check 与占位必须在同一个 await-free 段**——写成"检查 → await → 占位"时，一轮并发 `task` 能让四个座位进五个子（这条是被测试逼出来的，不是想出来的）；墙钟取 `min(agent timeout_s, 父剩余)`，父剩余从行的 `started_at` 与 `clock.now()` 算，偏差方向刻意保守（早停是拒绝一次委托，晚停是花掉本不剩下的钱）。
  - **`self_bounded` 的第三个持有者**：`task` 的截止是"子自己的 budget"，任何 config 文件都表达不出那个数，故不再套 `tools.yaml` 的每次调用超时；`ToolSpec.self_bounded` 的字段文档、registry 那条 warning 的措辞、以及 `test_tools_exec.py` 按名字钉住的名单同时改口。同时把它在**续跑**侧的后果写明：running 的 self_bounded 行在 resume 时会被重派——对 HITL 是认领人已给的答案，对 `task` 是起一条**新的**子 run（原先那条已被开机回收证明死了），这是有意的取舍而非漏洞，因为一个永不返回结果的调用会毒掉该 thread 之后的每个请求。
  - **子的 HITL 通道用 `run_tools(..., subagent=True)` 摘掉**：一个 flag 而不是第二份配方——gate/workspace/`tool_call` 行/registry 策略必须完全同源，两份配方漂移的地方正是"某个调用有没有被记账"这种字段。测试侧把假的 approvals/questions/plans 通道装进 harness（三个方法一被调用就抛），于是这条断言不是"没接线所以没等"的空转。
  - **子只回答不对话**：历史只有那段 brief；**不给子写 `role='user'` 行**（prompt 是模型写的，§3"user 行属于用户的动作"，它的持久位置是父的 `tool_call.args_json`）；`RunRepo.create` 带 `parent_run_id` 时不再挪 `thread.last_run_id`（只 bump `updated_at`），否则一次委托会把"这个对话的这一轮"的指针拐进子代理。
  - **system prompt 多一段 agents 索引（六段→七段）**，判据与 skills 段同构：本次请求 catalog 里真有 `task` 才渲染，否则丢弃并留 note（`agents_index_dropped:task_disabled` / `…_not_in_catalog`）；`AgentBrief{name, description}` 走 `_data_line`（插件贡献的定义是别人的文本）；正文/工具表/预算一律不进 prompt（"声明不授权"反过来读也成立：告诉模型一个委托被授予了什么，就是邀请它去采购权限）。`child_context` 也带同一份索引——真申请了 `task` 的子需要名字可读，没申请的靠判据自动消失。
  - **回灌与码表**：子的 final_text 进父的一条 tool 结果，且**照常进 `<untrusted>`**（不是装配期评审过的指令，而是一个读过不可信输入的模型的散文；豁免名单要求成员是只读 builtin，`task` 结构上进不去）。`ToolFailure` 只新增 `subagent_budget` 一个码（"被限制拦下"≠"工具坏了"，T13.7 要求不解析文本就能区分），其余按既有先例复用：未知名字 = `args_invalid`（`_exec` 的"只有解析后才发现"先例）、超时 = `timeout`（`plan.py` 先例）、其余 = 默认 `handler_error`。TS 侧只多一个 union 成员，reducer 早已把 code 读成 `string | null` ⇒ 无前端改动。
  - **超时/取消都会带走子**：`_stop()` 先 `runner.cancel(child)`（先落耐久位再等），再尽力读回子已写下的最后一段文本。取消到达时把子一起带走是 handler 的自洁，不是 T10.3 的转发工作——一个没人读答案的子 run 是纯粹的浪费。
  - **六处 enabled 联动**按 T9.3 立的规矩同批改完：`schema.ToolCatalog.task` 默认翻开、`tools.yaml` 的 `task: {enabled: true}` 并写明**不要**在这里写 `timeout_s`、两处守卫名单（`test_config_schema` 的 default-disabled 集、`test_shipped_config` 的 `EXPECTED_*`）、`test_config_exits._NOT_YET_IMPLEMENTED`、`test_config_check._UNIMPLEMENTED_NAMES`、以及 e2e 的鉴别样本从 `task` 换成 `todo_write`。另补 `test_permissions_modes` 的 `SHAPES`/`_EXPECTED`（四种 mode × `task`，其中 plan 是 `attribute-default` 层 deny 而非 `plan-floor`——floor 只覆盖 write/exec/network，`agent` 是第四种东西）、`test_tools_exec` 的 roster 计数与 self_bounded 名单、`test_config_snapshot`/`test_tools_exec` 里拿 `task` 当"未实现样本"的两处 fixture 换成 `todo_write`。

- **验证**：全仓 hermetic `make test` **3014 passed**（基线 2940；live/docker 56 例仍 deselect），退出码 0。新增两个测试文件：`tests/unit/test_tools_task.py` **30 例**（spec 形状与预算、参数模型、`TaskReport` 的降级而非抛、六态渲染 × 失败码映射的逐格断言、无通道 = 部署事实 / 半接线 = bug 的两副面孔）与 `tests/unit/test_agent_spawn.py` **37 例**（真库 + 真 supervisor + 真 hub + 真 registry + 真 loop，只 fake provider）。`app/agent/spawn.py` 与 `app/tools/builtin/task.py` 均 **100% 语句覆盖**（202 / 105 语句，0 miss）。两条验收各有直接用例：`test_a_delegation_runs_the_child_and_returns_its_answer`（父→子→结果作为 tool_result，含子的行、子的事件流、`<untrusted source="task">` 的包法、子的 `run` 行三列身份）与 `test_a_run_at_the_depth_limit_is_refused`（超限被拒 + 同一 spawner 在上一层仍放行，拒的不是空话）。另有三条是被 bug 逼出来的用例，值得点名：`test_children_are_capped_per_run`（并发派生时"检查"与"占位"必须同段，写成分离的两步会四个座位进五个子）、`test_a_childs_ask_is_refused_even_though_the_deployment_can_ask`（harness 装了"一被调用就抛"的假 approvals/questions/plans，于是这条断言不是"没接线所以没等"的空转）、`test_a_later_run_is_not_handed_the_subagents_dialogue`（历史过滤的正面版：markers 只出现在子的行里）。端到端再加一条走真 HTTP 与**出厂配置**的 `test_api_hitl_e2e.py::test_a_delegation_asks_once_and_the_child_answers_the_parent`：出厂 `reader` 定义 + 出厂权限规则，派生先吃一张审批卡（`task(reader)` 作 target），批后子 run 用**定义的中文正文**作 system prompt、拿父面之内的工具表（`bash`/`write_file` 被出厂 exclude 掉、`task` 默认不在），答案回灌进父的第二轮请求。`make lint` 全绿（ruff check/format、pyright **0 error**）；`make config-check` 出厂树 **0 error** + 既有 2 warning，摘要仍报 `3 skill(s), 1 agent(s)`；`make gen-ts-check` **无漂移，519 行**（+1 行 = `ToolCallOutcomePayload.code` 的 union 多一个 `subagent_budget`），无 EventType 值改动、无前端 reducer 改动（那边早把 code 读成 `string | null`）。既有面同步改口的地方：`test_shipped_config.EXPECTED_*`、`test_config_schema` 的 default-disabled 集、`test_config_exits._NOT_YET_IMPLEMENTED`、`test_config_check._UNIMPLEMENTED_NAMES`、`test_tools_exec` 的 roster 计数与 self_bounded 名单、`test_permissions_modes` 的 `SHAPES`/`_EXPECTED`（四档 × `task`）、`test_api_tools_e2e` 的鉴别样本（`task` → `todo_write`）、`test_config_snapshot` 两处拿 `task` 当"被关掉的工具"样本的 fixture → `todo_write`、`test_subagents_index` 的守卫重画 + 一条新用例、`test_tools_base.CODE_PRODUCERS` +1、`test_agent_assembly` 的 `RunRepo` 双件补 `root_only` 形参。

- **交下去的账**：
  - **T10.3（`forward.py`）**：① 子事件汇入父流——本片子的帧已进 `event_log`（子自己的 `run_id`），`?run_id=` 绑定的 SSE 流因而看不到它，`subagent.started/finished` 两帧与 `source_run_id` 落位归 T10.3，且**发帧就会触发线改动同步清单**（前端 reducer 用例 + architecture §6.2 的表 + `events.py` 清单）；② 子的权限请求上抛给同一用户——本片把通道摘掉（`run_tools(subagent=True)`），要接回来是改这一处，同时必须一并回答"子的等待驻留期间父的 `task` 调用是什么形状"（父行 `running`、子行 `awaiting_input`，崩重启后是 T8.2 续跑规则没覆盖过的组合）；③ **子与会话 mode 的关系只落地了一半**：子的 gate 与 prompt 读同一张 `ThreadModeStore`（key=(user,thread,代次) ⇒ 子永不宽于父），但"子的出生 mode 该不该被父的生效档覆盖 `resolve_agent` 的声明值"这一半仍在 `resolve_agent` 的注释里等 T10.3 定；`modes.py` 的 `_PLAN_OK_KINDS` 注释同步改口到实际行为。
  - **T13.4（配额）**：`RunManager.live_count(user_id)` 今天把子 run 也算进去，而 `users.max_concurrent_runs` 缺省是 1 —— 那道闸落地时必须决定"子算不算父这个用户的一条并发 run"，否则第一次委托就会被自己的配额拒掉。本片刻意不设进程级子 run 总数，正是为了不把这个问题回答第二遍。
  - **T10.4（TracePanel）**：父子 run 树的数据已经在行里（`run.parent_run_id`/`agent_name`、子自己的 `event_log`），但 `GET /threads/{id}/messages` 现在混着两个 run 的行（刻意如此：行是记录），前端要么按 `run_id` 分组、要么接一个把子行折进父卡片的新读面。（**T10.4a 已兑现**：两个都不选新端点——子行按记录面原样返回，折进父卡是纯前端读法，lineage 从 task 行的 `_facts` 抬头推导。）
  - **T13.2（压缩）**：子代理正文每轮付费的账 + "子 run 的历史是否与父分开算"仍在这里定。
  - **文档自身的账**：`thread.last_run_id` 现在只由**根** run 移动——哪天要做"子 run 也算 thread 活动"的读面，别拿它当查询键。
  - **T13.x（行治理）**：`run.parent_run_id` 是 `ON DELETE SET NULL` —— 今天没有任何删除 run 的代码路径，但真要删（retention、删用户），删父行会把子的 `parent_run_id` 清成 NULL，于是那些子 run 在 `root_runs_only` 的读法里**变成根**，子代理的内心戏就此进入后续 run 的历史。删除策略落地时必须按父子级联处理，别把"NULL = 用户自己开的 run"这个二值假设留给删除去打破。


### M10 T10.3：`forward.py` —— 一条委托在外面长什么样

- **任务要求**：§9 T10.3 行原文——"`forward.py`：子事件带 `source_run_id` 汇入父流；子权限请求上抛给同一用户；父取消传播到子；**并定死子 run 与 T8.4 会话 mode 的关系**"。验收：e2e「同一 SSE 里看到子流并在父级弹窗审批」；「取消父即停子」。开工前四个岔路由用户选定（见下）。

- **四个决定（开工前用户选定）**：① **汇入 = 读侧加宽，不复制行**，且 `source_run_id` 的语义定为「指向**派生它的那个 run**（＝它汇入哪条流）」而非 §4 草图那句"指向子 run"——`run_id` 已经是子，再指一次就是一个事实两个作者；而不变量#1 的原话"子事件带 `source_run_id` 汇入父流"自此字面成立。被否掉的两个形状：把子的行复制进父的 seq 序列（一条 run 出现两个 writer，且行翻倍、子的每个 delta 付两次），以及维持"指向子"却让读侧去求子树（要额外 run 查询，而 `run.parent_run_id` 今天无索引）。② **子的审批卡只 offered `once`**：session grant 的 key 含 thread，为一次委托点的"记住"会放宽父与该会话之后每个 run。③ **人的注意力不计入预算 + 子树随根回收**（而非给子的 parked 等待做跨重启续跑）。④ **会话 mode 选"继承"**：线程 live override 覆盖定义声明值，定义是**起始姿态不是地板**（否决"取更严者"：它要给 `PermissionMode` 造一个严宽序＝新作者，且会让"批准后解禁"这个产品语义对子代理失效）。

- **实现口径**：
  - **模块分工**：`app/agent/forward.py` 住三条规则，且只有三条——`joins_stream`/`owns_stream`（给 `sse._items`）、`emit_subagent_started/finished`（给父的 recorder）、`human_wait_bound`（给 spawn 的等待环）。spawn 仍是"子怎么诞生"，`_cancel_chain`（沿链读位）留在 spawn，因为它是子 `LoopDeps` 的一部分；`app/subagents/__init__.py` 那句"forward.py 落在这个包"随之改口（它需要 hub 与 run，而该包只认定义）。
  - **两个谓词而不是一个**：`run_id==bound` 决定生命周期，`run_id==bound or source_run_id==bound` 决定可见性。合成一个的后果是具体的——子在 `task` 调用内部 `run.finished`，父的流会关掉，父读完子的报告之后写的那句话就从线上被切掉。空串两侧都读作"无"（否则一条忘填字段的行汇入所有流），前端 `asSourceRun` 同一口径。
  - **父写边界帧**：不变量#1 说只有一行的 run 的 task 能往它的 seq 上追加，而 `task` 调用正跑在父的 task 里 ⇒ `subagent.started/finished` 天然是父的行（`source_run_id=null`，子的 id 在 payload）。发帧时机两处刻意：`started` 在 `runner.start` 成功之后（被拒的委托没有要闭合的边界，它的故事已经在 `tool_call` 行上），`finished` 在**每一条**退出路径上（completed/failed/cancelled/timeout），包括父已不听的时候——started 已在册，不闭合就是 trace 停止相信某件事。写帧 best-effort：帧写不进去是少一条边界，不是"一次失败的工具调用"。
  - **子的通道边界重划**：`run_tools(subagent=True)` 自此**接** approvals、仍不接 questions/plans。后两者的理由不同且都要留：`ask_user` 上抛等于给同一个人开第二段对话（"子只回答不对话"就是为它写的），plans 是 `ThreadModeStore.set_mode` 的唯一授权写者——不接它才让"子不能改这条会话的审批姿态"成为结构事实。`remember=False` 沿 `ApprovalChannel.await_approval(..., remember=)` 传下去，落点是 `permission_prompt(ask, remember=False)`：**行上**没有 `grant_pattern`、`scopes=["once"]`，于是 `answer()` 那条既有拒绝（"no expressible session scope"）是兜底而非唯一防线——藏起按钮 vs 不可表示，选后者，同 §8.5/§13-D6 的一贯口径。它是通道的一个关键字而不是第二个 channel 实现，因为"先行后效果再上报"的顺序只能有一个作者。
  - **等待环**：非 parked 腿推进 `spent`，parked 腿不推进 ⇒ 子的**工作**时间仍 ≤ `min(timeout_s, 父剩余)`；parked 腿按整段记（不拆分），宁可少算一次子的工作，也不要"因为人读得慢就杀掉它"。腿的时长用 `event_loop.time()` 量而不用注入时钟——这一段是 asyncio 计时器，FakeClock 不会因为它前进（这条判断是被测试逼出来的：读 `self._clock` 时那个环在 FakeClock 下永不退出）。bound 取自行而非常量：`interrupt.timeout_at` 不随 reload 变，且 `expire_overdue` 保证过期的 pending 一定消失 ⇒ 算出的延长永不会长过它数的那个问题；`interrupts=None` 一律回答"不给延长"。
  - **退款走既有那条通道**：`TaskReport.waited_ms` → `run_task` 的 `metadata["waited_ms"]` → `_settle` 的 `human_ms` → `ToolOutcome.waited_ms` → loop 的 `waited_s` 从墙钟里减掉。T8.3 给 `ask_user` 建它时写下的理由，一字不差地在下一层成立；同时把 `run_task` 那句"子的等待不是 human time"改口成"子的**思考**不是、**人答题**那段是"——§8.10 的每-run 预算仍是一个账户，不是两个。
  - **取消的另外两张脸**：在飞（T10.2 已做，`_stop`）之外，子的 `CancelCheck` 沿 `run.parent_run_id` 链读位（≤ `MAX_SPAWN_DEPTH`+seen set，读不到即答"未取消"），于是"另一条连接取消了父"与"父的 task 已不在"两种情形都会在子自己的下一个边界生效。诚实的边界：provider 流是**一个 await**，不返回边界就轮询不到位——那条路的解法仍是 supervisor 的 `task.cancel()`，本谓词只保证不继续花第二次的钱。
  - **重启侧两道锁（本次真正的正确性修复）**：T10.2 交下来的"子 park 的跨重启组合"若不加处理是一个静默的错——`resume()` 重建的是**用户的** run（thread 行的 model/mode、整代际 registry、代码 persona、`root_runs_only` 过滤后的历史），拿它跑子会花掉一次真请求而在错误的授权下，且每一列看起来都正常。定死为**子树随根回收**：`reclaim_active` 的 keep 谓词加 `parent_run_id IS NULL`（子的 park 不是不变量#4 承诺的那种等待），`reclaim_dangling` 随之 `InterruptRepo.cancel_pending_for_runs` 落 `cancelled`（新 `ReclaimReport.cancelled_interrupts` + 一条 WARNING：这是全仓唯一一处"审批没等人答就消失了"），`resume` 对非根行回 `reason="subagent"`。恢复面因此仍只有一个作者，父按 T8.2 的 self_bounded 规则重派一条**新**子。
  - **守卫跟着改口径而不是加一条**：`test_reclaim_is_unreachable_from_the_http_surface` 原本按裸标识符文本扫描，于是"解释子树为何随根回收"的三处 docstring 把它点炸——改成匹配**调用形**（`reclaim_active(` 等）并把新方法 `cancel_pending_for_runs(` 纳入名单。这不是放宽：会要人命的动作是调用，文档提到它是本仓库用文档解释不变量的代价，而"新 route 文件顺手调了一个 sweep"照样红。
  - **线改动（三件套）**：EventType **无新值**（两个 subagent 值自 M5 就在册），新增的是两个 payload model 进 `gen_typescript.WIRE`（api.ts 519 → 538 行）；`web/src/lib/reduce.ts` 学 `source_run_id`——子 run 进 fold（`RunUi.parentRunId` + `delegations`）**而不进 `order`**（转录是会话，fold 是记录，正是后端 `root_runs_only` 那条分工的镜像），新 `foldedRuns(state)` 只给 `knownRunIds`/`endedRuns` 用（子的审批卡因此算这条 thread 的），`liveRuns` 保持不变以免把子的内心戏接进 transcript；§6.2 表与本清单两处同步改口。顺手把该文件里三处重复的 `ignored` 计数抽成 `counted()`。
  - **e2e 的形状**：出厂 `reader` 是只读且声明 `plan`，永远不会需要自己的审批——那是示例文件的性质，不是机器的性质，故这条 e2e 自带一份 config 树（copy 出厂 + 加一个 `fixer`），与 T9.3 的 skill e2e 同一姿态。断言里最有分量的三条：`interrupt.raised` 以**子的 run_id**出现在父绑定的连接上（这就是"父级弹窗审批"在客户端看到的东西）、对该卡 `scope=session` 得到 400 而等待仍 pending、`once` 答完父的流以父自己的 `run.finished` 收尾。

- **验证**：全仓 hermetic `make test` **3060 passed**（基线 3014，**+46 例**；live/docker 56 例仍 deselect），退出码 0。新文件 `tests/unit/test_agent_forward.py` **17 例**（谓词矩阵含"空串读作无"与 depth-2 只入子流、两帧的 payload 形状与 best-effort、`human_wait_bound` 的四种"不给延长"）。既有面：`test_agent_spawn.py` **+7**（子的审批 park 住、`scopes=["once"]`/`grant_pattern=None` 落在行上、session 答被拒且行仍 pending、parked 不耗尽父的 bound、子的 questions 仍不上抛、无父 task 时靠位停子、两帧与 source_run_id；并删掉两条 T10.2 的负面断言——它们的反面现在是功能）、`test_agent_sse.py` **+6**（子帧入父流、子的终态不关父的流、父的 `run.finished` 仍是末帧、绑到子时只看到自己子树、兄弟 run 不漏、thread 级流不变）、`test_db_interrupts.py` **+4**（子 park 不被 keep、`cancel_pending_for_runs` 只动命名 run/不覆盖已答/幂等、`oldest_pending_for_run` 取最早且守 §8.2）、`test_agent_runner.py` **+1**（回收子树并取消其对等待）、`test_agent_assembly.py` **+1**（`resume` 拒非根行且不 acquire client）、`test_tools_task.py` **+2**、`test_agent_events.py` **+5**、`test_hitl_permission.py` **+2**、`test_api_hitl_e2e.py` **+1**（验收那条）。覆盖：`app/agent/forward.py` **49 语句 0 miss**、`app/agent/spawn.py` **256/0**、`app/tools/builtin/task.py` **110/0**（均 100%）。`make lint` 全绿（ruff check/format、pyright **0 error**）；`make config-check` 出厂树 **0 error** + 既有 2 warning，摘要仍报 `3 skill(s), 1 agent(s)`；`make gen-ts-check` **无漂移，538 行**（+19 = 两个 payload interface）；`make web-check` 全绿（eslint/tsc/prettier/**build**），`web` 测试 **286 passed**（基线 281，+5 条 reduce 用例）。

- **交下去的账**：
  - **T10.4（TracePanel）**：树的数据现在三处都有——`run.parent_run_id`/`agent_name`（行）、`subagent.*` 两帧（父的序列）、`source_run_id`（子每一帧）。前端 `RunUi.delegations` 已把两帧折成 `{runId, agent, callId, depth, status}`，但**尚未渲染**：本片只保证子 run 不进转录、子的审批卡进托盘。要做的是把 `delegations` 挂到那条 `task` 卡片下（join 键是 `call_id`，`ToolCallStartedPayload` 早有），并决定子的 bubble 是否可展开。（**T10.4a 已兑现**：join 双源=持久行的 `run=` 抬头 ∪ live `delegations`，bubble 可展开且默认策略与主 process 区同规则。）
  - **子的思考仍无上限可言**：`subagent.finished` 带 `turns`/`total_tokens`，但 token 的账落在 `usage` 行与 `run` 行上，面板要"这条委托花了多少"得读 `GET /runs/{child}`——本片刻意不在帧里第三份抄录。
  - **T13.4（配额）**：`live_count` 仍把子算进去，问题原样交下去；新增一条相关事实：parked 的子也是 live 的。
  - **取消的流内缺口**：位链只在边界生效。若部署真需要"父一取消，子在毫秒内停"，需要的是把 supervisor 的 token 组合进子（`RunManager` 得知道父子关系），那是 T13.5 稳定性那一批的候选，本片刻意没给 runner 加子代理知识。
  - **一个已知不完美（写成文字而不是修）**：一次 bound 到期时若人恰好在最后一刻答题，那一整段会被记成 parked（父的墙钟因此多退几秒）。方向选得刻意：宁可少扣子的预算，不要因"人读得慢"杀 run。
  - **示例的局限**：出厂 `reader` 只读 ⇒ 子的审批卡只在自定义 agents 树上出得来（e2e 自带一份 config 拷贝）。若要"开箱即见"，得往 `config/agents/` 加一个会写文件的示例——那是产品文案的决定，不是测试的决定。（**r3.78 兑现**：`config/agents/worker.md`，默认 mode + 写文件；e2e 的自建 config 树仍保留，它测的是通道机制不是示例文案。）

### M10 T10.4a：消息流内折叠子代理 —— 子的账记在父的 task 卡里

- **任务要求**：原 §9 T10.4 的"前端 TracePanel"半句，经用户改口（实测 `worker` 委派后）："todo_write 暂时不做了，TracePanel 不做侧边栏那种的，直接在消息框里进行折叠——当前主要的保持不变，当遇到子代理（task）时与主的类似再折叠一层。" 验收口径 = 修掉两个实测症状：流式/刷新后 task 卡的"永不完成"观感、转录从 task 处断成 3 块；折叠块头部按用户选定为 `subagent · <agent> · <状态> · N turns · M tool calls`，展开策略与主 process 区同规则。

- **诊断**（先证后修）：`buildTranscript` 的分组器按 `run:<id>` 断组，而记录面（`GET /threads/{id}/messages`）混装父子行且子行 seq 恰好插在父的 task-call 行与其 tool 结果行之间 ⇒ 父劈成 `run:P`/`run:P#2`、task 调用与结果**分属两组**配不上对。live fold 用真帧序复现是**好的**（`tool_call.completed` 正常收卡），即症状全在渲染归属，不在事件面——正是 T10.3"交下去的账"点名未做的部分。

- **实现口径**：
  - **lineage 的数据源是行不是帧（用户的长期保存原则）**：`event_log` 会被 T13.5 retention 裁剪，`subagent.*` 帧因此只作 live 新鲜度。冷加载的父子归属读父 task 的 tool 行首行——`app/tools/builtin/task.py::_facts` 写下的 `# subagent <agent> (turns=N, tokens=M, run=<child_id>) — <句子>`，四条带子 run 的终态（completed/timeout/cancelled/failed）必含抬头与 `run=`、两条无子路径（refused/unavailable）必不含——**生产者侧契约用例** `test_the_first_line_is_the_frontend_nesting_contract` 钉死，改格式必然红。持久内容不含 `<untrusted>` 包装（`wrap_untrusted` 在 render 侧，context.py），解析器仍容忍该前缀；**只读首行**，子的正文是不可信模型散文，永不进解析范围。
  - **名字闸先于内容**：part 自带 `name=="task"`，或其 call_id 配到某 assistant 行的 `tool_call` part 且其 `name=="task"`；两处都拿不到 ⇒ 不认领（别的工具返回同款抬头不误判，有负例钉住）。绝不 parse `arguments`——transcript.ts 既有纪律（"args 是文本不是值"）。
  - **摘除先于分组**：子行（含 `results` 类条目——只滤 turn 会让子的 `role='tool'` 行开伪卡）在 entry 循环**之前**整体跳过；`persisted` 去重集仍用未过滤列表建（`message.steered` 触发的中途 refetch 会让子行先入库，bubble/行双份要合得掉）。
  - **折叠内容走同一条管道**：每个子 run 的（行 ∪ 无行时 fold 气泡）喂给同一个 `layoutEntries`→`finishGroup`，所以 rule 1/2/3 在卡内一层全部成立、孙层自然递归；visited 集防畸形 lineage 环。挂点 `RenderedTool.sub?`；call 不在卡上时落 `TurnItem.subs?`（卡尾，宁难看不错挂）。
  - **新鲜度合并方向**：行 vs 帧——行的终态胜陈旧 `running` 帧（父的 tool 行都落了，委托必然结束了）；帧的终态（含 `timeout` 这种父视角收口）胜行未落时的空缺；子/父 RunUi 任一已终则块不再 running。这条规则同时堵了"T10.2 记录里 REST 快照悬挂"那类问题（本片无 REST，同一形状）。
  - **reduce 规则 2 补半**：终帧把**本 run** 仍 `streaming` 的工具卡按 `finished→completed / cancelled→cancelled / failed→failed` 收口——丢一帧 outcome 不许让卡悬挂到下次刷新；子的终帧只收自己的卡（用例钉作用域）。
  - **传输层镜像 `owns_stream`（直播症状的根）**：`sse.ts::applyMessage` 原先对**任意** run 的 `run.*` 终帧置 `terminal` ⇒ 父绑定流上**子的 `run.finished` 先到**（子在 task 调用内部结束），reader 提前收流，父的 `tool_call.completed`/最终回答/自己的 `run.finished` 全丢——「流式结束了但 stop 按钮依旧在」「task 卡永停 running」都是它。修复与 `sse.py` 逐条对偶：`event.run_id===bound` 的帧才参与生命周期；`run.finished` 即末帧，`run.failed/cancelled` 后还要等 §7 的 `error` 帧（EOF 干净关闭时兜底视为完结，防无 error 帧的死重连）。非绑定（thread 级）流行为不变。诊断手段值得记档：从 dev 库把真实 thread 的帧与行原样导出，先灌 `reduce`+`buildTranscript` 排除渲染层，再灌真 transport 复现掐断点（2746/3180 帧），修后 3180/3180 全达、父终态、子块完整——scratch 文件已删，其形状固化成 `sse.test.ts` 四例。
  - **历史默认 `completed` 的诚实性修正**：assistant 行先于 tool 结果行落库，一次委派的整个时长里 `readParts` 的默认态会让 task 卡谎报 done——有子 trace 且结果行缺席时，卡的状态以 trace 为准（running/cancelled/failed），结果行一到仍以行为准。
  - **后端与线零改动**：无新端点/字段/migration；`make gen-ts-check` **538 行无漂移**。深度限制成文：孙的帧（`source_run_id` 单跳）从不进根流 ⇒ depth-2 的 live 过程只能看到"存在"（子在根流写的 started 帧），内容在行落库后可见——写进 transcript.ts 头注释，不做喂不熟的 live 递归。
  - **`worker.md` 转正**：上一轮为实测临时加的正常档示例经用户场景验证后留作出厂（`SHIPPED_AGENTS=("reader","worker")`，`test_example_skill_and_agent_exist_and_stay_in_bounds` 改为逐个枚举），兑现 T10.3"示例的局限"账：开箱即可走出一条会弹**子审批卡**的委派。

- **验证**：`web` vitest **307 passed**（基线 286：transcript 新 describe——三分块回归 / 子 tool 行不上顶层 / 引导行不受影响 / 孙递归 / 环终止 / live 从气泡合成 / 中途刷新不谎报 done / 行帧双向新鲜度 / 卡尾兜底 / 名字闸负例 / 抬头降级 / 同 call 覆盖，`sse.test.ts` +4——子终帧不收流 / failed 后等 error 帧 / 无 error 干净 EOF 完结 / 只到子终帧的截断流重连，messagerow 3 例——嵌套标记与开合、running 展开、timeout 词表，reduce 3 例——终帧收口×3 形状）；`tsc --noEmit`/eslint/prettier/`npm run build` 全绿。真实 thread 回放（dev 库导出 → 真 transport → fold → transcript）：3180/3180 帧送达、父终态、stop 消失、task 卡 completed、子块 proc=7 完整。service：`tests/unit` **3061 passed, 1 skipped**（新增契约 1 例 + shipped-config 守卫改枚举）；`make lint` 全绿（ruff check/format、pyright **0 error**）；`make config-check` **0 error** + 既有 2 warning，摘要 `3 skill(s), 2 agent(s)`；`make gen-ts-check` **无漂移，538 行**。手动核对项（留用户复跑）：真服务 `worker` 委派 → live 中 task 卡内子块随流增长、终帧后收块、**硬刷新渲染与 live 终态一致**、reader 与 depth-2 无回归。

- **交下去的账**：
  - **T10.4b（todo_write）**：暂缓是排期不是否决；开工时沿用 T10.2 的"六处 enabled 联动"规矩（schema 默认、tools.yaml、两处守卫名单、`EXPECTED_*`、e2e 鉴别样本——那个样本今天正是 `todo_write`，届时换成谁要先定）。
  - **抬头格式=线契约**：`_facts` 首行自此是前端解析器的依赖（有钉桩用例），改它按线改动对待；流终止判据也是双端契约（`sse.py` 的 `owns_stream`/`STREAM_END_EVENTS` ↔ `sse.ts` 的 `applyMessage`），任何一端单独改都会以「卡住/提前收流」的形式回来；若未来要给折叠块加耗时/token 明细，走 `GET /runs/{child}`（usage 行的既有账），不要在帧或正文里第三份抄录。
  - **depth-2 的 live 过程**：若真需要"根面板里看孙的实况"，缺的是"对子 run 再开一条绑定流"的机制（`?run_id=` 早已支持绑任意 run），不是本片的地基；先有需求再开。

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

### 维护 · 2026-12-17（r3.95）：配置测试盯合法性不盯值 —— 值钉撤除与功能套脱钩

- **要求**：`config/` 的数值/名单是高频运维改动面，人工无法为每个值维护对应测试样例；配置面测试只盯**合法性**，功能测试需要特定值时**自带值**（定案写进 `plan.md` §10「配置值与测试」行）。89b4037 放开 `image_models` 后打红的三条钉值用例即此病的实例。

- **落点与口径**：
  - `test_shipped_config.py` 重写为合法性套：装配零 findings（schema/`${env:}` 展开/跨文件 `validate()` 全在此门后，值改错了照样红）；skill/agent 索引与磁盘目录**互为镜像**（slug 集合从树上读，不再在册）；权限规则只查 grammar、provenance 连续、无重复（条数/效果/pattern 不再在册）；明文密钥扫描、示例引用界（`allowed_tools`/`exclude_tools`/mode/预算 ∈ 装配面）、文档锚点原样保留。撤除的值钉：姿态数值（容器数/并发/附件四界/TTL/超时）、`EXPECTED_ENABLED` 全名单、env 引用集合相等、示例正文短语。唯一保留：`todo_write` 禁用位（无 handler = 代码事实）。
  - `http_app.DEFAULT_MODEL`：从 `settings.yaml`（存在 `settings.local.yaml` 则按 loader 的**整替换**语义取胜者）读回 `provider.model_name`，不再是硬编码——线程/运行断言的是"API 跟随配置的默认值"这件事。
  - `test_api_tools_e2e.py`：catalog 断言 = 「投影与快照 enabled 集逐名相等」+ `todo_write` 不在列（钉因由保留）；"shipped skill/agent 端到端可用"两例改为**从快照按形状挑示例**（read-only 工具集的 skill / 带 `exclude_tools` 的 agent），断言读快照值（版本、正文、预算、排除集），改示例文字不再要求改测试。
  - `test_api_attachments_e2e.py`：`image_models` 翻开改 YAML 级编辑（值 = 当时的 `model_name`），撤掉 assert-then-replace 文本哨兵；`test_api_attachments.py`（切片套）自带 config 树：门 held 关（降级断言是机制的，不是出厂姿态的）+ 自设 1 MiB 上限（超限流随之变小变快）。
  - `test_workspace_attachments.py`：TTL 常量注释改口（注入值，非配置读取）。
- **验证**：全仓 hermetic `make test` 全绿；漂移探针两轮——(1) 模型改名+示例正文改写+加合法规则；(2) 再叠加图片门关闭、`max_file_bytes`/容器数/并发/`max_turns`/provider 超时/`max_tokens` 改动——每轮全量复跑均绿；探针期间误写两条**非法**规则（`glob(**/*.probe)`、`grep(*)`）被启动门正确拒绝，反证合法性门仍在位。探针改动已全部还原，工作区只余测试与文档。

### M11 T11.5：status 端点与运维文档 —— roster 驱动行，manager 填活状态

- **任务要求**：§9 T11.5 行——`GET /mcp/status` 只读端点（server/状态/工具数/last_error）+ `docs/mcp.md`（加 server 的改动清单 = 改 `mcp.yaml` + reload；信任边界；排障）。验收：按文档手动接入一个真实 server；status 与 report 一致。

- **实现口径**：
  - **T1.8 当年留的占位字段原位转正**（`state: Literal["not_connected"]` + `tool_count`/`last_error` 空转了三个里程碑，等的就是这一刻）：`state` 值集扩为 `not_connected/connecting/connected/degraded`。**manager 的 `disabled` 健康态折进 `not_connected`**——行上已有 `enabled` 位，状态字段再复述一遍就是两个作者；`not_connected` 的语义因此是「roster 认识它、此刻没有活连接」（未启动/已关/被摘）。
  - **join 的方向是死的**：roster（`store.current.mcp.servers`）驱动**行**，manager 按名字填活状态。幽灵 entry（reload 摘掉后 manager 里残留的名字）造不出行；manager 缺席（没接线的 harness）时整列 `not_connected`、`tool_count=None`——`None` 与 `0` 是两件事（「不知道」不是「零个工具」）。
  - **脱敏三层，层层独立成立**：结构上模型没有 command/args/env 字段（§7 的「命令与环境变量名不外泄」是形状保证不是过滤保证）；`last_error` 在 manager 侧就已净化（异常组拆到叶、含 `://` 整段替换、300 字符封顶——T11.2 的 `_sanitize_error`，本片零新增逻辑）；e2e 对 **RAW body** 反泄漏 grep（fixture 路径、`command`、env 名、`.yaml`、`config/` 一个都不许出现）。
  - **`build_router(store, mcp=None)`**：可选协作者，主装配传 `runtime.mcp`；capabilities 路由器的「纯 `store.current` 读」性质对 `/capabilities` 原样保留，status 是显式的第二个数据源。
  - **`docs/mcp.md` 的写法**：每节回答一个运维问题而不是复述架构——五步改动清单（含 local overlay 与 config-check 自检）、status 字段表（含「不出现什么」）、权限矩阵（**annotations 是证词、`requires_approval` 是钥匙**这句是 T11.3 裁决的用户可读形）、elicitation 的**两条明码代价**（同 server 跨 run 串行；人等待计入工具 `timeout_s`，等不到就以超时收场、server 收到 cancel）与 sampling 的明确拒绝、信任边界（stdio server = service 权限运行、路径口径、外部输入四处消毒）、七行排障表（每行「症状→先看→常见原因」）。
  - **`config/README.md`** 的 MCP 行从「一行占位」改写成与技能/子代理行同级的运维口径（装配期校验、requires_approval 语义、生效方式），细节指针到 `docs/mcp.md`；文件职责表的 `mcp.yaml` 行同步去掉「连接随 T11」的将来时。
  - **线改动账**：gen-ts 再生成，`MCPServerStatus.state` union 扩宽——**M11 五个片合计唯一一次线改动**（elicitation 走 `Interrupt.prompt: dict` 的既有窄化通道、工具行走既有 `tool_call.*` 帧）。前端无组件消费此端点（`getMcpStatus` 在 api.ts 备着），CapabilitiesPanel 未动。

- **验证**：`test_config_exits.py` **+1**（`test_mcp_status_joins_live_state_onto_the_roster`：ghost entry 不成行、degraded 行带净化错误、connected 行 `tool_count=3` 来自 `tools()` 而非 status 的计数——两个读面各自对账；旧 roster-truth 用例改口为「无 manager ⇒ 占位态」）；`test_mcp_bridge_e2e.py` **+2**（真子进程：`connected` + `tool_count=6` + RAW 反泄漏五连 grep；`sleep` 假 server 拖到 `degraded`，`last_error` 含 "timed out" 且 body 不含 `time.sleep`/`args`/`command`/`.yaml`）。全仓 hermetic `make test` 除 §1 待决账三例外全绿；`make lint`（ruff、全项目 pyright **0 error**）；config-check 0 error；`make gen-ts-check` 再生成后**无漂移**；`make web-check` 全链绿（vitest **331**）。**手动验收项（按文档接真实第三方 server、status 与 report 一致）留用户**——脚本化替身（fixture stdio server 全链路）已在上列用例。

- **M11 整体交下去的账**（散在各片的汇总，避免收官即失忆）：
  - **T12.4/T12.5（插件贡献 MCP server）**：manifest 的 `mcpServers[]` 进 merge 后，路径口径要在 **manifest 校验侧**复用 `declared_path_problems`（装配期报错优于 lifespan 降级）；`build_mcp_plan` 的 `MCPPlanError` 复读兜底仍在，但它不该是插件路径的第一道门。`enabled_tool_names`（欠账③）届时扩成「内置 ∪ 插件 ∪ 已连 MCP」，registry 的 MCP 门与桥接 findings 是现成读面。
  - **T13.6（部署）**：systemd 单元无需为 MCP 特设——stdio 子进程随连接关闭被 SDK 回收（进程树 terminate），`WorkingDirectory` 与 plan 的 `cwd` 冗余但无害；`docs/mcp.md` 的排障表已按「服务日志 + status 端点」两个入口写。
  - **T13.7（安全演练）**：三个新演练候选——elicitation 表单的注入面（server 文案进审批卡，React text 语义已挡 tag，但值得一次红队过）、per-server 锁的饥饿（一个 park 住的 elicitation 卡死同 server 所有 run 直到工具超时）、`last_error` 净化规则的绕过样本（含 `://` 才替换——不带 scheme 的敏感串是已知残余）。
  - **SDK 升级时**：`mode="legacy"` + ping 探针 + 窄化的 deprecation 过滤（`clients.py` 顶部）是一组耦合决定；`elicitation` 的 slot+锁方案绑在「回调不在调用方 task」这个实测事实上，现代 era 的 server 若普及 input_required 嵌回路径，关联可以免费——届时连同 mode 一起重开（`elicitation.py` 模块 docstring 有全部实测依据）。

### M11 T11.4：elicitation 走前端 —— 槽与锁把收包 task 的问题交还给 run 自己问

- **任务要求**：§9 T11.4 行——`mcp/elicitation.py`：server→client elicitation 映射为 interrupt；`sampling` 明确 unsupported（返回清晰错误而非静默）。验收：elicitation 走前端审批并回填；sampling 请求返回预期错误。

- **开工前的实测定调**（写进 `elicitation.py` 模块 docstring，决定整个形态）：
  - **legacy 模式下回调不在调用方 task 里**：真 stdio 传输上，session 的收包 dispatcher task 于 connect 时创建；`call_tool` 外围 set 的 contextvar 在回调里读得 `None`（内存传输"看得见"是假象——同进程共享 task tree 的产物，教训：**关联必须在真传输上证**。
  - **切 modern 不是出路**：`mode="auto"` 下经典 server 的 `elicitation/create` back-channel 被 SDK 直拒（"no back-channel for server-initiated requests"）；T11.2 的 `mode="legacy"` 三理由原样成立。
  - 结论：run 归属必须在我们的层垫——用户圈定 **slot+锁**（代价：同一 server 的 MCP 调用跨 run 串行；elicitation 罕见且人驱动，实际几乎不可见；跨 server 与 builtin 不受影响）。
  - **invariant #1 是这次设计的裁判**：`raise_interrupt` 的 caller contract 写明"必须跑在 run 自己的 task 里"（状态翻转与事件宣告都是己方动作）——回调 task 顺手 raise 在最开始就是禁路，slot 方案不是为了优雅，是为了这条不变量。

- **实现口径**：
  - **两段式会合**：`callback_for(server)`（session task 侧）把 `(params, future)` 投进该 server 的槽并 await——槽不在（只可能是非 call_tool 触发的请求）就回 `ErrorData` 说明原委；`drive(server, run_ctx, invoke)`（**run task 侧**，bridge handler 经 `MCPClients.call_tool` 进入）持 per-server `asyncio.Lock` 装槽、起 `invoke()`、循环 `asyncio.wait(call_task, queue_get)`：调用先到就撤 getter 返回，请求先到就 `_park`（真 `raise_interrupt`，run task 里），行 settled 后把 SDK 形状的 `ElicitResult` set 回 future。
  - **收口规则**：`finally` 里未回答的 outstanding future 一律 `action:"cancel"`（回调永不胜出调用而活）；行 expired/cancelled 对 server 都译作 `cancel`——server 只需要一句"人没答"，差别住在行里给审计读；dispatcher 的 per-call `timeout_s` 天然罩住整段人等待（工具调用就是被计时的单元；刻意不开 self_bounded——T8 那条豁免属于自己握有耐久期限的等待）。
  - **拍平即消毒**：`elicit_prompt` 把远端 schema 读成 bounded 文档（message 1024、字段 16、选项 32、名字 64；**typed-array 的 options 住在 `items` 里**——spec 把它放那里，读错层就全体 opaque；非 http(s) 的 url、认不出的 mode/shape ⇒ `ErrorData`，**不出空卡**——空卡的 accept 按钮等于替用户签字）。opaque 字段保留可见但拒绝 accept（required 且 opaque ⇒ 卡片明说只能 decline）。
  - **resolve 侧与 §7 同步改口**：`ElicitationAnswer{action, content?}` 先过形状再过**行上存的 prompt**（required/未知键/类型/枚举/数值边界；`isinstance(True, int)` 老坑按 bool-first 挡；URL 带 content 400）；带 `scope` 一律 400（与 question 同判）。`answers.py` 的第四类接上，`_UNIMPLEMENTED` 清空但机制留着（下一类仍会被点名）；旧的两处"elicitation＝未接门"钉桩按新契约重钉——questions 套件改为"harness 没接该缆线 ⇒ 具名拒绝 reason"、真 app hitl e2e 改为"已路由：坏 body 与不可读 prompt 各 400、好 accept 200 recorded"（存量 prompt 不可读的行以 400 收口，不让 500 冒头）。
  - **capability 的两半**：注册 elicitation 回调即让 SDK 在握手里宣告该能力（不宣告则守规矩的 server 压根不问）；sampling 反向——**留 SDK 默认**：不宣告、来了就 `INVALID_REQUEST "Sampling not supported"`。fixture 的 `sample` 工具把这句 refusal 原样带进 tool 结果，e2e 断言的是"错误是一句话，不是沉默"。
  - **前端**：`interrupts.ts` 新增 `elicitation` 卡片（form/url 两态逐字段窄化，认不出 ⇒ 无按钮的 unreadable，沿用 T8.5 纪律）+ `elicitationBody`（accept 才带 content，别的动作什么都不带）；`ApprovalCard.tsx` 的 `ElicitationBody`：enum→select、typed-array→复选组、number/integer 边沿**发送前**把关（提交后吃 400 是坏产品）、URL 模式渲染带 `rel="noreferrer"` 的外链、server 消息按纯文本渲染（测试里那个 `<b>` 活着到 HTML 转义即证据）。

- **验证**：`test_mcp_elicitation.py` **13 例**（真 sqlite + 真 `InterruptService`：form 往返、decline、URL 无 content、七种坏 answer 逐条 400 且行仍 pending、跨 principal 404、replay 幂等、无槽回调 ErrorData 且零行、不可拍平请求不出卡、drive 取消收口、per-server 锁串行、拍平 bounds、sampling 默认文案在场）+ `test_mcp_elicitation_e2e.py` **4 例**（真子进程两段式：先批 network-kind 调用再答表单 → `picked:green`；visit URL 态（带 content 在 HTTP 面真 400）；sample 无 elicitation 卡且结果含 "Sampling not supported"；decline → `action:decline`）；web +8 用例（三态解析 + 四态渲染，含 unreadable 无按钮），`make web-check` 全链绿（vitest **331**）；全仓 hermetic 除 §1 记账的三例预存在失败外全绿；`make lint`（ruff check/format、全项目 pyright **0 error**）；config-check 0 error；gen-ts **无漂移 550 行**——elicitation 的 prompt/response 走 `Interrupt.prompt: dict` 的既有窄化通道，本片**没有**新增 WIRE 模型（"新 kind 不必新线型"是 §6/§7 当年留 dict 的兑现）。

- **交下去的账**：
  - **T11.5**：status 面把 parked elicitation 数并进去（"连接活着但慢着"的信号）；`docs/mcp.md` 必须写两条代价——**同一 server 的调用串行** 与 **elicitation 的人等待计入工具调用超时**——外加 sampling 是既定不做；§7 行的 elicitation 语义已改口，端点文档与之对齐。
  - **并发升级路径**（若将来嫌 per-server 锁太粗）：现代 era 把输入请求嵌在 `call_tool` 返回值里（调用方 task 驱动，关联免费）——但那是 server 侧的选择；等生态迁移再连同 mode 决定一起重开。
  - **重启语义**（写明而非暗示）：回调 future 是进程记忆；进程死回调随会话一同死，boot sweep 把行过期；resume 重派调用、server 重新问——与权限等待的重启姿态一致。

### M11 T11.3：MCP 工具桥接 —— 名字是权限语法，注解是证词不是钥匙

- **任务要求**：§9 T11.3 行——`mcp/bridge.py`：`mcp__<server>__<tool>` 注册、schema 透传、结果（text/image/resource）归一化 + 截断/spill、错误→`TOOL_CALL_FAILED`、annotations(`readOnlyHint`/`destructiveHint`)→默认权限（不自动放行）。验收：模型调用 MCP 工具拿到结果；destructive 默认询问。

- **实现口径**：
  - **注册面**：`build_mcp_specs(manager, snapshot)` 对**该代际 enabled × 当下 connected** 的交集逐个建 `ToolSpec.external`（schema 经 `check_external_schema` 原样透传，`ToolSpec.__post_init__` 就是它的门）。名字是产品面：sanitize（`[^A-Za-z0-9_-]`→`_`）、>64 或消毒后碰撞**drop + warning finding 点名 raw 名**——静默改名会把歧义焊进权限语法（规则匹配的就是这个名字），静默丢能力更是红线。handler 闭包按**原始** tool 名发起调用：注册身份消毒、寻址地址不消毒，一个事实一个方向。
  - **权限矩阵（本片真正的裁决）**：server 的注解是它对自己的证词（§8.5：输入不是承诺），`requires_approval` 才是运维批过的位。destructiveHint⇒`kind=write, destructive=True`（default/acceptEdits 处处 ask，plan 走 floor deny）；readOnlyHint⇒`kind=read` 但 `read_only=True` **仅当** `requires_approval:false`——豁免 server 的干净读才吃 attribute-default 的自动 allow，未豁免 server 的读照样 ask（"不自动放行"）；无 hint/自相矛盾⇒`kind=network`（destructive 读优先，矛盾留 finding）。注解从不压过显式规则（rules 层在上），`permission_target=None` ⇒ `mcp__srv__tool`/`mcp__srv__*` 规则原样可用（M7 语法早已备好）。
  - **结果归一化住桥接层**：dispatcher 只对**摊平文本**做 truncate/spill（`as_text()` 会把 parts 打回 `[type]` 占位），所以 text/image/audio/resource/structured 的语义归一在桥接做一次：文本拼接；image/audio 变具名定量占位（base64 永不进 context——像素进模型是 ADR-016 的用户上传通道，MCP 结果刻意不进）；文本资源内联、blob 定量省略；`structuredContent` 只在没有 text 块时 JSON 序列化（两个读者一份事实，不做双份报告）；空结果明说"没有内容"。`isError` ⇒ `ToolResult(ok=False)` + `mcp_is_error` 元数据，dispatcher 记 `failed/handler_error`——**没有发明新失败码**（CODE_PRODUCERS 表因此一字未动）。
  - **接入面**：`ToolRegistries` 的缓存键从 `version` 改为 `(version, mcp.epoch)`——epoch 是 `MCPClients` 的目录变更计数（connect/degrade/spawn/stop 各自 bump，T11.2 片就留了注释位）；目录变了 **未来** run 得到新 registry，在世 run 继续持有出生的那本（invariant #6 的 registry 半边）。`app.agent` 经结构协议 `McpSpecSource` 认识桥、不 import `app.mcp`（sandbox/questions 同族的"seam 声明在消费者侧"纪律）；`MCPToolBridge` 把 epoch 与 specs 捆成一个对象，防"键与目录不同源"。`main.py` 把 manager 接进 registries 构造，reconcile 换 plan ⇒ epoch 变 ⇒ 自动换代。
  - **SDK 2.x 的两个坑，各自钉死**：① `Tool`/`CallToolResult`/`ToolAnnotations` 的 **Python 属性是 snake_case**（`input_schema`/`is_error`/`read_only_hint`），用 alias 去 getattr 会静默落回默认值——注解全盲、schema 全空还不报错；测试与实现同用 snake 读法，注释写明来历。② server 侧崩溃（裸异常）被 SDK 包成协议错误、**文本留服务器侧**，只有 `ToolError` 走 isError 通道把话带到客户端——fixture 的 `fail` 工具因此显式 raise `ToolError`，e2e 断言"服务器的话到了模型眼前"。
  - **§8.5 包裹白送**：MCP 工具不在 `INSTRUCTION_RESULT_TOOLS` 名单里，结果进历史自动被 `<untrusted source="mcp__demo__echo">` 包裹——e2e 逐字节钉住（start/end/attrs 与 read_file 同一形状），桥接层零额外代码。

- **验证**：`test_mcp_bridge.py` **14 例**（名字边界/碰撞 keep-first/矩阵两态/坏 schema 只丢单工具/归一化五块/structured 仅在无 text 时/断连与异常文本长度有界/`(version, epoch)` 缓存键的三态：同键复用、bump 重建、在世对象不变）+ `test_mcp_bridge_e2e.py` **4 例**（真 config 树 + 真 stdio 子进程 + 真审批回路：豁免 server 的干净读直接 completed 且行 `namespace=mcp, kind=read, permission_effect=allow`、catalog 含三把工具、第二轮请求里结果被 §8.5 包裹逐字节；destructive 在未豁免调用下 park→resolve once→`wiped:inbox.csv` 落帧、行 `permission_effect=ask, grant_scope=once`；`requires_approval:true` 的 server 连干净读也 park（卡片 `prompt.tool` 点名 namespaced 名）再放行；`fail` 工具 `isError`→`tool_call.failed code=handler_error preview 含服务器原话`、run 继续 completed）。全仓 hermetic `make test` 除三例预存在失败（§1 待决账）外全绿；`make lint` 全绿（ruff check/format、全项目 pyright **0 error**）；config-check 0 error；gen-ts **无漂移 550 行**（本片零线改动——工具行走既有 `tool_call.*` 帧与卡片，MCP 不新增事件词汇）。

- **交下去的账**：
  - **T11.4**：elicitation 通道从 `_sdk_client` 的 Client 构造点注入 callback（现在 server 侧 elicitation 会以错误收场——对模型是 `handler_error` 文本，诚实但粗糙）；sampling 同理，且要在桥接文案里指名"unsupported by design"。
  - **T11.5**：`/mcp/status` 并 `manager.findings()` + 桥接 findings 目前只在 registry 日志里——status 端点要能把"注册时被 drop 的工具"讲出来（能力面缩水必须可读）；`report` 审计面同场决策。
  - **并发**：`concurrency_safe=True` 只给豁免 server 的干净读；若实测 MCP 调用成为串行瓶颈，放宽的旋钮是 `mcp.yaml` 的 requires_approval 而不是桥接矩阵。

### M11 T11.2：MCP 连接生命周期 —— owner task、内存目录、协作式停机

- **任务要求**：§9 T11.2 行——`mcp/clients.py`：生命周期（连接、`initialize`、`tools/list`、结果缓存在内存、重连退避、健康状态、lifespan 优雅关闭）；失败 server 降级为 disabled 并写 `ConfigIssue`/report。验收：官方示例 stdio server 连上并列工具；kill 后重连；启动失败不阻塞服务。

- **实现口径**：
  - **SDK 2.3 的高层 `Client` 是生命周期宿主，我们只加三样**：每请求读超时（=条目的 `connect_timeout_s`）、心跳 park（legacy ping）、指数退避（`backoff_base_s` 翻倍至 `backoff_cap_s`，成功即复位）。owner task 一次 attempt = connect→`tools/list`→park→关闭；transport 死亡（ping 失败/EOF）与普通异常走同一条 except 墙，降级为 `DEGRADED` 并继续后台重试。
  - **两条从挂死测试里买来的硬规则**（都写成了代码注释，防止下一次再买一遍）：① 不能用 `asyncio.timeout` 从外面 cancel SDK 的 `__aenter__`——anyio 的清理会被半途掐断，留下孤儿 stdio 子进程；超时预算必须走 session 的 `read_timeout_seconds`，让 `initialize` 从 SDK 自己的异常路径超时（`MCPError: Request 'initialize' timed out`），退出栈完整展开、子进程被 terminate+reap。② `__aexit__` 必须与 `__aenter__` **同任务**——shield 到别的 task 会让 anyio 抛 "exit cancel scope in a different task"，所以停机是协作式：owner loop 盯 `stop` 事件自然走出 finally，`stop()` 只对超过 `close_grace_s` 的钉子户 cancel（并留日志）。
  - **`mode="legacy"` 是决定**：ADR-007/M11 的协议面就是经典生命周期（initialize/tools·list/tools·call/elicitation），`auto` 协商会在握手前插一段不吃我们超时预算的 discover 探测；经典服务器照常应答 legacy 握手。SDK 对 ping 的 deprecation 警告（2026-07-28 起移除）在模块级窄过滤，留 TODO：升级 SDK 时换活锁探针。
  - **目录只在内存**（ADR-007 删了 `mcp_server`/`mcp_tool` 表的兑现处）：`tools(name)` 给 T11.3 的注册、`client(name)` 给调用通道；重启即重连重取，无持久化。
  - **脱敏是构造保证不是过滤**：`MCPServerStatus` 只有 name/health/count/attempts/connected_at 和一段**净化过的**单行错误（`_sanitize_error`：拆 ExceptionGroup 到叶、含 `://` 的整段替换为 "endpoint details omitted"、300 字符封顶）；command/args/env/header **没有字段可放**。`findings()` 把降级与 plan 拒绝写成 warning 级 `ConfigIssue`（source 走 `snapshot.source_for("mcp.yaml")`，path 指名册行）——§12 "失败降级 + report 留痕"的运行时半边。
  - **reload 合同**：`reconcile` 是 `SighupReloader` 的 after-hook（build_runtime 里注册，先于 install，同 sandbox 线的规矩）；按 `MCPServerPlan` 值相等 diff——未变条目会话原样活着（改了 `settings.yaml` 的 SIGHUP 不该掐断所有 MCP 连接，invariant #6 在连接层的形状），变更条目**先停旧再起新**（同名 stdio 不许并跑），删除/关闸即停，被拒的 reload 与被拒的 plan 都保留现状。
  - **lifespan 接线**：`start()` 在 serve 前（每条目首试有界 settle，预算 = connect_timeout + 拆伙余量，坏 roster 最坏拖慢启动一个超时，绝不让启动失败）；`stop()` 排在 reloader `drain()` 之后（在飞的 reload 不会再 fire reconcile 与拆伙赛跑）、`assembler.settle()` 之前。
  - **fixture 是 SDK 自家的 `MCPServer`**（§14 测试面行）：`stdio_server.py` 注册 `echo`/`wipe`（带 readOnly/destructive annotations，T11.3 复用），env 通道收 PID 文件路径（SDK 用最小默认环境起子进程，plan env 是唯一进得去的路，顺带把这条语义钉成了活测试）。

- **验证**：新 `test_mcp_clients.py` **10 例**——三条验收口径全部走**真 SDK + 真子进程**：fixture 连上并列出 2 工具、stop 后子进程被回收（`kill(pid,0)` 轮询，测试里刻意不碰 `waitpid`——子进程归属 loop 的 child watcher）；SIGKILL 子进程后 ≤20s 内出现新 pid 且目录重取（`attempts>=1` 留痕）；`sleep` 假 server 握手超时后 `start()` 有界返回、该条目 DEGRADED、健康兄弟照常 CONNECTED。fake transport 钉时序契约：enter 失败不 exit（配对规则）、ping 死 ⇒ 关旧起新且 attempts+1、退避在成功后复位、plan 拒绝 ⇒ findings 不抛、reconcile 的 keep/replace/add/drop/enable 五形、`ok=False` 与 pre-start 报告不动作、错误文本不含 fixture 的 URL 与 header 值。全仓 hermetic `make test`：除 §1 记在账上的三例预存在失败外全绿；`make lint`（ruff check/format、pyright **0 error**）绿；`make config-check` 0 error；`make gen-ts-check` **无漂移 550 行**（本片零线改动——`/mcp/status` 是 T11.5 的活）。

- **交下去的账**：
  - **T11.3**：桥接读 `manager.tools(name)` 注册 `mcp__<server>__<tool>`、调用走 `manager.client(name)`（`raise_exceptions=False` 默认 ⇒ 工具级失败以 `CallToolResult.is_error` 返回而非异常，dispatcher 的 TOOL_CALL_FAILED 映射在那里做）；条目 DEGRADED 时 `client(name)` 返回 None——"server 暂时缺席"要渲染成诚实的工具错误，不是静默。annotations→默认权限读 fixture 的 `echo`/`wipe` 两把真标签。
  - **T11.4**：`elicitation_callback` 在 `_sdk_client` 的 Client 构造点注入（现在是默认 None——server 侧 elicitation 会以错误收场，本片口径如此）。
  - **T11.5**：status 端点 = `manager.status()` + `manager.findings()` 的 JSON 化（脱敏已由形状保证，端点只需不复述 command）；`report` 审计面要不要并 mcp 段届时一并定。
  - **升级 SDK 时**：ping 探针与 `mode="legacy"` 是一对耦合决定（TODO 注已在），动前先读 `_probe.negotiate_auto` 的新语义。

### M11 T11.1：MCP 配置层 —— `MCPPlan` 是交付形状，路径口径住在 loader

- **任务要求**：§9 T11.1 行——新 `mcp/config.py`：`config/mcp.yaml` → `MCPPlan`（stdio command+args+env、http url+headers、`requires_approval`、`enabled`、`connect_timeout_s`），secret 仅 `${env:}`。验收：单测（配置校验、缺 env 报错清晰、路径越界拒绝）。

- **实现口径**：
  - **判定与交付分居两处，扇门只有一个**：路径裁决住 `app/config/loader.py` 的 stage 5（新谓词 `declared_path_problems`，与 plugins/hooks 的 containment 同批执行 ⇒ boot 拒启动、reload 保旧快照、`config-check` 报同一批 finding，一个作者）；`app/mcp/config.py` 只做**交付形状**，且不 import `mcp` SDK——T11.2 的 clients.py 才需要协议依赖，此前 import 本模块必须便宜（ADR-007 的导入面账）。方向沿用 skills/subagents 先例：`app.mcp` 读 `app.config`，运行时层不反向依赖它。
  - **口径只审"声称是路径"的 token**（argv 是自由文本，门误伤一次就会被绕成装饰）：`..` 路径段一律拒（段=按 `/` 切分；`0..255` 无此段，`--k=../x` 要连 flag 值一起扫——glued 首段 `--k=..` 会漏）；`~` 拒绝（stdio 走 exec 无 shell，波浪号会以字面量进 child）；`./` 前缀与 command 里含斜杠的相对值归一化后必须落在 `config/` 内（§5 的相对锚点是仓库根）。**绝对值放行**：在此阶段与 `${env:VAR}` 展开值不可区分，而 §5 明文允许 path 用 env 引用；`*.local.yaml`（宿主事实的既定落点）本就不经 stage 5。裸相对 argv 词（`config/mcp/fs-root`、`@scope/pkg`）不改写也不被审——它们不是路径声称，语义由 plan 携带的 `cwd=repo_root` 在 spawn 时钉住。
  - **`MCPPlan` = launch shape**：超时两层解析（server 值 ?? roster 根值）在 builder 完成，消费者不再复算；disabled server **留在名册**、`connectable` 收窄（T11.5 的 status 要分得开"关着"与"不存在"）；`env`/`headers` 保持 `SecretStr`（repr 安全，解包是 clients.py spawn 时的显式动作）；stdio 的 `./` 声称被锚成绝对（`--root=./x` 重建为 `--root=/abs/x`，flag 形状保留），相对含斜杠的 command 同理（execvp 语义：含斜杠即路径）；`__post_init__` 把 transport 两半 XOR、stdio 必带 `cwd`、名册名字唯一钉成结构。
  - **builder 复读同一谓词是为不经 loader 的来源兜底**：插件贡献的 servers（T12.4 之前不存在，之后经 merge 进快照）不经 stage 5；`build_mcp_plan` 重跑 `declared_path_problems`、收集式抛 `MCPPlanError`。经正常门装载的名册永远触发不了它——触发即指认手工构造。
  - **§2 架构图的"``MCPPlan(+已连工具)``"本片不落 snapshot**：`ConfigSnapshot.mcp` 维持原始 `MCPConfig`（loader 的门对 source/行号归因负责），plan 由 T11.2 的 lifespan 按快照代际派生；"(+已连工具)"的增长在 clients.py。

- **验证**：新 `test_mcp_config.py` **18 例**全绿——装载+建计划字段逐一对账（锚定、超时 fallthrough、disabled 保留于 `servers`/缺席 `connectable`、header 拼接值）；`repr(plan)` 无敌意明文（`**********` 在、fixture 值不在）；缺 env 与空 env 各报具名变量且 fault isolation（`loaded.mcp is None`）；schema 形状错（stdio 携 url）仍走同一扇门；**拒绝面 7 组参数**（command 的 `..`/`./` 逃逸/`~`/裸相对逃逸，args 的 `..` 段/`=` glued/`./` 声称）各钉精确 `servers[0].*` path、"containment 不 void 模型"（plugins 先例）与 builder 复读同路径；**不误伤面**三 server 零 error（PATH 名、`${env:}` 绝对 root、`@scope/pkg`/`0..255`/裸 `config/…` 词 argv 原样透传）；`MCPPlanError` 收集两条具名 problem；结构 pin 四例；空名册合法。全仓 hermetic `make test`：除三例**预存在失败**（89b4037 出厂配置漂移，见 §1"待决账"）外全绿；`make lint` 触改文件绿（ruff check/format、pyright 0 error）；`make config-check` 出厂树 0 error；`*.local.yaml` 覆盖与 plugins/hooks 既有门未受影响（相关用例全绿）。

- **交下去的账**：
  - **T11.2**：`clients.py` 消费 `plan.connectable`，在此首次 import SDK——stdio 用 `command/args/env 解包/cwd`（`StdioServerParameters`），http 用 `url/headers`；建 plan 处捕 `MCPPlanError` → 该 server 降级 disabled + 写 `ConfigIssue`/report（§12 风险行的既定口径：坏 server 不拖垮启动）；重连退避与健康状态归它，本层只交静态名册。
  - **T12.4**：插件贡献的 mcp servers 进 merge 后，manifest 校验侧应复用 `declared_path_problems` 做同一条路径口径（装配期报错优于 lifespan 降级），别让 builder 的兜底成为插件路径的第一道门。
  - **T11.5 / docs/mcp.md**：status 面读 `plan.servers`（含 disabled）时不得外泄 command/args/env 名（§7 脱敏行）；文档要写明"宿主 binary 与数据目录用 `${env:}` 或 `mcp.local.yaml` 表达"这条口径的边界（loader 放行绝对值≠鼓励写进提交文件——CLAUDE.md 可移植性是评审侧的门）。


### M15 T15.4：收口 —— 文档跟上门形到每一处，两态皆一等公民

- **任务要求**：§9 T15.4 行——测试语义收口（前片已兑现，核对无尾巴）、net.py docstring 残差条目、plan §8.5/§12/§13.2-12 与 architecture/skills 的同步、全仓门槛绿。

- **落点清单**（同步不是复制措辞，是每处回答它自己那节的问题）：
  - **plan**：§8.4③ 的沙箱不对称句——"需要 SSRF 校验与 allowlist"改为门形事实（名单管免卡、卡管放行、闸管边界）；§8.5⑤ 的防护枚举——"DNS 重解析后二次校验"（T6.7 的原话）替换为**连接钉在通过校验的地址**，并补 `denied_domains` 压过一切；§5 tools.yaml 注——"域名 allowlist"改"免卡/硬拒名单与 unlisted"；§12 两行——网络放宽行的兜底拆成"内网 IP 归地址闸、公网地址上的内部服务归 denied_domains"，injection 行的缓解链重排为"包裹 + 未列逐站弹卡（外泄目的地要么先过人的卡、要么进免卡名单）+ 闸与钉连 + denied + redact + config-check 提醒"。
  - **architecture**：配置表行、威胁模型条、injection 加固条同口径；refs 条里"model not in allowlist"是 allowed_models 的事，不动。
  - **skills.md**：评审清单第 6 条——"能上网"从配置陈述降为条件句（出厂免卡名单为空 ⇒ 每站要人批卡；技能步骤把网络当既有事实就是评审红点）。
  - **代码注释**：`net.py` 头部两段（roster 不再回答"能到哪儿"；§7→§6 指针纠错）与 `builtin/__init__.py` 的同款误指。**§13.2-12 在 r3.97 已记关闭**，核对无误。
  - **测试面核对**：名单准入用例已在 T15.2 整体换成两态显式化（deny 保全套硬拒回归、ask 走卡语义），无残留。
- **两态漂移探针**：(1) 出厂树 `unlisted: deny` + denied 条目 → 全仓 3222 绿；`LISTEN_ADDR=0.0.0.0` 下出网告警**按预期消音**（1e+1w，e 为既有 §8.11）。(2) 改回 ask 并填 `[docs.example.com, "*.pypi.org"]` → shipped/check/net/engine 四套绿。探针顺手实证了装载器一个既有行为：YAML flow 序列里裸 `*` 是 alias 起始符，`*.pypi.org` 不引号会在 `tools.yaml:48` 报 syntax error——**名单条目要引号**这条运维口彩值得知道（config-check 报得准）。探针改动全部还原。
- **M15 交下去的账**：无代码欠账；**手动验收留用户**（真 provider 环境 fetch 全链三断言：在册免卡、未列弹卡+session 记住、denied 批不动）。开 M12 时按维护规则 3 把本文件 M15 各节移入 `progress-history.md`。

- **验证**：全仓 hermetic `make test` 绿；`make lint` 全绿（ruff/pyright 0 error、config-check 0 error+既有 2 warning、gen-ts 无漂移）；docs/注释改动过隐私 grep。

### M15 T15.3：配置面与可见性闸 —— 文案跟上门形，公网弹卡不再无声

- **任务要求**：§9 T15.3 行——`tools.yaml` 注释块重写、`config/README.md` http_fetch 行改口径、config-check 新 warning（`unlisted: ask`×非 loopback）、sandbox.md 不对称说明随之改。同时收掉 T15.2 留的"行为已翻、文案未翻"中间态。

- **实现口径**：
  - **新门是 §8.11 listen gate 的姊妹，不是新族**：`_fetch_egress_issues` 与 `_listen_issues` 同处、同用 `_listen_host`/`_is_loopback_host`、同守"config-check 不猜"的纪律——`LISTEN_ADDR` 未声明时**沉默**（registration 那条已经就"未声明"提醒过一次，同一空缺报两条是让人学会略过报告的噪音）。级别是 **warning 不是 error**：ask 是合法缺省，公网部署选它就要接受卡片是唯一闸这个事实，提醒即可，拦门反而把缺省变成需要绕过的障碍。
  - **消音出口显式化**：`enabled=false`（无出网可言）、`unlisted: deny`（名单即闸）、loopback（人就在旁边）三条路径各自返回空——warning 文案里直接点名 `unlisted: deny` 出口，报告读得到解法。
  - **文档同步的落点选择**：`tools.yaml` 注释重写为"免卡名单/unlisted/denied_domains/钉连+每跳重查"四段（YAML 值本身不动——出厂空名单+缺省 ask 是有意的出厂姿态，行为在 T15.2 已翻，注释只是追认）；README 改两处 posture 行（"空名单=全拒绝"那句整体作废）+ 规则语法注（手写规则仍需两条、名单投影自动补 apex）；`docs/sandbox.md` 第 6 节整段重写——控制点 6→8 条、rebinding 残差段从"已知残余，不粉饰"改为"已关闭（T15.1），且它正是 ask 缺省的前置条件"、新增可见性闸条。**计划文字纠错**：T15.3 原文写 "sandbox.md §7"，实际的不对称节是 §6，落地按 §6 执行并在 plan 行里记了这笔。
  - **刻意不动的**：plan §8.5 不变量行与 §12 风险表里 http_fetch 的措辞（"SSRF 过滤"等）——T15.4 的收口清单里有它们，跨片改文档会让本片的 diff 混入不属于它的评审面。

- **验证**：`test_config_check.py` 新增 `test_fetch_egress_ask_gate_warns_only_on_public_bind`（默认树×0.0.0.0 恰 1 条 warning 且文案带出口、三种 loopback 形态/`deny` 档/`enabled: false`/未声明全静默）；`test_closed_registration_needs_no_listen_declaration` 的断言按 path 收窄（新告警与 registration 门不同族，不许互相遮蔽）。`make config-check` 三态实测：unset=2 warning（不变）、`LISTEN_ADDR=0.0.0.0`=1 error（既有 §8.11）+2 warning（新增出网条）、loopback=1 warning。全仓 hermetic **3222 passed**、docker net 绿、`make lint` 全绿；tools.yaml/README/sandbox 改动过隐私 grep（无本机拓扑/registry/路径事实）。

### M15 T15.2：门形翻转 —— 名单管免卡，卡片管放行，硬名单管拒绝

- **任务要求**：§9 T15.2 行——`unlisted: ask|deny`（缺省 ask）+ `denied_domains` 进 schema；allowed 命中=权限层免卡；denied=全模式硬拒；未列走 `unlisted` 分支；工具描述改口；`unlisted: deny` 逐字节复刻旧姿态。

- **实现口径**：
  - **投影是纯函数，住在 schema**（`http_fetch_scope_rules(entry)`，返回 `(rule, knob)` 对）：allowed→ALLOW、denied→DENY；`*.x` 条目展成 **apex + suffix 两条**——两套词法对星号的读法不同（名单的 `*.` 含 apex 是 T6.7 的既定语义，规则语法的 `*.x` 是纯 `endswith`），只展一条就会出现"能抓却弹卡"或"免卡却拒抓"的两门不一。PermissionRule 构造即过语法门，坏投影在装配时炸而不是在门后沉默。
  - **引擎每 run 派生一次**（`PermissionEngine.__init__`；快照冻结故一次即够），evaluate 时拼在操作者规则之后——`deny > ask > allow` 的效果优先序**天然给出**全部所需：操作者手写的 ask/deny 压过合成 allow（"名单免卡，但规则更响"）、合成 deny 压过一切含 bypass（规则层在 bypass 降级之下、plan floor 之上，modes.py 原层次零改动）、同效果打平时操作者行先报（引擎原有"operator first"约定）。**没有新引擎机制**：这是 ADR-009 平坦效果序的一次应用，不是对它加例外。
  - **provenance 走 `mode_presets` 的先例**：`config/tools.yaml:http_fetch.allowed_domains#i`，只进审计 `rule_source` 列；合成规则**绝不并入** `snapshot.permissions.rules`/`rule_origins`——prompt 的权限段、`/capabilities`、config report 渲染的仍是操作者名单（§13-D6 受众分界不因投影开口子）。守卫用例钉住"发布名单不涨行"。
  - **handler 侧仍是每跳的终审**：引擎只对**第一跳的 target** 说话，302 落在哪个域是 handler 逐跳重查的——denied 与（deny 姿态的）未列在 `_authorize` 里照旧硬拒，ask 姿态下 allowed 命中与否决定 handler 拒不拒"名单外+无卡场景"不存在（卡在前），只决定 deny 姿态的短路。`unlisted_asks` 由 `getattr(entry, "unlisted") != "deny"` 读出：**缺字段=ask**，快照代际不会静默退回旧姿态。空名单短路只在 deny 下触发（ask 下"配置关闭"不再为真）。
  - **已知中间态（T15.3 收口）**：shipped `tools.yaml` 的 allowed_domains 注释仍写 "deny-all 缺省"、config-check 无 `unlisted: ask`×非 loopback 告警、`config/README.md` 未改口——行为已翻、文案未翻，刻意留给下一片（每片单独审批的纪律）。

- **验证**：schema 三组（缺省/值集/坏 DomainStr；投影形状·去重·空名单）；`test_permissions_engine.py` `TestFetchScope` 10 例（免卡+provenance、wildcard 双形状+lookalike 仍问、**ask→session grant→二次免卡且换 host 仍问**（计划 e2e 链的完整闭环在决策所在的层钉死：HTTP 层完成真 fetch 需要把 `_TEST_TRANSPORT` 缝进 `create_app`，侵入面与本片不成比例，卡→resolve→行的既有 HTTP 用例在 `test_api_hitl_e2e`）、denied 压操作者 allow、denied 在 bypass 仍拒、操作者 ask 压合成 allow 且报操作者行、plan floor 拒在册域、deny 姿态决策不变、发布名单不污染、投影对他工具逐字节惰性）；`test_tools_net.py` deny 显式化 6 处 + ask/ denied 新 5 例（含重定向落 denied 域逐跳拒、IP 字面量在 deny 下需自己的条目）；描述锚点 approval/deny-listed/re-checked。全仓 hermetic **3221 passed**；docker net e2e 绿；`make lint` 全绿（gen-ts 无漂移——工具配置不进线格式模型）。

### M15 T15.1：connection pinning —— 检查过的地址就是拨出去的方向

- **任务要求**：§9 T15.1 行——把"步骤 4 校验的解析结果"变成"实际连接的目标"，关闭 §13.2-12 的 rebinding 残差；门形（五层次序、拒绝码、文案）零改动；为 T15.2 的 `unlisted: ask` 缺省铺路。

- **实现口径**（含对计划文字的成形偏离）：
  - **偏离：不加 transport 层。** 计划原文写"自建 `httpx` transport/网络后端"；落地发现更小的门在 URL 层——httpcore 的连接池按 **request URL 的 origin** 拨号，对 IP 字面量不再走解析。于是 `_authorize` 的返回扩为 `(url, host, 已验证地址元组)`，`_pinned_request` 把请求 URL 的 host 改写为已验证 IP，**同一个域名从三个面各就各位**：TCP 方向 = IP 字面量，`Host` 头与 `sni_hostname` 扩展（httpcore 以它作 TLS `server_hostname`：SNI 与证书按名校验）= 守门比较过的名字。测试接缝（`_TEST_TRANSPORT`）看到的正是 socket 会拨的东西——断言面即线面。
  - **多地址回退不丢**：钉选按解析序逐个试，仅连接期失败（`ConnectError`/`ConnectTimeout`）走下一地址——这是 anyio 解析循环原本就有的行为，pinning 不许把它缩成"第一答案或没有"；**连接建立后的失败一律不重试**（第一台服务器已经收到请求；重发等于把一次调用变成两次——与手动跟跳转同一条纪律）。全败后落既有 `_transport_message` 文案，无新失败类。
  - **重定向的 join 用未钉 URL**：相对 `Location` 必须解析在站名上；若解析在 IP 字面量上，下一跳的 `Host` 会带着字面量去敲名字型虚拟主机的门。每跳重新授权 ⇒ 重新解析、重新校验、重新钉——hop 边界上的 DNS 变化被**当作新目标重新过门**，这是设计而非漏洞（302 是模型可见输入）。
  - **IP 字面量 URL 是恒等钉**：名字槽位装字面量本身（与旧行为的线面完全一致），`explode_resolver` 用例钉住"从不出 DNS"。IPv6 答案以 bracketed 字面量上 wire（`https://[2606:…]/page`），Host/SNI 仍携域名——钉不是 IPv4 形状的把戏。

- **验证**：`test_tools_net.py` 新增 `TestPinning` **7 例**（钉后线面三元组、一跳一次解析的构造性断言（rebinding 无第二次答案可分岔）、多地址逐个试、全拒一份文案、post-connect 不重试、IPv6 字面量、相对 Location 不搬门牌）；`test_case_trailing_dot_and_port_are_the_same_host` 随线面改口（URL host=IP、名字进头与扩展、非默认端口进 authority）；文件 docstring 记两缝口径。既有全套（allowlist/SSRF/URL 形/重定向/响应/上限 55 例）零改动全绿。真网面：`tests/docker/test_tools_net_e2e.py` 全绿（真 DNS + 真 TLS 握手下证书按名验证通过）。全仓 hermetic `make test` 绿、`make lint` 全绿（ruff/pyright 0 error、config-check 0 error、gen-ts 无漂移）。

### r3.107 计划外：`${env:}` 名单改由 `.env.example` 派生 —— 测试门由红转绿

- **任务要求**（用户定案）：修掉"新增一个 `${env:NAME}` 就要到处补测试 env"的结构性病因；名单从 `.env.example` 加载，值按规则给（**不**维护人工 fake 键表——"增删时一般不会注意到单元测试还要对应改"）。
- **实现**：新 `service/tests/unit/hermetic_env.py`：`read_dotenv(.env.example)`（**生产解析器**，注释/`export`/键名形状同一张嘴）取未注释键集 → `hermetic_value(name, raw)` 三条规则：① 凭据形状名（末段 ∈ CREDENTIAL_SUFFIXES，或整名裸后缀如 `PGPASSWORD`）→ `FAKE_SECRET`；② **空值** → `FAKE_BLANK`（空 `${env:}` 展开是 loader **拒绝**而非"未设"，模板笔误不该以无关 config 错误现身）；③ 其余保留模板原值。接入 4 个文件共 8 处硬写点（`http_app.py:boot`、`test_main_app.py`×5、`test_shipped_config.py:TEST_ENVIRON`、`test_config_check.py`）。
- **两条守卫（新增即实测过会红）**：`test_shipped_config.test_every_shipped_env_reference_has_a_hermetic_value` 用生产函数 `app.config.loader.env_references_in` + `parse_yaml_document` 扫 `config/*.yaml`，断言引用集 ⊆ 派生集——实测把 `ALI_KEY` 从模板注释掉后它回显 `config references ['ALI_KEY'] that .env.example does not name`；`test_repo_hygiene.test_env_template_values_are_placeholders` 断言模板每个未注释值是 `<占位符>` 或空——它是规则③的安全前提（否则有人把真 key 写进跟踪模板，就会被"保留原值"读进测试进程；原先这条只写在 `NOT_IGNORED_PATHS` 的注释里，是意图不是事实）。
- **`.env.example` 头部改口**：明确**两类 env** —— (1) `app/core/env.py` 白名单（`test_env.py` 钉）、(2) config `${env:NAME}` 引用的名字（不经 `EnvSettings`；`OPENAI_API_KEY` 两类都是，`ALI_KEY` 只属后者），并把原"--- others ---"节改成"config-referenced credentials"节 + 写明"值留占位符"的理由。
- **刻意不动**：`test_config_trust.py`（故意只给一把 key 的信任用例）、`test_ops_scripts.py`（CLI 的最小环境正是该用例的论点）、`test_sandbox_docker.py`（凭据脱敏用例，值本身是断言对象）。
- **验证**：全量 `pytest -m 'not live and not docker'` **3250 例全绿，exit 0**（修复前基线：113 ERROR + 25 FAILED，逐条核对失败原因均为同一条 `config/mcp.yaml:servers[0].headers.Authorization environment variable ALI_KEY is not set`）；`make lint` 全绿（ruff check/format、pyright 0 errors、config-check 0 error、gen-ts 无漂移）。


### r3.106 计划外：MCP 空闲零流量 —— ping 摘除、存活按需发现

- **任务要求**（用户直接指令）：rostered 远端 MCP server 不该在空闲期被连续调用；ping 既已是 2026-07-28 移除的 legacy verb，就按新标准的思路替换而非沿用。
- **实现**：`app/mcp/clients.py` —— `_Entry` 加 `fault: asyncio.Event`；`_park(entry)` 不再持 client、改为并发等 `stop`/`fault` 两个 `Event`（loser 在 `finally` 里取消并 gather 收干净，不留悬挂 task）；`call_tool` 的 `except` 走新 `_drop_session`（撤 client+撤 tools+标 degraded+`last_error`+epoch bump+`fault.set()`，然后**照旧上抛**）；`_own` 在**发布 `entry.client` 之前**消费 `fault`（故障只可能关于已发布的会话，clear 晚了就会让新会话一停上去就结束），并在 tail 处以 base 退避重连（一次死会话 ≠ server 拒绝握手，但重连再失败仍照常翻倍）；删 `heartbeat_s` 形参、`ClientLike.send_ping`、`ping is removed` 的 `filterwarnings` 与 `warnings`/`MCPDeprecationWarning` import。
- **两条边界写进合同而非暗示**：① **不重放**——`tools/call` 不幂等且会话死亡时无法断定请求是否已达 server，故失败上抛由桥报给模型（桥的既有契约不变）；② 目录随会话撤回——`bridge.build_mcp_specs` 只看 `manager.tools(name)`，其文档原话"未连接者不贡献工具"自此才真正成立（旧行为是保留陈旧目录、调用时才回"not connected"）。
- **验证**：`tests/unit/test_mcp_clients.py` 12 例绿（原 ping-death 例改写成三例：`test_idle_session_emits_no_traffic`（fake 计协议 verb 调用数，睡 0.5s 后仍为 connect 期那 1 次——"没有后台流量"只能这样钉）、`test_call_failure_drops_session_and_reconnects`（异常上抛/即时 DEGRADED/目录撤回/epoch 前进/finding 一条/base 退避重建/`attempts` 仍是握手计数器=0）、`test_stale_client_failure_does_not_fault_the_live_session`）；真 SDK 的 `test_stdio_child_killed_reconnects` 改为**调用驱动**口径（先证明活着能答、SIGKILL、下一次调用抛且即时 DEGRADED、新 pid 回 CONNECTED、再调用又通）。`make test` 全量：本文件与 MCP 相关面全绿；残留 ERROR/FAILED 是 `config/mcp.yaml` 的 `${env:ALI_KEY}` 在测试环境未注入所致（r3.106 之前即如此，未在本片顺手改；**由 r3.107 修掉**）。
- **本片不做**：`httpx2` logger 静音（用户明示不改）；`heartbeat_s` 不进 `mcp.yaml`（无周期探测即无旋钮语义）；`mode="auto"`/discover 迁移与 `ttlMs` 缓存、`Client.listen()` 另片评审（`_probe.py` 的 discover 探针不吃 `read_timeout_seconds`，动它要连带解决超时预算，与 ADR-007 生命周期口径一起改）。


### r3.105 计划外：时间形态改址 —— prompt 去时钟、user 行带后缀、前端改显示

- **任务要求**：系统提示词去掉当前时间；每条用户消息末尾附加含星期的当前时间；前端显示剥离该后缀并改为气泡上方居中时间戳（分钟精度、无星期、today/当月/本年递减省略、与上条用户消息 ≤5 分钟不显示）。
- **实现**：后端 `context.py`（删时间行、`_assemble`/`_environment_text` 去 `now`、`ContextBuilder` 去 `clock`、新增 `format_time_suffix`）+ `assembly.py`（`submit`/`steer` 两处写行附后缀；校验次序不变、针对原文）+ `build_context` 的 `clock` 形参取消。前端 `time.ts`（`stripTimeSuffix`/`stampFromIso`/`formatChatTime`/`CHAT_TIME_GAP_MS`）+ `transcript.ts`（`PlainItem.stamp/timeLabel`、列表尾 `stampUserTimes` 一遍、`buildTranscript` 注入 `now`）+ `titles.ts` 剥离 + `MessageRow.tsx` 居中时间行。测试镜像正则住 `tests/unit/http_app.py`（`strip_time_suffix`，`anywhere=` 供清点数段前的行中位置）。
- **验证**：service `uv run pytest` 全量绿（新用例：`test_prompt_carries_no_wall_clock`、`test_time_suffix_spells_the_wire_format_exactly`、`test_user_rows_land_with_exactly_one_wall_clock_suffix`；受影响断言 ~18 处改走剥离 helper）；web `vitest` 346 例绿（新增 strip/format/间隔/回退/steer/标题/markup 用例）、`tsc --noEmit`/`eslint`/`prettier --check` 绿。文档同步：plan §6 message 行时间契约、§7 两端点行、architecture §6.4 三处。


### M16 T16.2：真机验证 —— 构建绿、全套 docker 门禁绿

- **任务要求**：§9 T16.2 行——`make sandbox-build` 与 `make test-docker` 实测绿。
- **构建**：`make sandbox-build BUILD_PROXY=<部署侧代理>` 成功（镜像 3.13GB，代理值是部署事实不入册）。验证驱动的三处机制修正：① 默认源路径确认（Dockerfile 烘焙的 mirror 默认生效，apt 层首轮即过）；② yq 下载层补 `BUILD_PROXY` 构建期 curl 代理 + 自动 `--network host`（见 r3.103），curl 加 `--retry/--speed-limit/-C -`；③ `describe_build_failure` 补 "No matching distribution" 指纹（**可用性**失败——索引可达但不提供某钉版——旧指纹会漏判成通用失败），相应钉版调整至索引可解析的自洽集（终态见 requirements.txt）。
- **探针**：`test_sandbox_image.py` 42 例全绿——新 CLI 版本探针、pip 分组 import 冒烟、yq mikefarah 方言指纹、zip/Excel 中文往返/parquet+duckdb/reportlab 写→pymupdf 读/matplotlib Agg+CJK 像素断言 五条功能回路、`--network none` 真阻断、坏 mirror 构建指名源。三条功能探针首跑失败**全是测试代码 API 误用**（calamine `get_sheet_by_index`、duckdb relation 无 `fetchone()`、matplotlib `FontProperties(fname=)` + `pymupdf` 替 `fitz` 弃用别名），修正后绿——镜像侧一次没错。
- **e2e 回归**：`test_tools_sandbox_e2e.py`、`test_tools_net_e2e.py` 全绿。
- **docker 套件代理口**：`built_image` fixture 读 `SANDBOX_BUILD_PROXY` env（未设=普通构建，CI/GitHub 可达机不受影响），设了就给该次 build 加 `--network host --build-arg BUILD_PROXY=…` 复用 yq 层缓存——本套件在代理机上跑得起来，且失败提示指名这个 env。
- **验证**：`make test`/`make lint` 全绿；`make sandbox-build`（带代理）成功；`make test-docker` 全绿。

### M16 T16.1：镜像扩容 + 合同同步 —— 三处真相一个守卫

- **任务要求**：§9 T16.1 行——Dockerfile apt 扩容、requirements.txt 新建（全钉版）、yq Go 版、注入语义改口、docs/sandbox.md 合同重写、漂移守卫、docker 探针扩容。

- **范围决定**（用户审定后落地，理由留在会话；此处只记结论与去处）：
  - **收**：curl/wget、xz-utils、zip/unzip、file、tree、less、patch、procps、sqlite3、poppler-utils、pandoc、ffmpeg、fonts-noto-cjk、libglib2.0-0t64；pip 侧数据（numpy/pandas/scipy/pyarrow/duckdb）、Excel（openpyxl/xlsxwriter/python-calamine）、图像（Pillow/opencv-headless/scikit-image/imageio）、文档（python-docx/python-pptx/PyMuPDF/pypdf/reportlab）、Web（requests/httpx/bs4/lxml/trafilatura）、格式（orjson/PyYAML/jsonschema）、可视化（matplotlib/plotly/tabulate）、工具（rich/tqdm/dateutil）、开发（pytest）。
  - **不收**（连同理由写进 `docs/sandbox.md` §2"刻意不装"表）：netcat-openbsd/dnsutils/iproute2（放宽网络档下构成绕过 ADR-017 `http_fetch` 门形的裸 socket 出网通道）、build-essential/cmake/pkg-config（清单内全部包有 cp313 wheel，运行期无网装不了需要现场编译的东西）、gawk（mawk 够用）、node/npm、xlrd（calamine 覆盖 .xls）、pdfplumber（与 PyMuPDF 重叠）、polars（与 pandas+duckdb 重叠）、aiohttp（httpx 覆盖异步）、pydantic（服务层建模，沙箱校验用 jsonschema）、ipython（exec 路径非交互）、chardet（requests 已带 charset-normalizer）、kaleido（plotly 产物走 HTML 路线）。
  - **yq 方言**：apt 源的 `yq` 是 kislyuk jq-wrapper（Debian trixie 3.4.3），与"常用"的 mikefarah Go 版语法不兼容 ⇒ Dockerfile 构建期下载 Go 二进制：`v4.55.1` 钉版 + amd64/arm64 双 SHA-256。哈希取自官方 release 多哈希账本（`checksums` 资产的 SHA-256 列，按 `checksums_hashes_order` 定位），amd64 二进制经本机下载实测比对一致；`YQ_DOWNLOAD_BASE` 供不可达 GitHub 的部署换源（不经 settings 注入，理由见 `docs/sandbox.md` §3）。
  - **版本钉版口径**：全部钉版在默认索引可解析且有 py3.13 可装 wheel（cp313/abi3/py3-none 任一，构建实测）；requests/httpx 维持 T6.3 原钉版不动（无关漂移不进本片）。
  - **注入语义**（把 mirror 默认值烘焙进 Dockerfile 后，`build.py` 旧语义失真，本片改口）：未传 ⇒ 不传 build-arg ⇒ 落 Dockerfile 烘焙默认（现为参考部署的公共镜像站，不再是上游）；`--apt-mirror ""`/`--pip-index-url ""` ⇒ **显式传空 build-arg** 走 Dockerfile 空值分支 ⇒ 上游源（make 变量测不出空串，要直接跑脚本）；`BASE_IMAGE` 空串无意义（`FROM` 不能为空），视同未传。失败诊断的空串建议按源类型条件化（base_image 不给）。
- **守卫**：新 `tests/unit/test_sandbox_image_contract.py`（hermetic，`make test` 内）——Dockerfile apt 段逐包、requirements.txt 逐钉版、yq 钉版号，三者在 `docs/sandbox.md` §2 必须逐字在位（apt 名要求反引号包裹，杜绝 "less"⊂"regardless" 类子串假阳性）。首跑即抓出两处文档缺漏（`ca-certificates`、`ripgrep` 未入表）——守卫先于人证有效。
- **docker 探针矩阵**（`test_sandbox_image.py`，T16.2 验证）：CLI 版本探针扩到新 apt 面；pip 按 6 组 import 冒烟（`import cv2` 即验 libglib 接线）；功能回路 5 条——zip 往返、Excel 中文往返（openpyxl 写→calamine 读）、parquet+duckdb 聚合、reportlab 写→PyMuPDF 读、matplotlib Agg 渲染 CJK 并**断言像素有墨**（缺字体出方框不抛错，只有像素断言抓得住）；yq 方言用版本横幅里的 mikefarah URL 做指纹。构建 fixture 超时 600s→3600s（镜像量级变了）。
- **文档同步**：`docs/sandbox.md` §2 重写为 CLI 表 + Python 表 + "刻意不装"表三块（合同=镜像里有什么+为什么没有别的）；§3 优先级列表第 1/4 条按新语义改写并补 yq 换源口径；§4 补守卫与探针矩阵一句；`settings.yaml` 注释、`sandbox_build.py` 帮助文本、Dockerfile 头注释同口径。
- **验证**：hermetic `make test` 全绿；`make lint` 全绿（ruff check/format、pyright、config-check 0 error + 既有 2 warning、gen-ts 无漂移）；合同守卫 3 例绿；build 单测 15 例绿（含新增空串覆盖/未传回退/BASE_IMAGE 空串三例）。真机部分归 T16.2。
- **交下去的账**：
  - ① pandas 钉在 3.x（与 2.x 有行为差：CoW、字符串 dtype），agent 生成脚本按 3.x 语义；要保守改 2.3.x 是单行变更。
  - ② PyMuPDF 是 AGPL-3.0：内部使用无碍，镜像若对外分发需先复核（requirements.txt 与 §2 均已注记）。
