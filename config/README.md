# config/ —— 能力装配目录（ADR-015）

> 一句话原则：**"agent 能做什么"进 git，"agent 做了什么"进 SQLite。**
> 本目录是服务进程的唯一能力来源；进程对它**只读**（§8.7 信任边界），
> 不存在任何服务端写配置的 API、也没有能改它的应用内角色——改配置 =
> 改文件 + 代码评审 + `kill -HUP <pid>`（运维动作走 shell，见 §7）。

## 每个文件管什么

| 文件 | 管什么 | 模型（校验真源） |
|---|---|---|
| `settings.yaml` | provider（D1 只三字段+通用参数；M14 起含 `image_models`——可进图片模态的模型名单，缺省空=谁都不发图）、运行/预算限额（§8.10）、附件限额（M14/ADR-016：`attachments.max_file_bytes`/`max_per_message`/`max_images_per_message`/`staged_ttl_s`）、沙箱限额与网络档（D8）、开放注册护栏（§8.11）、权限模式集合 | `app/config/schema.py::Settings` |
| `tools.yaml` | 内置工具 enabled / 超时 / 结果字节上限（硬上限是代码常量，只能收紧） | `ToolConfig` |
| `permissions.yaml` | 默认模式、`policy.disallow_bypass` 硬约束、按模式的 preset、allow/ask/deny 规则（ADR-009） | `PermissionsConfig` |
| `hooks.yaml` | 事件 × matcher → command/python hook（ADR-010，装配随 T12） | `HookConfig` |
| `mcp.yaml` | MCP server 清单（ADR-007；生命周期/桥接/elicitation 已落地，运维文档见 `docs/mcp.md`）；工具目录只活在内存里 | `MCPConfig` |
| `plugins.yaml` | 插件 `enabled` / `trusted`（ADR-011，装配随 T12） | `PluginsConfig` |
| `skills/<slug>/SKILL.md` | 技能：frontmatter（name/description/when_to_use/allowed_tools/model/version）+ 正文按需注入（渐进披露，ADR-008）；栅栏、slug 身份、两个大小界、slug 冲突都归 `app/skills/frontmatter.py`（T9.1）。**怎么写、评审时问什么、常见错**：`docs/skills.md` | `SkillFrontmatter` |
| `agents/<name>.md` | 子代理定义：frontmatter（name/description/tools/exclude_tools/model/max_turns/permission_mode/timeout_s）+ **正文即子 run 的 system prompt**（ADR-008）。栅栏与整文件读界 64 KiB 复用技能那一份读取器（一个 `---` 只许有一个作者），身份（**文件名 = `name`**）与正文界 8 KiB 归 `app/subagents/defs.py`，扫描与缺省继承归 `app/subagents/index.py`（T10.1） | `AgentFrontmatter` |
| `plugins/<name>/` | 插件资源包（`.vanilla-plugin/plugin.json` + skills/agents/hooks/mcp） | T12.4 |

写文件前必读的三条规则：

1. **secret 只走 `${env:VAR}`**。配置文件（含 `*.local.yaml`）里出现明文
   密钥是事故不是风格问题——`make config-check` 有扫描（§8.6/T1.6）。
   未设置或设置为空的变量都会让加载失败并报出**变量名**（不回显值）。
2. **路径一律相对仓库根**，且不得越出 `config/`（`..`、绝对路径直接拒，
   T1.4 收束检查）。
3. **`*.local.yaml` 是部署侧覆盖**，不入库、仅当 `CONFIG_ALLOW_LOCAL=1`
   生效；语义是**整文档替换**（不做字段级深合并），未知目标名报错。

## 新增一个能力 = 改哪几个文件

以下清单与 `docs/plan.md` §5/§9 对齐；"reload" 一栏全部是
`make config-check` → 提交评审 → `kill -HUP <pid>`（SIGHUP 由进程重建
快照，在跑的 run 持旧快照不受影响，不变量 6）。

