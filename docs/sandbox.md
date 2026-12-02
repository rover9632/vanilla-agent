# 沙箱镜像与运行环境

> 对应 `docs/plan.md` T6.3 / ADR-005 / §8.4 / §13-D8。
> 本文件是**镜像工具链的合同**：这里写了什么，容器里就有什么；
> 没写的就是没有——因为缺省的 `network_mode: none` 下运行时装不了任何东西。

## 1. 为什么镜像必须预烘焙

容器运行期默认**零网络**（D8：连 DNS 都没有，跨用户/网关/metadata 物理不可达）。
后果直接落在功能面上：agent **不能** `pip install` / `apt install` / `git clone`
任何东西。"沙箱里缺某个工具"不是 bug，是这份清单没写它；补它的唯一途径是
**改 `sandbox/image/Dockerfile` + 重新构建**——一次进 git 的配置级变更，不是运行时动作。

**构建期 ≠ 运行期**：`docker build` 走的是 daemon 自己的网络，mirror 类配置
（下节）只影响构建；`settings.sandbox.network_mode` 只约束运行期容器。
两者是两条独立的配置，别混。

## 2. 工具链清单

| 组件 | 版本口径 | 谁在用 |
|---|---|---|
| `bash` | Debian stable | shell 工具（T6.6 已落地；默认 ask 需 M7 的引擎才生效，`tools.yaml` 目前 enabled） |
| coreutils / grep / tar / gzip | Debian stable | 通用文件与归档操作 |
| `find`（findutils） | Debian stable | glob 的兜底路径（T6.6 实际用 `fd`） |
| `git` | Debian stable | 仓库类任务；镜像已设 system `safe.directory='*'`（bind mount 的属主与容器 uid 不同，信任边界是沙箱本身） |
| `rg`（ripgrep） | Debian stable | `grep` 工具（T6.6 已落地，argv 直传 + `--sort path`） |
| `fd` | Debian `fd-find`，镜像内补 `fd` 软链 | `glob` 工具（T6.6 已落地） |
| `jq` | Debian stable | JSON 处理 |
| `python3` | 基础镜像 `python:3.13-slim` | 脚本执行 |
| `requests==2.32.4` / `httpx==0.28.1` | pip 精确钉版 | agent 脚本的 HTTP 库（注意：运行期无网 ⇒ 只在显式放宽网络档时有实际意义） |

刻意**不装**的（宁缺勿滥，§1.2）：pandas/numpy 科学栈、node/npm、curl/wget、
编译工具链（gcc/make）。有真实需求时按第 6 节的动作加，不是先验地备着。

镜像以非 root 用户 `agent`（uid 10001）运行，工作目录 `/work`（bind mount 自
该用户的 workspace，见 §8.4 的跨用户文件隔离）。`/work` 之外不保证可写
（`--tmpfs /tmp` 由 T6.4 的容器参数提供）。

## 3. 构建入口与配置注入

唯一入口：

```
make sandbox-build
```

它调用 `scripts/sandbox_build.py`，输入按以下优先级解析（高 → 低）：

1. 命令行覆盖：`make sandbox-build SANDBOX_IMAGE=<tag> BASE_IMAGE=... APT_MIRROR=... PIP_INDEX_URL=...`
   （空串 = 显式要求用上游默认）；
2. `config/settings.yaml` 的 `sandbox.image_tag / base_image / apt_mirror / pip_index_url`；
3. 部署环境变量 `SANDBOX_IMAGE`（`core/env.py` 的白名单项）；
4. `Dockerfile` 内的默认值（上游 debian / PyPI / 官方 registry）。

**镜像 tag 的真相是 `settings.sandbox.image_tag`**（配置级决策，随快照代际生效）；
`DockerSandbox`（T6.4）启动容器时消费的 `SandboxLimits.image` 来自同一解析函数
（`app/sandbox/base.py`），构建与运行不会指向两个镜像。

需要 mirror 的部署示例（写进 `settings.yaml`，评审后生效）：

```yaml
sandbox:
  apt_mirror: https://<your-mirror>/debian      # 约定其兄弟 <mirror>-security / <mirror>-backports 同时可用
  pip_index_url: https://<your-index>/simple
  base_image: <your-registry>/library/python:3.13-slim
```

