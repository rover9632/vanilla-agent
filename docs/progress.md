# vanilla-agent 进度日志 · 进行中

> **当前活动里程碑（M15 出网策略改造）**的计划修订索引与 TODO 实现/验证记录，承接 `docs/plan.md` §9/§14 移出的内容。
> 本文件只保留当前里程碑的相关内容；已收官里程碑（现 M0–M11、M14）冻结在 **[docs/progress-history.md](progress-history.md)**。
>
> **维护规则**：
> 1. 每完成一个 TODO：在 `plan.md` §9 勾选状态、更新其头部进度计数，并在本文件 §1 追加一行修订索引、§2 追加实现/验证记录；验证细节不回写 `plan.md`。
> 2. `progress-history.md` 是冻结存档 —— 日常进度**不改它**。
> 3. 新里程碑开启时：把本文件中旧里程碑的 §1 索引行与 §2 记录整节移入 `progress-history.md`（索引按日期序插入、记录按原节序追加），本文件重置为新里程碑（含本头部的里程碑标注）。
>
> 隐私与可移植规则同样适用（见 CLAUDE.md「文档的隐私与可移植性」）。

## 1. 计划修订与完成索引（M15）

> 只记**变更内容 + 落点**。决策理由与调查叙述属于会话/评审记录，不写进仓库。
> M11 各节与 r3.90–r3.95 索引行（含测试策略收口）已随 M15 开启入档，见 `progress-history.md`。

- **2026-12-18 r3.96**：**M15（出网策略改造）插入计划**，未开始实施。定案进 `plan.md`：§2 **ADR-017**（`http_fetch` 从"名单准入"改"默认询问 + 名单免卡"：`allowed_domains` 降为 pre-approved 免卡名单、新增 `unlisted: ask|deny`（缺省 **ask**，用户明示）与 `denied_domains` 硬拒名单；scheme/每跳地址检查/大小与超时界/untrusted 包裹原样保留）；§9 **M15 T15.1–T15.4**（实施序 T15.1 connection pinning → T15.2 门形翻转 → T15.3 配置面/config-check/README → T15.4 测试与文档收口；`unlisted: deny`+空名单逐字节复刻旧姿态）；§13.2-12 rebinding 残差改记"由 M15 回答，T15.1 先行"；§9 头部进度行 92→96。背景与"全球信任域名名单为何不存在/不顶用"的论证留在会话记录。
- **2026-12-18 r3.97**：**T15.1 connection pinning ✅**（`net.py`；对计划文字有一处成形偏离：不新增 transport 层，改为请求 URL 改写为已验证 IP + `Host` 头 + httpcore `sni_hostname` 扩展——"钉"落在 origin 选择上而非 socket 层，理由与形状选择写进 §2）。§13.2-12 rebinding 残差关闭记录回写 `plan.md`；M11 各节与 r3.90–r3.95 入档（维护规则 3），本文件自此只装 M15。见 §2 T15.1 行。
- **2026-12-18 r3.98**：**T15.2 门形翻转 ✅**（ADR-017 落地）。schema `HttpFetchToolEntry` 加 `unlisted: ask|deny`（缺省 ask）+ `denied_domains`，纯函数 `http_fetch_scope_rules` 把名单投影成规则层的 allow/deny（wildcard 展 apex+suffix 两条，与 fetchable 集精确对齐）；`PermissionEngine` 每 run 派生一次并盖 `tools.yaml` provenance，**不并入** `snapshot.permissions.rules`（发布名单不变，§13-D6）；`net._authorize` 每跳先查硬名单再查免卡名单、`unlisted: deny` 保旧拒绝文案。**已知中间态**：shipped `tools.yaml` 注释仍写 deny-all、config-check 尚无 `unlisted: ask` 告警——T15.3 收口。见 §2 T15.2 行。

- **当前状态（2026-12-18，M15 进行中）**：**80 / 96 TODO 完成**。T15.1 ✅（pinning）、T15.2 ✅（门形翻转：`unlisted` 缺省 ask + `denied_domains` + 免卡合成规则，投影落权限层不外泄）。下一项 **T15.3**（`tools.yaml` 注释块重写 + `config/README.md` 口径 + config-check `unlisted: ask`×非 loopback 告警——含 T15.2 已知中间态收口）或回原序 **M12 T12.1**，由用户圈定；T10.4b（`todo_write`）仍暂缓。跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口（还要并「已连 MCP 工具」）；④ T13.2 接住「加载次数/正文每轮付费」的账（读 `run.params_json.config_version` + `dump` 的 `content_sha256`，不需要新列）。M11 的手动验收项（接真实 MCP server 核对 `/mcp/status`）随其各节入档，仍留用户。

## 2. 已完成 TODO 的实现与验证记录（M15）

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
