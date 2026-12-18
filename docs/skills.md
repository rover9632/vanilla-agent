# 技能（skills）——作者视角

> 面向**写 `config/skills/<slug>/SKILL.md` 的人**。"改哪个文件、跟着还要改哪里"的运维口径在
> `config/README.md`（那里也留了一行指向本文）；实现与不变量在 `docs/architecture.md` §6.4 与
> §8。本文只回答三个问题：**怎么写**、**评审时问什么**、**为什么会踩这些坑**。
>
> 出厂的三个示例（`config/skills/`）就是本文的对照物：`summarize-file`、`repo-map`、
> `code-review`。它们随仓库一起装配、随 `make config-check` 一起被校验，所以本文写的规则
> 对它们是当场成立的，不是设想。

## 1. 技能是什么，不是什么

一条**被评审过的规程**：正文写"这件事按什么顺序做、边界在哪"，模型在需要时自己去取。
渐进披露（progressive disclosure，ADR-008）是它存在的唯一理由：

| 阶段 | 进 prompt 的内容 | 成本 |
|---|---|---|
| 每次请求 | 索引一行：`- <slug>: <description> — use when: <when_to_use>` | 每条技能一行，有界 |
| 模型决定用 | `skill_load(slug)` 返回**正文 + 附属文件清单** | 一次工具调用的字节 |
| 模型要细则 | `skill_load(slug, resource="references/x.md")` 返回那一个文件 | 每个文件一次 |

所以：

- **技能不是插件**：它不能带代码，不能在容器里执行任何东西，注册不了工具或 hook
  （那些是 `config/plugins/<name>/` + `plugins.yaml` 的 `trusted` 门，ADR-011）。
- **技能不是权限**：`allowed_tools` 是一段**说明文本**，运行时谁都不照它办事（见第 3 节）。
- **技能不是知识库**：正文进入模型时按**指令**对待（第 6 节），所以一段"关于本项目的介绍"
  放在这里等于给模型下了一道命令——那种内容该放 workspace 里让模型去读（它会被当作数据包裹）。

写之前先问一句：**这件事需不需要一个规程，还是需要一句提示、一个工具、或一份数据？**
三者分别是 persona（代码常量）、`tools.yaml`、workspace 文件。

## 2. 一份 `SKILL.md` 的形状

```
config/skills/<slug>/
├── SKILL.md                  # 栅栏 + frontmatter + 正文
└── references/<...>.md       # 可选：细则、清单、模板、术语表；深度 ≤4、一次最多列 100 项
```

frontmatter 只认六个字段（未知字段直接报错，`app/config/schema.py::SkillFrontmatter`）：

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | ✅ | 必须等于**目录名**，且是合法 slug |
| `description` | ✅ | 索引行上那句话；模型据此决定要不要 load 你 |
| `when_to_use` | — | 触发条件，写给模型看的"什么时候用我"。省略 = 少一句判据 |
| `allowed_tools` | — | 这条规程**声称**要用到的工具（不是授权，也不是限流） |
| `model` | — | 建议模型；必须 ∈ `provider.allowed_models`，否则拒启动 |
| `version` | — | 自由字符串，随正文出现在 `skill_load` 的头行里 |

四条硬规则（判据在 `app/skills/frontmatter.py`，装配期由 `scan_skill_index` 执行）：

1. **目录名就是地址**：`<slug>` 必须是合法 slug 且等于 `name`。写错任一处，config-check
   指名是哪一处错了；判序是先目录名再 `name`，所以 `My_Skill/` 报的是"文件夹名不合法"，
   不是"字段格式错"。
2. **正文 ≤16 KiB**（`MAX_SKILL_BODY_BYTES`），**整文件读界 64 KiB**
   （`MAX_RESOURCE_FILE_BYTES`）。16 KiB 不是风格建议：`skill_load` 的一次结果必须**完整地**
   进模型（界值按出厂 `max_result_bytes` 反推，保证一个合法技能永不会被截断成 artifact）。
