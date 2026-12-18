# 沙箱镜像与运行环境

> 对应 `docs/plan.md` T6.3（初版基线）/ **M16（2026-12 工具链扩容）** / ADR-005 / §8.4 / §13-D8。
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

> **2026-12 扩容（plan M16）**：原"宁缺勿滥"基线（排除科学栈 / curl / wget）已被
> 显式决策翻转——数据、文档、图片处理就是这个 agent 的主工作量，"真实需求"变了，
> 原则本身（不为想象的需求先备着）仍生效。范围是审过的：一次加齐常用面，
> 明确**继续不装**的清单与理由见本节末。本表与 `sandbox/image/Dockerfile` +
> `sandbox/image/requirements.txt` 是同一份合同的三个视图，
> `tests/unit/test_sandbox_image_contract.py` 对名字与钉版做漂移守卫（hermetic，
> `make test` 内）。

### 命令行工具（apt，随 Debian stable——基础镜像现为 trixie）

| 组件 | 版本口径 | 谁在用 |
|---|---|---|
| `bash` | Debian stable | shell 工具（T6.6 落地；权限引擎 T7.3 已接线，T8.2 起 default 模式命中属性表的 ask 会**挂起等审批**而不是终局拒绝——批准后进 handler，本部署若无容器则回答 `sandbox_unavailable`；kind=exec 是它需要审批的原因，非沙箱缺失） |
| `coreutils` / `tar` / `gzip` / `ca-certificates` | Debian stable | 通用文件与归档操作、TLS 信任根（`grep`/`sed`/`diff` 等 base 自带，不重复声明） |
| `find`（`findutils`） | Debian stable | glob 的兜底路径（T6.6 实际用 `fd`） |
| `git` | Debian stable | 仓库类任务；镜像已设 system `safe.directory='*'`（bind mount 的属主与容器 uid 不同，信任边界是沙箱本身） |
| `rg`（`ripgrep`） | Debian stable | `grep` 工具（T6.6 已落地，argv 直传 + `--sort path`） |
| `fd` | Debian `fd-find`，镜像内补 `fd` 软链 | `glob` 工具（T6.6 已落地） |
| `jq` | Debian stable | JSON 处理 |
| `yq` | **mikefarah Go 版 `v4.55.1`**，构建期下载 + SHA-256 钉死 | YAML 查询。注意方言：Debian 源的 `yq` 包是另一个同名工具（kislyuk 的 jq-wrapper），**不装它**；钉版与校验账本在 Dockerfile，换源走 `YQ_DOWNLOAD_BASE`（第 3 节） |
| `python3` | 基础镜像 `python:3.13-slim` | 脚本执行 |
| `xz-utils` / `zip` / `unzip` | Debian stable | 归档补全（tar/gzip 之外的 zip/xz） |
| `file` / `tree` / `less` / `patch` / `procps` / `sqlite3` | Debian stable | 文件识别 / 目录展示 / 分页 / 打补丁 / 进程查看 / sqlite 命令行 |
| `curl` / `wget` | Debian stable | agent 脚本的 HTTP 客户端（两者都备：脚本惯用不一）。**只在显式放宽网络档时可达**；agent 本体的出网政策仍走 `http_fetch` 门形（ADR-017），见第 6 节的不对称说明 |
| `libglib2.0-0t64` | Debian stable | `import cv2` 的运行库（trixie 起包名带 `t64`；bookworm 系基础镜像需换旧名） |
| `poppler-utils` | Debian stable | `pdftotext`/`pdftoppm` CLI 兜底（Python 侧见 PyMuPDF/pypdf 行） |
| `pandoc` | Debian stable | 文档格式转换通用件（体量 ~100 MB，装它是因为"格式互转"是高频文档任务） |
| `ffmpeg` | Debian stable | 音视频处理（**本清单最大的 apt 项**，~250–350 MB；砍它的理由只在镜像体量吃紧时成立） |
| `fonts-noto-cjk` | Debian stable | 中文字体：matplotlib/Pillow/ffmpeg 渲染中文文本，缺了出方框（~90–150 MB） |

### Python 包（pip 精确钉版；单一事实源是 `sandbox/image/requirements.txt`）

