# MCP：接入、信任边界与排障

本服务是 MCP **client**（ADR-007）：server 清单来自 `config/mcp.yaml`，工具目录只活在
内存里（启动时 connect + `tools/list`，不入库），协议生命周期交给官方 `mcp` SDK，我们只做
命名、权限、结果与 HITL 的映射。stdio 与 streamable HTTP 两种 transport；经典
（initialize 时代）协议——2026-07-28 世代的 discover/claims 特性刻意未启用。

## 加一个 server：完整改动清单

1. **改 `config/mcp.yaml`**（这是唯一的写入路径——没有 HTTP 端点、没有 admin 角色，
   ADR-015）：

   ```yaml
   servers:
     - name: fs-demo                 # kebab-case；会进 mcp__fs-demo__<tool> 命名
       transport: stdio
       command: mcp-server-filesystem   # PATH 名；或 config/ 内的相对路径
       args: ["--root", "config/mcp/fs-root"]
       env:
         SOME_TOKEN: ${env:SOME_TOKEN}  # secret 只允许 ${env:VAR}
       requires_approval: true          # 缺省 true：这台 server 的每个工具先问人
       # connect_timeout_s: 30          # 缺省跟随文件根的 connect_timeout_s
   ```

   HTTP server 的对应形状：`transport: streamable_http` + `url` + `headers`
   （值同样是 `${env:VAR}`）。字段语义与路径口径见 `config/mcp.yaml` 文件头注释。

2. **导出 env 变量**（`.env` / 进程环境 / `config/mcp.local.yaml`——local 覆盖文件不进
   git，是宿主事实的正当住所；需要 `CONFIG_ALLOW_LOCAL=1` 开启）。

3. **自检**：`make config-check`（0 error 才算过；坏 YAML、缺 env、路径越界都在这里报，
   且与启动是同一扇门）。

4. **生效**：`kill -HUP <service-pid>`（或重启）。reload 按值 diff——没改动的 server
   连接不断，改动/新增/删除的各自重连、建立、拆除；在跑的 run 继续持有它出生那代的
   工具目录（不变量 #6）。

5. **核对**：登录用户的 `GET /api/v1/mcp/status`（见下）；服务日志里每 server 一行
   `MCP server <name> connected: N tool(s)` 或降级原因。

## `GET /mcp/status`：用户能看到什么

只读、**已脱敏**（§7）：每个 roster server 一行——

| 字段 | 含义 |
|---|---|
| `name` / `transport` / `enabled` / `requires_approval` | roster 事实（`config/mcp.yaml` 说的） |
| `state` | `not_connected` / `connecting` / `connected` / `degraded`（活的连接事实） |
| `tool_count` | 内存目录里的工具数（`connected` 才有值） |
| `last_error` | 净化过的单行失败文本（异常类型 + 摘要；含 `://` 的整段被替换，300 字符封顶） |

**不出现**：command/argv、env 与 header 的名字或值、配置文件路径、URL query。想查启动
命令行，去看 server 自己的部署文档，不要指望这个端点。

## 权限：annotations 是证词，`requires_approval` 才是钥匙

- 工具名 = `mcp__<server>__<tool>`（server 名非法字符被消毒为 `_`；超 64 字符或消毒后
  撞名的工具**被丢弃并记 finding**——权限规则匹配的就是这个名字，绝不静默改名）。
- 默认裁决（无显式规则时）：
  - server `requires_approval: true`（缺省）→ **每个工具都 ask**，无论 server 自称什么；
  - server `requires_approval: false` 且工具自称 `readOnlyHint` → 读类自动放行；
  - `destructiveHint` → 处处 ask（acceptEdits 也不例外）；两 hint 矛盾时 destructive 赢；
  - 什么 hint 都没有 → 按 network 处理（处处 ask）。
- 显式规则永远在默认之上：`permissions.yaml` 写 `allow mcp__fs-demo__*` 或
  `deny mcp__fs-demo__write_file` 即可，语法与 builtin 相同。
- 工具结果按 §8.5 处理：一律 `<untrusted>` 包裹进模型上下文（图片/音频/二进制资源只给
  具名定量占位，base64 不进上下文）。

## elicitation 与 sampling