| 想加什么 | 改动 | 关联校验 |
|---|---|---|
| 启用某个内置工具（如 `write_file`） | `tools.yaml` 置 `enabled: true`；通常还要在 `permissions.yaml` 配它的审批规则。注意 `enabled` 只是授权——**该工具的实现未落地时它不会出现在模型可见的 catalog 里**（十个内置工具的实现与 loop 接线已在 T6.5–T6.8 落地；`config-check` 与装配两侧的 finding 同源），只会得到一条"enabled 但未实现"的 warning | T6.1（注册表 + 钳制 + namespace 冲突）、T6.5–T6.8（实现与接线）、T7.x（引擎） |
| 一条新权限规则 | 只在 `permissions.yaml` 加——运行时永远写不了这里，**产品也不提供改权限的用户面**（用户只有 once/session/拒绝，没有永久档，也没有“照着改一下”这类指向）。运维要查“哪条规则拦了哪次调用”，读 `tool_call` 行的 `rule_source`（`file:line`）/`permission_effect`/`grant_scope` 三列或诊断 CLI——**这个出处指针不给用户看**（§13-D6、T7.6）。反过来 `note` 是对外文案：会被回灌进模型并显示在审批卡上，内部信息（主机名、事故号）请写 YAML 注释而不是 note。 | T7.1 grammar、T7.3 溯源、T7.4 grant、T7.6 受众 |
| 一个新技能 | 新建 `skills/<slug>/SKILL.md`（可选同目录的 `references/…`），改完 `make config-check` 再 `kill -HUP <pid>` 才生效。**目录名 = slug = frontmatter 的 `name`**；正文 ≤16 KiB（超了拆成附属文件）、整文件读界 64 KiB、一个 slug 只能有一份文档；`allowed_tools`/`model` 的成员资格**在装配期校验**（T9.4）：越界 = boot 拒启动、reload 保留旧快照（与坏 YAML 同一扇门；插件贡献的技能同判，出口是 `plugins.yaml` 的 `enabled`），而被**不带 principal** 的 deny 规则整工具拦下只报 warning（服务照起）。**`allowed_tools` 是声明不是授权**：运行时能不能用某个工具只由 `permissions.yaml` 的规则与模式决定，权限引擎看不见技能。自检：`make config-check` 的摘要报 `N skill(s)`，`python -m app.config dump` 每条带出处（`operator` / `plugin:<name>`）与 `content_sha256`。**怎么写、评审清单、常见错**（含「附属文件能被读、不能在容器里执行」）一律见 `docs/skills.md` | T9.1（语法/身份/界/冲突）、T9.2（进快照）、T9.3（`skill_load`）、T9.4（引用完整性）、T9.5（`docs/skills.md`） |
| 一个新子代理 | 新建 `agents/<name>.md`（文件名 = frontmatter 的 `name`，正文非空且 ≤8 KiB——正文是子 run 每一轮都要付的系统 prompt，不是只付一次的技能正文）。**装配期校验**（T10.1，与技能同一扇门）：`tools` 引用的工具必须在本代际启用、`exclude_tools` 至少要名字存在（两者严格度不同是有意的：白名单是声明、黑名单是护栏），`model` ∈ `provider.allowed_models`，`permission_mode` ∈ `settings.permissions.allowed_modes` 且不被 `policy.disallow_bypass` 拦下，`max_turns`/`timeout_s` ≤ `settings.limits`（子 run 就是一个 run，没有例外档）。越界 = boot 拒启动、reload 保留旧快照；省略的字段继承本代际的值。自检：`make config-check` 摘要报 `N agent(s)`，`python -m app.config dump` 每条带 `origin` 与 `content_sha256` | T10.1（进快照 + 引用完整性）、T10.2 已落地（`task` 派生子 run：正文即子的 system prompt、`tools` 省略=继承父面并去掉 `task`、`max_turns`/`timeout_s` 就是子的预算；深度与并发上限是代码常量，`app/agent/spawn.py` 的 `MAX_SPAWN_DEPTH`=2 / `MAX_CHILDREN_PER_RUN`=4）、T10.3 已落地（子的事件带 `source_run_id` 汇入父 run 那条 SSE 流，父为委托另写 `subagent.started/finished` 两帧；子的权限请求会弹给同一用户，但其审批卡**只有 once 档**——为一次委托点"记住"会放宽父 run 与该会话之后的每个 run；子的 mode 取**线程当前生效档**，故本文件里声明的 `permission_mode` 是起始姿态而不是地板，地板仍是 `allowed_modes`/`policy.disallow_bypass`/plan 的 write-exec 拒绝；父被取消会传到子，进程重启则子树随根回收，子的 parked 等待不会变成第二次开机后仍在等的问题） |
| 一个 MCP server | `mcp.yaml` 加条目（stdio：`command`+`args`+`env`；http：`url`+`headers`），secret 一律 `${env:VAR}`；名字进 `mcp__<server>__<tool>` 命名空间（重名跨源报 error）。**装配期校验**（T11.1，与坏 YAML 同一扇门）：argv 里 `..` 段与 `~` 一律拒绝，`./` 前缀及 command 的相对路径必须落在 `config/` 内；绝对路径属宿主事实，走 `${env:}` 或 `mcp.local.yaml`。`requires_approval`（缺省 true）是运维批的钥匙：true 时该 server 的**每个工具都先问人**，false 时也只有自称 `readOnlyHint` 的工具自动放行（destructiveHint 处处问）。改完 `make config-check` + `kill -HUP` 生效；连接状态看 `GET /mcp/status`（脱敏）。**接入清单、信任边界与排障表**见 `docs/mcp.md` | T11.1（路径口径）、T11.2（生命周期）、T11.3（桥接与权限矩阵）、T11.4（elicitation）、T11.5（status + 文档） |
| 一个 hook | `hooks.yaml` 加条目；command target 必须是本目录内、非 world-writable 的脚本（§8.7）；python callable 仅 trusted 插件 | T12.1–T12.3、T1.7 |
| 一个插件 | 放入 `plugins/<name>/`，在 `plugins.yaml` 声明 enabled/trusted；资源同名冲突跨源报 error（T1.4） | T12.4–T12.6 |
| 放宽松箱网络（D8） | `settings.yaml` `sandbox.network_mode` 改 `internal`/`per_user_bridge`——每一次开网络都要有记录地评审（§8.4 内网可达代价） | T6.4 三条硬断言 |
| 给某个模型开图片模态（M14） | `settings.yaml` `provider.image_models` 加模型名（必须已在 `allowed_models`∪{`model_name`} 内，越界 config-check 报 error）+ reload。名单外/空名单 ⇒ 图片附件全文本降级（`<file path=…/>` + 清点段标 `skipped_model_not_vision`），模型仍可用文件工具读原件。每回合注入张数由 `attachments.max_images_per_message`（缺省 3，按上传先后）封顶；上传限额与 staged 清理周期在 `attachments.*`（ADR-016） | T14.1 装配校验、T14.7 渲染规则；e2e：`tests/unit/test_api_attachments_e2e.py` |
| 沙箱镜像加依赖 | 改 `sandbox/image/Dockerfile` + `make sandbox-build`（运行期无网，装不了包，T6.3） | T6.3、T13.7③ |

