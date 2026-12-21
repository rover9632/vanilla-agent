# vanilla-agent

A lightweight, framework-free AI agent built from the ground up — 不引入 LangChain / LlamaIndex
等任何 agent 框架，直接在 provider SDK（OpenAI 兼容 Chat Completions）之上实现多轮 tool-use
主循环，以 FastAPI 服务的形态暴露，配一个 Next.js 聊天前端。

三条形态约束：**单进程 asyncio**、**config-as-code**（"agent 能做什么"进 git，"agent 做了什么"
进 SQLite；服务端没有配置写入路径）、**service 跑宿主机、工具执行进 Docker 沙箱**（默认无网）。

## 能力一览

agent 主循环（取消 / 错误恢复 / 预算约束）· 声明式工具注册表 · skills · subagents ·
附件与图片模态 · MCP client（stdio + streamable HTTP）· plugins · permissions
（allow/ask/deny + 权限模式）· hooks · human-in-the-loop 审批（可跨进程重启恢复）·
SSE 流式输出（断线重放）。范围与非目标清单见 [docs/plan.md](docs/plan.md) §1。

## 快速上手

前置：Python ≥ 3.12、[uv](https://docs.astral.sh/uv/)、Node.js、Docker（仅沙箱用例需要）。

```bash
cp .env.example .env          # 填 OPENAI_API_KEY等；secret 只走 env，配置用 ${env:VAR} 引用
make sandbox-build            # 构建沙箱镜像
make web-install              # 前端依赖（一次性）
make dev                      # API :8000 + web :3000 (前后端日志混一起了，可不依赖make分别启动)
make dev FAKE_PROVIDER=1      # 脚本化 provider：不调模型、不花钱、不碰网络，纯前端联调用这个

# 不依赖make
docker build -t vanilla-agent/sandbox:latest sandbox/image        # 构建沙箱镜像
cd service && uv sync                                             # 同步python依赖包
cd service && uv run uvicorn app.main:app --reload --port 8000    # 启动后端
cd web && npm ci && npm run dev                                   # 前端开发启动，默认3000端口
cd web && npm ci && npm run build && npm run start -- -p 3000     # 前端生产构建启动
```

打开 `http://127.0.0.1:3000`。开放注册（无 admin 角色），账号经 `/auth/register` 创建。

## 质量门

```bash
make lint        # ruff + pyright + config-check + 生成物漂移检查（Python 侧总门）
make test        # pytest hermetic 默认门（结构上不会跑 live / docker 用例）
make test-live   # 附带真实 provider 调用（会产生花费）
make test-docker # 需要 Docker daemon
make web-check   # eslint + tsc + vitest + next build
```

## 目录导览

| 路径 | 内容 |
|---|---|
| `service/` | FastAPI 服务与 agent runtime（`app/`），测试在 `service/tests/` |
| `web/` | Next.js 聊天前端 |
| `config/` | 能力装配文件（settings / tools / permissions / hooks / mcp / plugins / skills / agents） |
| `scripts/` | codegen 与运维 CLI |
| `sandbox/` | 沙箱镜像构建输入 |
| `data/` | 运行时状态（SQLite + artifacts + workspaces），不入库 |

## 文档索引

| 文档 | 是什么 |
|---|---|
| [docs/plan.md](docs/plan.md) | **单一事实来源**：目标与非目标、ADR 决策记录、里程碑 / TODO 与验收标准 |
| [docs/architecture.md](docs/architecture.md) | 系统稳定描述：分层、契约、协议、不变量、配置面 |
| [docs/progress.md](docs/progress.md) | 当前活动里程碑的实现与验证记录（已收官里程碑冻结在 [progress-history.md](docs/progress-history.md)） |
| [docs/sandbox.md](docs/sandbox.md) | 沙箱威胁模型、网络档位与运维 |
| [docs/mcp.md](docs/mcp.md) | MCP server 接入与运维 |
| [docs/skills.md](docs/skills.md) | 怎么写 SKILL.md、评审要点、常见错 |
| [config/README.md](config/README.md) | 配置目录：每个文件管什么、写文件的三条规则 |
| [web/README.md](web/README.md) | 前端目录：跑法与同域代理的原因 |