registry 镜像（`docker pull` 层面）走 dockerd 自己的 `registry-mirrors` 配置，
不在本仓库范围；`base_image` 是它之外唯一要显式改的拉取入口。

### 构建失败必须指名失败的源

`scripts/sandbox_build.py` 捕获 docker 输出，把 apt / pip / registry 三类
网络失败翻译成"哪个源不可达 + 改哪个配置"，而不是只抛退出码（§12 的排障
成本要求）。翻译器是纯函数（`app/sandbox/build.py`），其规则改动必须同步
`make test-docker` 里用**真实坏 mirror** 跑出来的那条用例。

## 4. 验证

```
make test-docker
```

覆盖：build + `echo` 回显、非 root uid、`/work` 可写、`--network none` 下
第 2 节全部组件可用（任何步骤偷偷依赖网络都算缺陷）、`none` 档下出网与
DNS 确实失败、坏 mirror 构建失败且诊断指名源。无 daemon 的机器上整模块
跳过——默认 `make test` 不含它（hermetic 纪律同 `live`）。

## 5. 运行期语义（`DockerSandbox`，T6.4）

- **`--user` 按 workspace 属主映射**：容器进程以宿主上该用户目录的 owner uid/gid 运行，
  agent 写的文件宿主侧 fs 工具直接可读可改（ADR-006"同一份字节"的前提）；目录属主是
  root 时保留镜像内非 root uid 10001（§8.4 的 non-root 姿态）。跨用户隔离靠
  **只挂本用户目录**，不靠 uid。
- **env 净化**：工具传入的环境变量只有白名单（`LANG/LC_ALL/TZ/TERM`）能进容器；
  `PATH`/凭据类一律丢弃，容器内以镜像 ENV 为准。provider key 不存在于这条路径上。
- **超时**：`docker exec` 里用 `timeout(1)` 包命令（TERM→2s→KILL），杀客户端不杀容器内
  进程的做法被明确排除；超时结果固定 `exit_code=124, timed_out=True`。已知歧义：容器内
  命令自己返回 124 与超时不可区分——工具层把两者都按失败处理，不影响正确性。
- **接缝保持无进程态**：`exec` 每次都起新进程，所以 shell 的 cwd 不可能靠容器记住。
  T6.6 的 bash 工具在命令外套一个 `EXIT` trap 打印结束目录（标记随 run/call id 变，
  命令自己伪造不了），把结果记在**进程内**的 `(user, thread)` 表里；目录落到 `/work`
  之外就重置回根，因为文件工具看不到那些路径。这与下面的 `release` 一样是会话级状态，
  重启即失——不是耐久事实（ADR-012 的"效果不入库"）。
- **`release` ≠ 停容器**：release 只解除本进程会话（之后 exec 被拒），容器留给 idle TTL
  回收；重启对账靠 label（`agent.vanilla.sandbox=1` + `agent.vanilla.user=<id>`），
  不靠容器名。
- **容量与 LRU**（§8.10b）：`ensure` 在满员时**拒绝增长**（`SandboxCapacityError` →
  将来的 429），绝不抢占别人的活容器；LRU 只出现在 `reconcile`——idle 超期回收，
  以及 reload 调小 cap 后的收敛（先闲后活、按最久未用）。网络对象
  （`va-net-<hash>`，`internal` 档带 `--internal`）与容器同生命周期创建/销毁，
  默认 `bridge` 永不出现。
- **启动探测**（接线在 T6.8）：daemon、cgroup v2、镜像在位、（非 `none` 档时）
  user-defined bridge + `--internal` 能力；不满足即 fail fast。`none` 档不探测网络
  能力——那是本切片对 ADR-005  blanket 措辞的有意偏离：不为进程永远不会用的能力拒启动。

## 6. 加一个依赖的标准动作

1. 改 `sandbox/image/Dockerfile`（apt 段或 pip 段）；
2. 更新本文件的清单（第 2 节）；
3. `make sandbox-build` 成功；
4. 给它加一条 `TestToolchainOffline` 用例（docker 套件）；
5. 提交。评审 diff 即"agent 能力面变了"的全部证据（ADR-015）。