## permissions.yaml 规则语法（T7.1；校验真源 `app/permissions/rules.py`）

效果**优先**裁决：`deny > ask > allow`——特异性、书写顺序、来源文件都不参与，
一条宽松的 deny 压过任意精确的 allow（ADR-009）。

```text
pattern   := name | name "(" principal ")"
name      := 精确工具名 | "mcp__*" | "mcp__<server>__*"
principal := 精确串 | "前缀*" | "*后缀"     # 至多一个 *，且只能锚在一端
```

- 工具名与 principal 都是**大小写敏感的精确字符串**；`*` 只是
  startswith/endswith，不是正则，也没有转义字符。
- 名字段的 `*` 只允许 MCP 命名空间两形态；`bash*` 被拒——普通名前缀会
  静默延伸到未来新增的工具，授权面不许自己长大。
- `git *` 里的空格是前缀的一部分（匹配 `git status`，不匹配 `gitstatus`
  或光秃的 `git`）；想指目录却写 `secrets*` 会过匹配 `secretsaurus`——
  边界要拼出来：`secrets/*`。
- 裸 `*`（名字段或 principal）不合法：规则至少要锚定一个工具名或一段
  非空字面量。"什么都放行"是 bypass 模式的职责（受 `policy.disallow_bypass`
  闸门），不该由一个笔误得到。