| 组 | 组件（=钉版） | 备注 |
|---|---|---|
| 数据 | `numpy==2.5.5`、`pandas==3.1.2`、`scipy==1.18.1`、`pyarrow==26.0.1`、`duckdb==2.0.1` | pandas 是 **3.x**（CoW/字符串 dtype 语义与 2.x 有差）；polars 评估后不收（与 pandas+duckdb 重叠） |
| Excel/表 | `openpyxl==3.1.5`、`xlsxwriter==3.3.6`、`python-calamine==0.10.0` | 读主力 calamine（含 .xls，xlrd 退役不收）；富格式写 xlsxwriter |
| 图像 | `Pillow==13.0.0`、`opencv-python-headless==5.1.0.95`、`scikit-image==0.26.0`、`imageio==2.38.2` | opencv 用 **headless** 变体（免 libGL/Mesa 百 MB 级依赖），需上面的 `libglib2.0-0t64` |
| 文档 | `python-docx==1.2.0`、`python-pptx==1.0.2`、`PyMuPDF==2.2`、`pypdf==7.4.0`、`reportlab==5.1.3` | **PyMuPDF 是 AGPL-3.0**（内部使用无碍；镜像本身若对外分发要先复核）；pdfplumber 不收（与 PyMuPDF 重叠） |
| Web/HTML | `requests==2.32.4`、`httpx==0.28.1`、`beautifulsoup4==4.15.0`、`lxml==6.2.1`、`trafilatura==2.4.0` | 运行期无网 ⇒ HTTP 库只在放宽档有意义；bs4/trafilatura 对本地 HTML 缓存文件离线可用；aiohttp 不收（httpx 已覆盖异步） |
| 格式 | `orjson==3.13.0`、`PyYAML==6.0.5`、`jsonschema==4.26.0` | pydantic 刻意不收——那是服务层建模，沙箱脚本校验数据用 jsonschema |
| 可视化 | `matplotlib==3.11.2`、`plotly==7.2.0`、`tabulate==0.10.0` | plotly 不出静态图（不收 kaleido，产物走 HTML 路线）；中文渲染靠 `fonts-noto-cjk` |
| 工具 | `rich==15.0.0`、`tqdm==4.70.2`、`python-dateutil==4.0.0` | dateutil 同时是 pandas 依赖 |
| 开发 | `pytest==9.2.0` | agent 写的代码可在沙箱内自测；ipython 不收（exec 路径非交互） |

### 刻意不装（2026-12 扩容后仍然排除的）

| 项 | 理由 |
|---|---|
| node/npm、其它语言运行时 | 沙箱合同只承诺 Python + shell 面 |
| 编译工具链（gcc/make/cmake/pkg-config/build-essential） | 清单内全部包有 cp313 manylinux wheel（钉版时逐一验证过）；运行期无网也装不了需要现场编译的东西 |
| `netcat-openbsd` / `dnsutils` / `iproute2` | 默认档 `network_mode: none` 用不上；放宽档下它们提供**绕过 `http_fetch` 卡片闸的裸 socket 出网通道**，与 ADR-017 的门形直接冲突——要装先解决这个矛盾 |
| `gawk` | base 的 `awk`（mawk）够用，gawk 扩展语法有真实需求再加 |
| kaleido、imagemagick、libreoffice | 各自都重；被现有组合（matplotlib/plotly-HTML/Pillow/ffmpeg/pandoc/poppler）覆盖 |
| xlrd、pdfplumber、polars、aiohttp、pydantic、ipython、chardet | 与已收项功能重叠或场景不成立（逐条理由见上表备注） |

有真实新需求时按第 7 节的动作加，不是先验地备着。

镜像以非 root 用户 `agent`（uid 10001）运行，工作目录 `/work`（bind mount 自
该用户的 workspace，见 §8.4 的跨用户文件隔离）。`/work` 之外不保证可写
（`--tmpfs /tmp` 由 T6.4 的容器参数提供）。

## 3. 构建入口与配置注入

唯一入口：

```
make sandbox-build
```

它调用 `scripts/sandbox_build.py`，输入按以下优先级解析（高 → 低）：