- **elicitation**（server 执行中向用户要输入）会以审批卡形式出现在对应会话：form 模式
  渲染成表单、URL 模式渲染成外链确认。两条已知代价，写在明处：
  1. **同一 server 的工具调用跨 run 串行**（elicitation 到达时"这是谁的调用"必须由
     我们自己钉住；不同 server、不同 builtin 工具不受影响）。
  2. **等人回答的时间计入该工具调用的超时**（`tools.yaml` defaults 的 `timeout_s`）；
     等不到人就以超时收场，server 收到 `cancel`。
- **sampling**（server 反过来要求本服务跑一次 LLM）：**明确不支持**。不宣告该能力；
  若 server 仍然发起，收到一句 `Sampling not supported`，不是沉默。

## 信任边界（接入前必读）

- stdio server 以 **service 进程的身份与权限**在本机启动，argv/env 完全由 `mcp.yaml`
  决定——而这个文件是走代码评审的提交内容。加一个 server ≈ 加一段会被执行的部署声明。
- 路径口径（loader 的门，启动即拒）：argv 里 `..` 段一律拒绝；`~` 拒绝（exec 无 shell）；
  `./` 开头的相对路径与 command 里含斜杠的相对路径，归一化后必须落在 `config/` 内。
  绝对路径不在文件里出现——宿主 binary 与数据目录用 `${env:VAR}` 或 `mcp.local.yaml`。
- server 返回的一切（工具结果、描述、schema、elicitation 文案）都是**外部输入**：
  schema 经校验才进请求，描述在 prompt 里过截断与 tag 中和，elicitation 的表单字段有
  数量/长度/选项上限。
- `mcp` SDK 会连带载入其 server 侧代码树（SDK 自身的 import 结构，ADR-007 记录在案）；
  我们不实现、不挂载自己的 MCP server。

## 排障

| 症状 | 先看 | 常见原因 |
|---|---|---|
| status 一直 `degraded` | `last_error` + 服务日志 `MCP server <name> attempt N failed` | command 不在 PATH（stdio 子进程的环境是最小默认环境 + 你声明的 env——PATH 里没有你以为的东西）；binary 启动即崩（看 service 的 stderr，server 的 stderr 汇到这里） |
| `degraded` 且 last_error 含 `timed out` | `connect_timeout_s` | server 启动比握手预算慢（冷启动的 node/python server 常见）；调大该 server 的 `connect_timeout_s` |
| status 少了一个 server | `enabled` 位与 reload 是否成功 | `enabled: false`；或 reload 被拒（`audit_log` 的 RELOAD 行、`python -m app.config report`） |
| 模型不调用 MCP 工具 | `/capabilities` 与 status 的 `tool_count` | server 没连上（目录为空）；名字被消毒/丢弃（日志有 finding）；权限规则 deny |
| 调用总是先弹审批 | server 的 `requires_approval` | 缺省就是 true；确认过这台 server 再设 false，或用规则 allow |
| elicitation 卡片没出现 | 该 run 是否还活着 | 等待计入工具超时，超时后行已 expired；重新发起调用 |
| 改了 `mcp.yaml` 没生效 | `kill -HUP` 是否发出、reload 报告 | reload 失败保留旧代际（报告里有原因）；`enabled`/名字冲突在装配期就拒 |

连接的生命周期语义：启动失败**不阻塞服务**（每 server 首试有界，坏 server 降级后指数
退避重试，成功即复位）；进程退出时协作式停机，stdio 子进程随连接关闭被回收，不会有
server 活过 service。**空闲连接不发任何协议流量**（r3.106 起没有周期性 ping；ping 这个
方法本身在 2026-07-28 修订里已被移除）—— 存活与否是**按需发现**的：工具调用中途连接死亡
⇒ 该调用以失败结果报给模型（run 不死，**不重放**：`tools/call` 不幂等，会话死亡时无法断定
请求是否已到达 server），同时该 server 被标 `degraded`、目录撤回、后台按退避重建连接，
下一次调用即落在新会话上。可观测的代价：会话在空闲期死掉时，**第一次**调用会失败；若传输
只是半开（不答也不报错），那一次最长挂到该 server 的 `connect_timeout_s` 才返回。