- **复合目标**：bash 命令用 `bashlex` 解析成 AST，每个简单命令一个候选
  （`app/permissions/rules.py::extract_commands`）——链（`;`/`&&`/`||`/`|`/
  换行）、子 shell、循环体、函数体、以及 `$(...)`/反引号/`<(...)` 里的内层
  命令都会被挖出来；引号与注释不再误拆（`echo "a; b"` 是一个候选，
  `ls # ; rm -rf /` 只有 `ls`）。bashlex 拒解的合法 bash（`$(( ))`、`[[ ]]`
  等）回退到旧的朴素操作符拆分。`move_file` 的 src/dst 两侧都是目标。
  deny/ask 任一候选命中即生效（`echo hi; rm -rf /`、`ls $(rm -rf /)` 都逃不掉
  `deny bash(rm -rf *)`）；allow 必须全部候选命中（`allow bash(git *)` 不会
  放行 `git log && rm -rf /`）。
- **语法错误 = 装载失败**：坏规则的整份文件让启动与 `make config-check`
  直接拒绝——typo 的 deny 不能"生效但什么都不拦"。名字/server 是否指向
  真实工具/已注册 server（引用完整性）另在 `make config-check` 校验。
- `http_fetch` 的 principal 是**规范化后的小写主机名**（不含路径/端口）。
  注意手写规则与 `tools.yaml` 的 `http_fetch.allowed_domains`（免卡名单，ADR-017）
  域名语法有一处刻意不同：规则后缀 `*.example.com` **不含**裸 apex（`example.com`
  不匹配），而免卡名单的 `*.` 前缀含 apex（T6.7 定稿）。手写规则要连裸域一起处置
  得写两条；免卡名单不用——引擎的投影（`http_fetch_scope_rules`）会自动补 apex。

出厂三条规则各示范一种效果：`deny bash(rm -rf *)`、`ask bash(git *)`、
`allow read_file`（无 principal = 整个工具）。

### 只读 bash 命令白名单（`permissions.yaml` 第二段）

出厂还有一段**只读 bash 命令白名单**：对每条命令写两条 allow 规则——
`bash(cmd *)`（带参）和裸 `cmd` 对应的 `bash(cmd)`（零参）。空格是前缀的
一部分，`bash(ls *)` 匹配 `ls -a` 却不匹配光秃的 `ls`，所以一条命令要两条
才盖全"有参无参"；这也是语法拒绝模糊词边界、宁可让作者写两行的直接后果
（见上）。名单里的命令有个共同前提：**常规参数下既不写文件、也不把参数当
命令执行**。

拆分是 bashlex AST（见上"复合目标"），所以 `$()`、反引号、子 shell、循环体
里的内层命令**都会成为独立候选**——`ls $(rm -rf /)` 会因内层 `rm -rf /` 命中
`deny bash(rm -rf *)` 而被拦（deny 任一候选即生效）。白名单不需要、也不该
"自己看得见嵌套"，那是匹配器的事。

准入判断（要放行一条命令前先过这三问）：

1. **它会不会因为某个参数写盘或执行别的程序？** 会就不进名单，留给
   default 模式的 ask。典型反例：`find`（`-exec`/`-delete`）、`sed -i`、
   `awk`（`system()` / `print > file`）、`xargs`（`xargs rm`）、`env`
   （`env rm ...`）、解释器的 `-c`/`-e`（`sh -c` / `python -c` / `perl -e`）、
   `tee`、`tar`/`zip` 的写向。这些命令的"参数即程序/路径"藏在**一个字符串
   实参**里，bashlex 也只会把它当一个 word、不会拆成命令——所以旁路靠
   "根本不 allow 这个命令"挡，不靠规则写得细。