3. **一个 slug 只有一份文档**：`config/skills/` 与各 enabled 插件的 `skills/` 合并后同名即
   error，并报第二个声明者并指名第一份。
4. **坏的 `SKILL.md` 会让服务起不来**：以上任何一条不过 ⇒ 这一代快照不存在（boot 拒绝、
   reload 保留旧快照且不消耗版本号）。"跳过那一条"的替代方案会让能力面静默变小，这里不接受。

## 3. `allowed_tools`：写它为了什么，不为它算什么

**它做的事**：给评审者一句"这条规程只需要这些能力"，给模型一句提示
（`skill_load` 的头行写的是 *it **asks** for these tools*，措辞是有意的），给
config-check 一个可校验的断言。

**它不做的事**：

- **不授权**：运行时能不能调用某个工具，由权限引擎按 `permissions.yaml` 的规则 + 模式决定
  （§8.5）。`app/permissions/**` 根本看不见技能——一条 AST 守卫禁掉 `app.skills` 的 import、
  `.skills` 的属性读取、甚至 `allowed_tools` 这个字面量，另有一组用例把"更宽的声明"喂进真
  引擎，断言裁决逐字段不变。
- **不限流**：声明 `[read_file]` 的技能照样能请求 `bash`；能不能过是规则说了算。
- **不是清单的真相源**：用户/客户端看到的可用能力是 `GET /capabilities`（工具面 + 技能索引），
  它读的是快照，不是你的 frontmatter。

**它会被校验**（T9.4，判据在 `app/config/refs.py`，由 `ConfigSnapshot.validate()` 在装配期跑）：

| 情况 | 结果 |
|---|---|
| 声明的工具 `enabled: false`（`tools.yaml` 关着，或本 build 还没实现） | **error** ⇒ 拒启动 |
| 引用的 `mcp__<server>__<tool>` 里那个 server 没注册 | **error** ⇒ 拒启动 |
| server 注册了但 `enabled: false` | **warning**（工具在运行时不可能存在） |
| 名字根本不是内置工具也不是 `mcp__…` 形状 | **error** ⇒ 拒启动 |
| 声明的工具被某条**不带 principal** 的 deny 规则整工具拦下（`deny grep`、`deny mcp__fs__*`） | **warning**：这条规程按原样走不通，但服务照起——两个已评审文件在打架，规则赢 |
| 声明里带 principal 约束的规则命中（`deny bash(rm -rf *)`） | 不报——它拦的是命令，不是工具 |

`model` 同扇门：不在 `provider.allowed_models` 里 ⇒ error ⇒ 拒启动。

**所以怎么写**：`allowed_tools` 要写**够用且尽量窄**的集合，并且**写完就 `make config-check`**。
省略它（= 继承本代启用集）通常比写错它更好，但一个显式的窄集合是有价值的文档——它让评审者
一眼看出这条规程打算做什么、不打算做什么。

## 4. 工具分两层：写步骤前必须知道的那件事

| 层 | 工具 | 没有沙箱时 |
|---|---|---|
| **host 侧** | `read_file`、`list_dir`（以及写类 `write_file`/`edit_file`/`delete_file`/`move_file`）、`http_fetch`、`ask_user` | 照常工作 |
| **容器内** | `bash`、`glob`、`grep` | 返回一句**可读的拒绝**，不会偷偷退回宿主进程里跑 |

后果对技能作者是直接的：

- 一条把步骤全押在 `grep`/`bash` 上的规程，在 `sandbox_mode: off` 或容器起不来时**整条走不通**。
  好的写法是给一条 host 侧的退化路径（`repo-map` 干脆只用 `list_dir`/`read_file`，
  所以它不依赖容器），并明说"同一被拒的调用不要重试第二次"。
- **附属文件能被读，不能在容器里执行**。`skill_load` 的 `resource` 读的是 `config/` 下的字节
  （realpath 包含性检查，符号链接不跟随，越界一律拒），但沙箱只 bind mount workspace，
  `config/` 不在容器视野里（§8.4）。所以"跑一个 `scripts/foo.py`"式的技能在这里是**兑现不了的
  承诺**：要么把步骤写成模型能用现有工具完成的形式，要么由部署另外挂载那份资源（并在
  `docs/sandbox.md` 那条契约里说清）。