1. 命令行覆盖：`make sandbox-build SANDBOX_IMAGE=<tag> BASE_IMAGE=... APT_MIRROR=... PIP_INDEX_URL=... BUILD_PROXY=...`。
   要**强制上游源**（`APT_MIRROR`/`PIP_INDEX_URL` 传空串 = 显式传空 build-arg，走
   Dockerfile 的空值分支）得直接跑脚本：`sandbox_build.py --apt-mirror ""`——
   `make` 的变量存在性测试分不出"空串"和"没给"；`BASE_IMAGE` 的空串无意义，等同未传；
2. `config/settings.yaml` 的 `sandbox.image_tag / base_image / apt_mirror / pip_index_url`；
3. 部署环境变量 `SANDBOX_IMAGE`（`core/env.py` 的白名单项）；
4. 都未给出时不传 build-arg，落 `Dockerfile` 内烘焙的默认值——**自 2026-12 起
   mirror ARG 的默认是参考部署的公共镜像站**（不是上游），为的是"裸 `docker build`
   即完整"；要上游就显式传空（第 1 条）。

`yq` 的下载源（`YQ_DOWNLOAD_BASE`/`YQ_VERSION`/两个 SHA-256）只活在 Dockerfile 的
ARG 里，不经 `settings.sandbox` 注入：它的默认是上游 GitHub；到不了 GitHub 的部署
先试 `BUILD_PROXY`（下），仍不行才 `docker build --build-arg YQ_DOWNLOAD_BASE=...`
（路径布局要守恒）——后者是一次评审过的配置级变更。

`BUILD_PROXY`（M16）：**仅构建期 curl**（yq 下载层）用的代理，缺省空 = 直连。
`make sandbox-build BUILD_PROXY=<scheme://host:port>`（宿主代理常用形如 `socks5://127.0.0.1:<port>`）或脚本 `--build-proxy`。
两条口径：① 代理 URL 是**部署事实**，只从命令行/本地 overlay 传，**不进跟踪的
config 文件**，构建前打印的 sources note 也会把 URL 里的凭据段抹掉只留 scheme+host；
② 一旦传了代理，构建命令自动加 `--network host`——构建容器在默认 bridge 网络里，
`127.0.0.1` 是它自己而不是宿主，宿主回环代理够不着。构建期用宿主网络不触碰
运行期隔离（容器网络仍由 `settings.sandbox.network_mode` 定死，ADR-005）。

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
第 2 节全部组件可用（任何步骤偷偷依赖网络都算缺陷；M16 起按工具组 + Python
import 冒烟 + CJK 渲染扩展了探针矩阵）、`none` 档下出网与
DNS 确实失败、坏 mirror 构建失败且诊断指名源；`make test` 里另有
`tests/unit/test_sandbox_image_contract.py` 守住第 2 节 ↔ Dockerfile ↔
requirements.txt 的名单与钉版一致。另有 T6.7 的**不对称取证**
（第 6 节：容器可直连 `http_fetch` 永远拒绝的宿主站点）。无 daemon 的机器上
整模块跳过——默认 `make test` 不含它（hermetic 纪律同 `live`）。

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
- **启动探测（T6.8 已接线）**：daemon、cgroup v2、镜像在位、（非 `none` 档时）
  user-defined bridge + `--internal` 能力。`none` 档不探测网络能力——那是本切片对
  ADR-005 blanket 措辞的有意偏离：不为进程永远不会用的能力拒启动。
- **探测不过 ≠ 服务不起（T6.8 对 ADR-005 的第二处偏离，成文在此）**：姿态由
  `SANDBOX_MODE` 决定（env，不在 `settings.yaml`——它是"进程落在哪台机器上"的事实，
  与 `DATA_DIR` 同类，ADR-015 把这类留给 env）：
  - `auto`（缺省）：探测失败 → 服务照常起，容器类工具（glob/grep/bash）逐次回答
    `sandbox_unavailable`（§6 的拒绝文案），日志 **ERROR** 指名原因。这是
    **fail-closed 的降级**：少的是能力，不是保证——本来该在容器里跑的东西一个字节都不
    会落到宿主上（§8.4 的方向）。选它而不是拒启动的理由是运维现实：daemon 例行升级
    重启不该把整个产品带下线，包括完全不需要容器的对话。
  - `required`：ADR-005 的严格读法——没有可用运行时就没有服务（boot 抛错）。要"隔离或
    不活"的部署显式选这个。
  - `off`：连探测都不做（hermetic 测试门与天生没有容器的机器）。
  `off` 与 `auto`-探测失败是**两个不同事实**，所以日志级别不同（INFO vs ERROR）：前者
  是部署者的决定，后者是部署没按意图运行。