2. **它是纯输出还是读文件？** `echo`/`printf` 不读任何文件，它们唯一"绕过
   ask"的实际用途是 `echo payload > 某文件`（写）——零读价值，故**不进名单**。
   `cat`/`grep`/`sort` 等至少本质是读，重定向写只是附带的沙箱内落盘。
3. **allow 是"单条规则盖全所有候选"（per-rule 语义）**：deny/ask 任一候选
   命中即生效，而每条 allow 规则要**独立**命中全部候选——于是跨命令的复合
   调用实际上无法被单命令白名单放行：`cat a | grep b` 时 `bash(cat *)` 嫌
   `grep b` 不匹配、`bash(grep *)` 嫌 `cat a` 不匹配，两条都不成立，落回
   ask（哪怕两段都在名单里）。真正会被白名单放行的复合形态只有"同前缀"
   （`ls a; ls b`）与"纯同命令管道"。这不是 bug：跨规则拼覆盖意味着 allow
   的授权面由多条规则**合体**决定，一行 pattern 读不出全部放行范围，与
   "规则可评审"（ADR-015）冲突。要改这个语义（并集覆盖）是引擎级决策，
   另立里程碑议。

**已知残余风险（有意的取舍，不是 typo）**：AST 拆分修掉了旧的"引号内误拆"
（`echo "a; b"` 现是一个候选，正常 allow），也逮住了 `$()` 里的危险命令，但
还剩三条关不掉的：

- **重定向黏在候选上**：`cat x > f` 是**一个**候选 `cat x > f`，`bash(cat *)`
  命中即 allow——而这是一次写。语法只有一个锚定星、表达不了"参数里不含
  `>`"，且 deny 侧写 `bash(* > /*)` 是中间星（语法拒绝）。所以名单每条命令
  都自带"可被重定向写到沙箱内路径"的余量。可接受因为**沙箱是执行边界**
  （容器内落盘不改宿主、随容器回收，`docs/sandbox.md`），且正因此名单不纳
  `echo`/`printf`（见准入第 2 问）。
- **`${...}` 内部 bashlex 不解析**：`grep "p${x:-$(rm -rf /)}" .` 是**一个**
  候选、内层 `rm` 不可见，`deny bash(rm -rf *)` 够不着，外层 allow 会放行。
  这是真·fail-open，但需要引号套参数展开的畸形写法，模型极少产出，且同样
  由沙箱封顶。彻底关掉要手写 shell parser（它得就是个 shell）——非目标。
- **bashlex 拒解的合法 bash** 回退朴素拆分（`$(( ))` 算术、`[[ ]]` 测试）：
  回退路径上 `$()` 不再被拆（朴素看不见替换），allow 可能命中一整段含 payload
  的单候选。fail-closed 方向仍是多弹卡（复合形态少能被单规则盖全）。

要收紧到"重定向/参数展开级精准"需另立里程碑（扩语法或换更强的候选生成），
不是往这张表里加 deny 配对——deny 同样是锚定前缀，`sed -i` 换个写法就绕过，
那是**假闸**（看着拦了、其实没拦）。

### 四个模式的行为表（T7.2；合成逻辑 `app/permissions/modes.py`）

一次调用的裁决顺序：**policy 闸 → 规则（operator ∪ 本 mode 的 `mode_presets`，
一次扁平并集、operator 在前）→ plan 地板 → bypass 降级 → 属性表**。