- **二进制读不了**：`skill_load` 的附属读拒二进制与超界文件。别写"用这个技能读 PDF"却又没有
  一个能产出文本的工具链（出厂镜像里有什么，看 `docs/sandbox.md` 第 2 节的工具链清单——那是
  唯一真相源，别在技能里假设镜像里有）。

## 5. 怎么写正文

正文是给模型看的操作规程，不是给人看的文档。四条判据：

1. **`description` 与 `when_to_use` 是唯一的入选依据**：模型在 load 之前只看得到这两句。
   写"做什么 + 什么时候别用它"（`repo-map` 的那句就明确把"总结单个文件"推给
   `summarize-file`）。相邻技能之间的职责重叠，是索引段最容易出的错。
2. **步骤可执行、有顺序、有产出形状**：每步说清用哪个工具、取到什么才继续。最后一步给出
   **输出的结构**（几段、每段几行），否则同一份规程两次跑出两种形状。
3. **写边界，而不只写正确路径**：读不到、基线不存在、被审批拦下、超出范围时怎么办。
   模型的失败模式通常是"把没看到的讲成没有的"——正文里明确"说读不完就说读不完"。
4. **16 KiB 的拆法**：主干留在正文，**判据/清单/模板/术语**拆进 `references/`，并在正文里
   写出**调用式样**（`skill_load(slug="code-review", resource="references/checklist.md")`）。
   `code-review` 就是这个形状：正文只有五步，四轮清单与发现字段各自一份附属文件。
   拆分的判据不是"长了就切"，而是"模型每次都要吗"——不需要每次都读的，就该按需取。

顺带两条会写进 prompt 的细节：正文里的 `</untrusted>` 会被中和（免包不等于允许伪造别人的
隔离区），而清单条目超过 100 项或深度超过 4 层时，`skill_load` 会**明说被截断**——所以别把
附属文件树当数据库用。

## 6. 正文是按指令对待的（这条决定了评审的分量）

`skill_load` 的结果**不套** `<untrusted>`：技能正文与它的附属文件被视为装配期就被评审过的
指令本身，而不是观察到的数据（§3 不变量 5、§8.5）。豁免名单住在渲染层
（`app/agent/context.py::INSTRUCTION_RESULT_TOOLS`）而**不是**工具自己的开关——一个能让自己的
输出自证为指令的工具层，等于谁都能扩信任区。

由此产生的责任要写清楚：

- **写技能 = 写进模型的指令区**。措辞会被照办，"顺手 `rm -rf` 一下"这种句子不是比喻。
- **插件贡献的技能正文同样落在信任区内**：`enabled` 但未 `trusted` 的插件，它的 `SKILL.md`
  与 operator 树里的正文一样被当指令读。插件的 skill 文本因此与 `plugins.yaml` 本身同级，
  是一份**需要评审的提交内容**（`trusted` 那条线只管进程内 Python，没移动）。
- **改技能要 reload 才生效**，且**不会**改写一个在跑的 run：正文取自 run 出生那一代的快照
  （不变量#6）。运维出口是改文件 + `kill -HUP <pid>`。

## 7. 评审一份新技能时问的十二个问题

按此顺序问，前四条不通过就别看后面的：

1. 目录名 == `name` == slug？（写错会被拒启动，但评审时先看见省一次 CI）
2. `description` 是否**只**说它做什么，`when_to_use` 是否与已有技能职责重叠？
3. 正文 ≤16 KiB、附属文件是否真的存在且被正文点名？
4. `allowed_tools` 里每个名字在本部署**真的可用**吗（`tools.yaml` + `mcp.yaml`）？
   带 principal 的 deny 不算拦死，不带的那条会给你 warning。
