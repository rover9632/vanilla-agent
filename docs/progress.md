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
- **2026-12-18 r3.99**：**T15.3 配置面/门/文档 ✅**（收掉 T15.2 的已知中间态）。`check.py` 新 `_fetch_egress_issues`（§8.11 listen gate 姊妹门，warning：`unlisted: ask`×非 loopback；deny 档/工具关/loopback/未声明四态各自消音，不猜、不为同一缺失重复报）；`config/tools.yaml` http_fetch 注释重写为免卡/unlisted/denied/钉连四段；`config/README.md` 两条 posture 行 + 规则语法注改口；`docs/sandbox.md` **第 6 节**（计划原写 §7，实际不对称节是 §6）整段重写为 ADR-017 门形：控制点 6→8 条、rebinding 残差段改记"已关闭（T15.1）"、加"可见性闸"条。§8.5 不变量行与 §12 风险表的同步按计划留 T15.4。见 §2 T15.3 行。
- **2026-12-18 r3.100**：**T15.4 收口 ✅ —— M15 收官**。文档同步九处：plan §8.4③/§8.5⑤/§5 tools 注/§12 两行，architecture 配置表/威胁模型/injection 条，skills.md 评审清单第 6 条，`net.py` 头部段与 `builtin/__init__.py` 注释（顺带修掉两处把不对称节写成 §7 的误指，实为 §6）。两态漂移探针通过（deny 档全仓绿+公网告警消音；ask+名单四套绿；装载器对 YAML alias 笔误的报错路径同时被实证）。**手动验收项留用户**（真 provider 环境走 fetch 全链：免卡/弹卡+session/denied 批不动）。见 §2 T15.4 行。

- **当前状态（2026-12-18，M15 收官）**：**82 / 96 TODO 完成**。M15 四片全部落地（T15.1 pinning、T15.2 门形翻转、T15.3 配置面/告警/文档、T15.4 收口同步 ✅）。**手动验收项留用户**：真实环境跑 fetch 全链（在册免卡 / 未列弹卡+session 记住 / denied 批不动）。下一项由用户圈定：按原序 **M12 T12.1**（hooks 执行面），开 M12 时按维护规则 3 把本文件 M15 各节移入 `progress-history.md`；T10.4b（`todo_write`）仍暂缓。跨里程碑欠账仍在册：② 信任区界线（enabled 但未 `trusted` 的插件正文落在指令区）；③ T12.5 的 `enabled_tool_names` 扩展与文案改口（还要并「已连 MCP 工具」）；④ T13.2 接住「加载次数/正文每轮付费」的账（读 `run.params_json.config_version` + `dump` 的 `content_sha256`，不需要新列）。M11 的手动验收项（接真实 MCP server 核对 `/mcp/status`）随其各节入档，仍留用户。

## 2. 已完成 TODO 的实现与验证记录（M15）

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