| mode | 无规则命中时 | 与规则的关系 |
|---|---|---|
| `default` | `read_only` → allow；其余 → ask | 规则照常合成 |
| `plan` | 副作用 kind（`write`/`exec`/`network`）→ **无条件 deny**（地板）；只读 → allow；meta/interactive（`todo_write`/`ask_user` 这类不动 workspace 的）→ allow；`task`（agent）→ deny（**T10.2 起这条真的会触发**：plan 不委托——「做计划」正是不该外包给子代理的那件事；而子 run 读的是同一张会话 mode 表，所以切进 plan 之后派生也拿不到写权限） | 地板压过 allow 规则——"强制"的字面义；deny/ask 规则对读工具仍生效 |
| `acceptEdits` | 编辑（`kind=write` 且非 destructive，即 `write_file`/`edit_file`）→ allow；删除/移动/bash/网络 → ask | operator 显式 ask 规则 > 模式预批（规则是更近的操作员意见） |
| `bypass` | allow（"allow without asking"） | **deny 规则仍硬**——deny 是操作员的"永不"，不是审批建议；ask 规则降级为 allow |

- `policy.disallow_bypass: true` 时 bypass 请求在**三处**各有一道闸：
  snapshot 跨文件校验（`allowed_modes` 含 bypass 直接拒启动）、thread/def 的
  `allowed_modes` 成员检查、以及引擎自己的最后一道（`ModePolicyError`）。
- `mode_presets[<mode>]` 是**给该 mode 追加的规则**（与 operator 规则并集裁决，
  不是替换），审计标签形如 `config/permissions.yaml:mode_presets[plan]#0`。
- 已知两处"比 prompt 严/松"的成文读法：plan 连 `bash(ls)` 也 deny（地板看
  kind 不看命令内容，从严是特性）；acceptEdits 的"pre-approved"只描述无规则
  缺省（见上表）。

## plan 模式的运行时出口（T8.4）

`plan` 自 T8.4 起不是死门：两个元工具（`app/tools/builtin/plan.py`）负责进出，
**且它们的效力与配置文件无关**——不改本目录、不触发 reload、不写任何规则：

| 方向 | 谁批准 | 落地 |
|---|---|---|
| 进 `plan`（`enter_plan_mode`） | **不需要人**（只能变严：写/执行/网络从"问你"变"直接拒"） | 立刻生效，无 `interrupt` 行；痕迹是 `tool_call` 行（`args_json` 里的 reason）+ 一条 `audit_log.thread_mode` |
| 出 `plan`（`exit_plan_mode`） | **必须等人**：`type=plan_approval` 的卡带整篇 plan | 用户在卡上**挑目标 mode**（候选集由服务端算：`allowed_modes` ∩ `{default, acceptEdits}`；`bypass` 与 `plan` 永不入候选），批准后引擎与系统提示词同时改口 |

- **生效 mode 住进程内存**（`app/permissions/thread_modes.py`，key 含快照代次）：`thread`
  表那一列永不被运行时改写。因此 **重启或 `kill -HUP` 就是第三个出口**——会话回到它建时
  的 mode。方向上：丢一个"出 plan"的批准会**变严**（安全），丢一个"进 plan"的切换会**变松**
  但仍在 `allowed_modes` 内、每次副作用照旧 ask。用户侧看见真值的地方是
  `GET /threads/{id}` 的 `effective_permission_mode`（与 `permission_mode` 不等 = 被切过）。
- **别给这两个工具写 `ask`/`deny` 规则**（`make config-check` 会报 warning）。规则层排在
  `read_only` 属性表与 plan 地板**之前**，所以：`deny exit_plan_mode` 会让会话**除了重启没有
  任何出口**（产品里没得点、也没得改配置）；`ask exit_plan_mode` 则一次决定弹两张卡
  （权限卡 + plan 卡），正是 `read_only` 本该避免的事。真要"这个部署永不离开 plan"，
  正确写法是把 `plan` 之外的档从 `allowed_modes` 里拿掉（候选集空 ⇒ 工具直接回状态、不弹卡），
  而不是加一条 deny。

## 信任边界（§8.7，重要）

`config/` 的写权限 == agent 能力授权。因此：

- 启动与 reload 会检查本目录及其全部内容：任何条目 **world-writable** 或
  **属主等于服务账号** 都直接拒绝启动（属主意味着随时可改权限，mode 位
  救不了）。部署形态：只读挂载，或属主为另一个账号。