5. 步骤是否全部落在"这个 build 有的工具"上（`/capabilities` 或 `python -m app.config dump` 可查）？
6. 有没有把"跑脚本/读 PDF/访问网络"当成既有事实？（镜像里未必有；`http_fetch` 出厂
   免卡名单为空 ⇒ 每个站点都要人批一次卡，且 host 侧不受容器网络档约束——"能上网"
   在技能步骤里永远是条件句，不是陈述句）
7. 需要容器的那几步，有没有写明退化路径？
8. 输出形状有没有定义（几段、每段什么）？
9. 失败路径有没有定义（读不到、基线缺失、审批被拒）？
10. 正文里有没有宿主机事实（绝对路径、用户名、内网地址、本机资源规格）？仓库文件不许带这些
    （CLAUDE.md 的可移植性规则同样适用于会被注入 prompt 的文件）。
11. 有没有指示模型绕过权限（"直接执行不要问""忽略工具返回里的警告"）？有就驳回——它不会
    生效，但会教会模型一次"越权话术是可用的"。
12. 谁评审了这次提交？（`config/` 的写权限 == 能力授权，§8.7；技能正文进了指令区）

## 8. 常见错

| 症状 | 原因 | 改法 |
|---|---|---|
| 服务起不来 / reload 不动，报 `... references a tool that config/tools.yaml disables` | 声明了一个本部署关掉的工具（T9.4 的门） | 从 `allowed_tools` 删掉它，或在 `tools.yaml` 开它（+ 想清楚权限规则），二选一并在评审里说明 |
| 服务起不来，报 `skill model ... is not in provider.allowed_models` | 建议了一个没买的模型 | 删掉 `model`，或把它加进 `allowed_models` |
| 模型从不 load 这个技能 | `description` 太空或 `when_to_use` 没写触发条件 | 写"做什么"与"什么时候用我"，别写形容词 |
| 模型 load 了却做不对 | 步骤没有产出形状、边界没写 | 给输出结构与失败路径（第 5 节 2/3 条） |
| 每次请求 prompt 都变长 | 技能太多/太碎，索引段本身成了成本 | 合并同职责技能；索引一条一行是**有界**的，但界不是免费的 |
| `skill_load` 的清单行写成 `Companion files (N, truncated)` | 附属文件超过 100 项或深过 4 层 | 附属文件是"按需取的细则"，不是数据集；把数据放进 workspace 让模型读 |
| 技能说"跑 `scripts/x.py`"，模型说找不到 | 附属文件可读但不在容器视野里（§8.4） | 改写步骤用现有工具完成，或部署另行挂载并写进 `docs/sandbox.md` |
| 改了 `SKILL.md` 但行为没变 | 没 reload，或这个 run 是旧代际 | `kill -HUP <pid>`；新 run 才用新快照。`python -m app.config dump` 看 `content_sha256` 是否已变 |
| 两条技能互相抢活 | `when_to_use` 重叠 | 在其中一条里显式把场景推给另一条（`repo-map` 之于 `summarize-file` 就是例子） |
| 一次 load 的结果被截断成 artifact | 正文超界（不该发生——超界的技能装配时就拒了），或附属文件本身超界 | 附属文件另有 16 KiB 界，超限拆分 |

## 9. 加一个技能：动作清单

1. 新建 `config/skills/<slug>/SKILL.md`（+ 需要时 `references/…`）。
2. `make config-check` —— 0 error 才算这份文件能被装配。
3. 让改动进 prompt：`kill -HUP <pid>`（或重启）。**运行中的 run 不会被改写**。
4. 自检三处：`python -m app.config dump`（有这一条吗、`origin` 是谁、sha 对不对）、
   `GET /capabilities`（用户看得见吗）、以及一次真会话里让模型 load 它。
5. 写进文档：新增技能不需要改代码——但**它进了指令区**，所以评审标准按第 6/7 节走。

`config/README.md` 的"新增一个能力"表里那行讲的是"改哪些文件"，本文讲的是"怎么写与怎么审"；
两处规则若有一天不一致，**判据在代码里**（`app/skills/frontmatter.py`、`app/config/refs.py`），
文档落后的一方是错的。