- **生命周期（T6.8）**：`build_runtime` 决定有没有沙箱对象（`Runtime.sandbox` 是 frozen
  值对象的一个字段，所以探测必须在 boot 里做完）；lifespan 在 `reclaim_dangling` 之后跑
  `reconcile(boot=True)`（收养上次进程留下的容器与孤儿网络——不然 `max_live_containers`
  的账是假的，第一个用户会替一次重启付容量拒绝），随后 `start_housekeeping()`；关闭时
  先 `stop_housekeeping()` 再动 DB。
- **reload 改的是限额，不是容器**：`SighupReloader.add_after_reload` 上挂了沙箱钩子，
  成功 reload 后把新的 `SandboxLimits` 写回**同一个对象**（不换对象：换句柄会把活容器变
  成孤儿，而 ADR-005 的长生命周期容器装着用户的 cwd/env/已装包）。容量闸与 idle 回收从
  下一次调用起按新数走。**已存在的容器不可能改网络档或镜像**——那是 docker 在 create
  时定死的事，所以这两项变更只影响此后新建的容器，旧容器等 idle TTL 收；变更被
  WARNING 记下来，不会假装已全面生效。

## 6. host 侧出网：`http_fetch` 与容器网络档的不对称（T6.7）

**一句话姿态：`http_fetch` 有 allowlist ≠ agent 出网受控。** 这两件事在不同
层，互不覆盖，文档和测试都不许把它们混成一句安心话（§8.4③ 的原话）。

- **`http_fetch` 跑在 service 进程（host 侧）**，与 `settings.sandbox.network_mode`
  的三档**完全无关**：`none` 挡住容器，但挡不住它——只要站点被放行（进免卡名单，或未列
  站点经 `unlisted: ask` 的审批卡被人批准）、目标是公网地址，`none` 档下它照样出网；
  反过来 `per_user_bridge` 也不会给它多开任何域名。容器侧同理：`bash` 里一条 `curl`
  不受 `http_fetch` 的名单约束，放宽档（尤其 `per_user_bridge`）后容器可达的站点集合与
  这份名单无关，只能靠第 1 节与 §12 的部署前提兜底。**收紧任何一侧都不影响另一侧。**
  ADR-017 之后这句更要紧：名单已从"可达集"降为"免卡集"，所以"配了 allowlist"离
  "出网受控"比 T6.7 时更远——真正封顶的是 `unlisted`/`denied_domains`/地址闸三件套。