- **开发机请显式带 `CONFIG_ALLOW_LOCAL=1` 启动**。此时上述发现全部降级为
  `DEV MODE` 醒目告警——这是唯一的 dev 逃生阀，不存在
  `CONFIG_TRUST_ON_STARTUP` 之类的第二个跳过开关。
- `make config-check` 会把这些发现聚合成一条 warning（审计不拦门，执法在
  启动路径），部署前把它读一遍。
- command hook 脚本额外要求：存在、可执行、非 world-writable、路径不含
  shell 元字符（argv 直传不经 shell，写出元字符本身就是事故信号）。

## 自检

```bash
make config-check   # 校验 + 明文密钥扫描 + 引用完整性（T1.6 起为硬门槛）
make lint           # 代码与静态门（含 config-check）
```

改完没生效的排查顺序：`kill -HUP` 是否发给 service 进程 → 日志里的 reload
结果 → `python -m app.config dump`（T1.8）看 version 与各来源 sha256；
run 表里的 `config_version` 能回答"那一轮用的哪套能力"。

## 当前快照的缺省姿态（本目录实际值，别被"以后再说"骗了）

- `sandbox.network_mode: none`（D8）：容器运行期零网络；
- `registration.open: true`：公网监听时 config-check 会报 error（§8.11），
  部署者必须显式处置；
- 写类工具（`write_file`/`edit_file`/`delete_file`/`move_file`）**开着**，而"开着"不等于"随便写"：
  能不能真落盘由下一层的模式与规则决定——`default` 对每个非 `read_only` 工具问一遍，
  `acceptEdits` 只预批编辑（`write_file`/`edit_file`）而 `delete`/`move` 仍问，`plan` 全部拒绝，
  `bypass` 被 `policy.disallow_bypass` 关死。界线在 `app/permissions/modes.py` 与工具自身的
  `read_only`/`destructive` 标记，不在本文件的 `enabled` 位上（把它关掉是运维动作，
  代价由 `test_shipped_config.py` 的评审集钉住：变更必须出现在有人读的 diff 里）；
- 十五个内置工具已接入 loop（T6.8 的十个 + T8.3 的 `ask_user` + T8.4 的
  `enter_plan_mode`/`exit_plan_mode` + T9.3 的 `skill_load` + T10.2 的 `task`），模型可见的
  catalog 由 `enabled` 位决定；剩下一个尚未实现的元工具（`todo_write`）在这里写着
  `enabled: false`，且 **schema 缺省也是 disabled**（`app.config.schema._unimplemented_entry`）——
  带 `enabled: true` 会让 `config-check` 干净、`/capabilities` 承诺一个模型
  永远调不到的工具；实现落地的那个里程碑把对应行翻回来（T8.3 与 T8.4 都是这么做的，
  `test_config_schema.py` 钉住"默认关闭的名字 == 没有 handler 的名字"两侧一致）；
  **注意 plan 模式与这两个工具是一套东西**：`settings.yaml` 的 `allowed_modes` 含 `plan`
  而这里把工具关掉，等于给每个 plan 会话上一把只有重启才能开的锁；
- `ask_user`、`exit_plan_mode` 与 `task` 是 **self-bounded** 工具（`app/tools/base.py` 的
  `ToolSpec.self_bounded`）：前两个的执行就是等人，截止由 `interrupt.timeout_at` 决定；
  `task` 的执行是**跑一条子 run**，截止 = `config/agents/<name>.md` 的 `timeout_s` 再对父 run 的
  剩余墙钟取 min（`app/agent/spawn.py`），因为那个数在 `tools.yaml` 里表达不出来。三者都不套
  `timeout_s`；在这里为它们写一个不会界住那次等待，registry 会报一条 warning——两个钟赛跑的
  坏处见 plan.md §9 T8.3/T8.4
  （`enter_plan_mode` 不在此列：变严的方向不等人，它仍受普通执行预算约束）；
- **权限引擎已接线（T7.3）且审批通道已开（T8.2）**：每条 run 的 dispatcher 带一个由本
  快照 + 线程模式构造的 `PermissionEngine`，`config/permissions.yaml` 的规则**真的在拦**
  （不再只是 catalog 授权）。被拒调用的 `tool_call.rule_source` 是 loader 打的
  `file:line`，审计里能直接指到本文件那一行。default 模式下 `bash` 命中属性表的 ask，
  而 ask 自 T8.2 起**不再终局拒绝**：调用停在 `tool_call.pending`（`started_at` 仍 NULL，
  即 handler 一次都没跑），run 行转 `awaiting_input`，一条 `interrupt` 行带着本文件那条
  规则的 `pattern` 与 `note` 等用户回答（默认 1800s，超时落 `expired`）；`permission_effect`
  始终记 `ask`，与规则 `deny` 分列——"为审批被拦下"与"被规则禁止"是两个可查的事实。
  **运维后果**：出厂配置下 `bash`/`http_fetch` 的每次调用都会挂起等审批（`http_fetch`
  免卡名单为空 ⇒ 每个站点都算"未列"，除非该 host 进了 `tools.yaml` 的 `allowed_domains`
  或本文件的 `http_fetch(<host>)` allow 规则，见下面 ADR-017 那条），没有用户在前端
  点确认时该 thread 就停在那里；要让某类命令不烦人，改的是本文件的规则（allow/deny）
  或工具的免卡名单，不是运行时——运行时能给的只有 once/session；
- **`ask_user` 的提问通道已开（T8.3）**：它 `read_only: true`、kind=`interactive`，
  因此属性表直接 allow（见上面的 mode 表）——**问题之上不会再叠一层审批**，否则一次
  决策要弹两个卡。它落的是同一条 `interrupt` 通道，只是 `type='question'`、
  `prompt_json` 是模型自己写的 1-4 问（选项/`multiSelect`），而
  `tool_call` 行此刻是 `running` 而不是 `pending`（等人与其执行是同一件事）；
  答案经 `POST /interrupts/{iid}/resolve` 回灌成那次调用的 tool result，
  **选项 label 由本行 prompt 校验**（客户端不能凭空造一个 label），且答案没有
  `scope`——问一句不记住任何东西；
- 沙箱容器不存在时（`SANDBOX_MODE=off`，或 `auto` 下探测失败）只读工具
  `glob`/`grep`（read_only）先过闸（直通）再逐次回答 `sandbox_unavailable`——
  这是 fail-closed 的降级：少的是能力，不是保证（`docs/sandbox.md` 第 5 节）；
  `bash` 则更早——被上面的权限闸**停在 handler 之前等审批**，批准后才会撞到缺容器这件事
  （所以批准一条 `bash` 得到的答案是 `sandbox_unavailable` 而不是结果，这是接线状态而非闸的失效）；
- `http_fetch` 的门形是 ADR-017（T15.2）的"**默认询问 + 名单免卡**"：`allowed_domains`
  是**免卡名单**（命中直发、不弹卡），不是可达集；空名单不再等于全拒绝——它只是
  "没有站点免卡"，每个站都要走一次审批卡。真正封顶的是 `unlisted`（缺省 ask=每次问人、
  批后可 session 记住同 host；设 deny 才复刻旧的名单外结构性拒绝）、`denied_domains`
  硬拒名单（压过一切含 bypass），以及 handler 每跳的 SSRF 地址闸 + T15.1 连接钉连（不可
  路由地址即使被写进免卡名单也拒，且连接不会再解析第二次）。`make config-check` 在
  `unlisted: ask`×非 loopback 监听时报 warning（卡片成了唯一闸）。它是 host 侧工具，这份
  名单与容器网络档互不覆盖——"名单存在"不等于"出网受控"（不对称的成文与取证见
  `docs/sandbox.md` 第 6 节）；
- `policy.disallow_bypass: true` 且 `allowed_modes` 不含 bypass——引擎里
  bypass×disallow 是 `ModePolicyError`（第三道运行时闸，前两道是快照校验与
  `allowed_modes` 成员检查）。