- **`http_fetch` 自己的控制点**（`app/tools/builtin/net.py`，除响应处理外全部在发出请求之前）。
  门形是 **ADR-017（T15.2）的"默认询问 + 名单免卡"**，不是 T6.7 的"名单准入"：
  1. **免卡名单** `tools.yaml → tools.http_fetch.allowed_domains`：命中即由权限引擎放行、
     不弹审批卡；**空名单不再=全拒绝**，只是"没有站点免卡"。它圈的是"哪些站不烦人"，
     不再是"能到哪儿"；
  2. **未列名单的去向** = `unlisted`（缺省 `ask`）：`ask` 让站点走正常审批卡（一次批准可
     按 host 落 session grant，同 host 后续免问），`deny` 才由 handler 结构性拒绝未列域名
     （逐字节复刻 T6.7 旧姿态）。`denied_domains` 是**硬拒名单**，优先级最高——压过
     allowed_domains、压过手写 allow 规则、bypass 模式也放行不了；它补的是地址闸看不见
     的那一类：**有公网 IP/域名的内部服务**；
  3. 仅 http(s)；URL 内嵌凭据一律拒绝（不转发也不剥离）；
  4. 域名匹配语义（T6.7 定稿）：裸条目 `example.com` **只匹配该主机**；
     `*.example.com` 覆盖 **apex 及全部子域**；比较用归一化主机名（小写、去尾点、IDNA）；
  5. SSRF 地址闸：主机解析出的**每一个**地址（含 IP 字面量）必须全局可路由——
     loopback、RFC1918/unique-local、link-local（`169.254.169.254` 在此）、multicast、
     reserved、unspecified 一律拒绝，**即使该站点被写进免卡名单或用户批了卡**：条目命名的
     是"站点"，不是"可以探测部署内网的许可"；
  6. **连接钉连（T15.1）**：地址闸校验通过的 IP 就是拨号的目标——请求 URL 改写为已验证
     的 IP 字面量，站点名改走 `Host` 头与 httpcore `sni_hostname` 扩展（SNI/证书校验/虚拟
     主机仍按名）。httpcore 按 URL 的 origin 建连、对 IP 不再查 DNS，故"校验的 IP"与
     "连接的 IP"是同一个：旧文档里那条 **rebinding 残差已关闭**（§13.2-12），不再有
     "可参与竞态的域名被 allowlist 界住"这层兜底逻辑——它当初正是 `unlisted: ask` 缺省
     的前置条件。连接期失败按解析序逐地址回退，连接建立后不重试；
  7. 重定向手动逐跳跟随，每一跳重跑 2–6 全套校验（免卡/硬拒名单、地址闸、重新钉连），
     `max_redirects` 封顶——审批只答第一跳的目标，302 落在哪个域是 handler 逐跳重查的事；
  8. 响应体 `max_response_bytes` 封顶（到限即断流、截断返回并标注），HTML 粗提取为
     纯文本，非文本类型点名拒绝；超时 = 注册表预算（connect 阶段另有更小的上限）。
- **可见性闸（T15.3）**：`unlisted: ask` × 非 loopback 监听时 `make config-check` 报
  warning——此时出网的每一站都要人点卡，卡片疲劳就是政策洞；要收紧就设 `unlisted: deny`
  并把要放的站点写进 `allowed_domains`。（`LISTEN_ADDR` 未声明时不猜、也不额外报，
  registration 那条已就同一缺失提醒过一次。）
- **授权（引擎接线在 T7.3，门形翻转在 T15.2）**：`permission_target` 是 URL 的规范化小写
  hostname（不是整条 URL）。免卡/硬拒经 `schema.http_fetch_scope_rules` 投影成规则层的
  allow/deny **内部条目**（provenance 标 `config/tools.yaml:http_fetch.<knob>#i`，
  **不并入**发布给 prompt/CLI 的操作者名单，§13-D6）；`*.` 条目展成 apex+suffix 两条，
  使"免卡"与"可抓"逐站对齐。spec 仍标 `read_only: False`、kind=network ⇒ 未列站点
  缺省落 ask 卡。运维手写的规则形如 `http_fetch(docs.example.com)`；注意手写规则的
  后缀通配 `http_fetch(*.example.com)` **不含裸 apex**（`example.com` 不匹配），而
  `tools.yaml` 名单的 `*.` **含** apex（投影会自动补上两条）——两套域名语法刻意不同，
  见 `config/README.md` 的规则语法节。
- **取证**：`service/tests/docker/test_tools_net_e2e.py` 把不对称**执行**成断言
  （`internal` 档容器可直连宿主测试站点，而 `http_fetch` 对同一地址在 host 侧
  拒绝且未发出连接）；规则矩阵在 `tests/unit/test_tools_net.py`。

## 7. 加一个依赖的标准动作

1. 改 `sandbox/image/Dockerfile`（apt 段 / yq 段）或 `sandbox/image/requirements.txt`（pip 段）——新包要确认有 cp313 可装 wheel，否则先想清楚是否真值得为此拖进编译链；
2. 更新本文件的清单（第 2 节）——名字与钉版逐字对齐，`make test` 的合同守卫会盯；
3. `make sandbox-build` 成功；
4. 给它加一条 `TestToolchainOffline` 用例（docker 套件）——有运行期依赖的包（如需系统库的 `import cv2`）要探到 import 面；
5. 提交。评审 diff 即"agent 能力面变了"的全部证据（ADR-015）。
