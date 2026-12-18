# vanilla-agent —— 仓库级任务入口（docs/plan.md §11 / T0.4）。
#
# 约定：
# - 一切 Python 命令走 uv，且必须 cd 进 service/（pyproject / uv.lock /
#   pytest 的 pythonpath=["."] 都在那里；在仓库根直接跑会静默收不到测试）。
# - 实现属于后续里程碑的目标带守卫，指名所属 TODO 而不是假装通过：
#     config-check    由 T1.6 完整实现；在 service/app/__main__.py 存在前
#                     打印 SKIP 并 exit 0 —— lint 串了它，落地当天自动
#                     变成硬门槛，无需再改 Makefile。
#     gen-ts          由 T5.3 提供（scripts/gen_typescript.py + scripts/codegen/）。
#                     一次性准备：`npm ci --prefix scripts/codegen`（缺依赖时
#                     gen-ts / gen-ts-check 会指名这条命令而不是静默跳过）。
#     sandbox-build   已启用（T6.3）：scripts/sandbox_build.py 从
#                     settings.sandbox 组装 build 输入并翻译失败源。
#     web-*           由 T5.4 提供：web-install / web-lint / web-test / web-build
#                     （+ `web-check` 串三者）。刻意**不**并进 `lint`：Python 侧的
#                     门槛消费者不该因为没跑过 `npm ci` 而变红，M13 再定是否串起来。
#                     缺依赖时报错指名 `make web-install`，与 gen-ts 同口径。
#     dev             两个进程都已启用（app/main.py = T5.2、web/package.json = T5.4）。
#                     `make dev FAKE_PROVIDER=1` 用脚本化 provider 起 API ——
#                     前端联调不花钱、不碰网络（scripts/dev_fake_provider.py）。

UV ?= uv

# Tag 的真相顺序（T6.3）：settings.sandbox.image_tag > env SANDBOX_IMAGE >
# core/env.py 的 DEFAULT_SANDBOX_IMAGE。此处只在显式给出时作为覆盖传入脚本。
SANDBOX_IMAGE ?=

.PHONY: help lint format test test-live test-docker dev config-check sandbox-build \
         gen-ts gen-ts-check \
         web-install web-lint web-test web-build web-check

help:
	@echo "lint           ruff check + ruff format --check + pyright + config-check + gen-ts-check"
	@echo "test           pytest -q -m 'not live and not docker'（hermetic 默认门；容忍'尚无测试'的退出码 5）"
	@echo "test-live      附带真实 provider 调用（需 VANILLA_RUN_LIVE=1 与 OPENAI_API_KEY，会产生花费）"
	@echo "test-docker    T6.3/T6.4 的 docker 用例（需 Docker daemon：build + exec 回显 + 断网冒烟）"
	@echo "dev            运行已就绪的进程：uvicorn :8000 与 next dev :3000（FAKE_PROVIDER=1 用脚本化 provider）"
	@echo "config-check   配置校验 + 密钥扫描（T1.6；未落地时 SKIP）"
	@echo "sandbox-build  构建沙箱镜像（T6.3；输入取自 settings.sandbox，可 --tag 等覆盖）"
	@echo "gen-ts         线格式模型 -> web/src/types/generated/api.ts（T5.3；会改写该文件）"
	@echo "gen-ts-check   同上但只比较不写；有漂移即失败（lint 已串它）"
	@echo "web-install    npm ci --prefix web（T5.4；web-* 其余目标的前置）"
	@echo "web-lint       eslint + tsc --noEmit（web-check 的一部分）"
	@echo "web-test       vitest run —— reducer / sse 解帧 / api（docs/plan.md §10）"
	@echo "web-build      next build（生产构建冒烟）"
	@echo "web-check      web-lint + web-test + web-build"

lint:
	cd service && $(UV) run ruff check .
	cd service && $(UV) run ruff format --check .
	@# scripts/ (T3.3 operator CLIs) has no pyproject of its own; the same ruff
	@# gate covers it from here so an ops tool cannot drift in style or hygiene.
	cd service && $(UV) run ruff check ../scripts
	cd service && $(UV) run ruff format --check ../scripts
	cd service && $(UV) run pyright
	$(MAKE) --no-print-directory config-check
	@# 漂移即失败（docs/plan.md §10 / T5.3）：只比较、不改工作区。
	$(MAKE) --no-print-directory gen-ts-check

format:
	cd service && $(UV) run ruff format .
	cd service && $(UV) run ruff check --fix .

test:
	@# `-m 'not live and not docker'` is not a courtesy: the live cases (T4.2)
	@# spend money and need a credential, and the docker cases (T6.3/T6.4)
	@# need a daemon and registry access — the default gate must be
	@# structurally unable to run any of them. They live in `make test-live`
	@# and `make test-docker`, which set nothing on your behalf.
	cd service && $(UV) run pytest -q -m 'not live and not docker' || [ $$? -eq 5 ]

test-live:
	@# Opt-in real provider call (docs/plan.md T4.2). Requires VANILLA_RUN_LIVE=1
	@# and a working provider config; without the flag the case skips and reports
	@# zero failures, which is why this target sets it.
	cd service && VANILLA_RUN_LIVE=1 $(UV) run pytest -q -m live -rs

config-check:
	@if (cd service && $(UV) run python -c "import app.__main__") >/dev/null 2>&1; then \
		cd service && $(UV) run python -m app.config check; \
	else \
		echo "SKIP config-check: service/app/config CLI 尚未实现（由 T1.6 提供；存在后本目标自动启用）"; \
	fi

gen-ts:
	cd service && $(UV) run python ../scripts/gen_typescript.py

gen-ts-check:
	@# --check 不写文件：lint 是只读门槛，跑完不该让工作区变脏（T5.3）。
	cd service && $(UV) run python ../scripts/gen_typescript.py --check

sandbox-build:
	@# T6.3/M16: build inputs (image_tag/base_image/apt_mirror/pip_index_url)
	@# are resolved from settings.sandbox by the script; make vars below are
	@# explicit CLI overrides and win over config. `SANDBOX_IMAGE=` keeps
	@# working as a tag override. `BUILD_PROXY=` (deployment fact, never
	@# committed) reaches the build-time curl for the yq fetch.
	cd service && $(UV) run python ../scripts/sandbox_build.py \
		$(if $(SANDBOX_IMAGE),--tag $(SANDBOX_IMAGE)) \
		$(if $(BASE_IMAGE),--base-image $(BASE_IMAGE)) \
		$(if $(APT_MIRROR),--apt-mirror $(APT_MIRROR)) \
		$(if $(PIP_INDEX_URL),--pip-index-url $(PIP_INDEX_URL)) \
		$(if $(BUILD_PROXY),--build-proxy $(BUILD_PROXY))

test-docker:
	@# T6.3/T6.4 的 docker 用例：需要可用的 Docker daemon，默认 `make test`
	@# 不跑（hermetic 纪律同 live：无 daemon/无网络的机器必须能绿）。
	cd service && $(UV) run pytest -q -m docker -rs

# —— web/（T5.4）——
#
# 前端门槛单独成目标，不并进 `lint`：`make lint` 的既有消费者（编辑器、CI 的
# Python 阶段）不该因为没跑过 `npm ci` 而变红。等 M13 硬化时再决定是否串起来。
# 缺依赖时报错指名 `make web-install`，与 gen-ts-check 对 scripts/codegen 的口径
# 一致 —— 静默跳过等于取消这条护栏。
WEB_DEPS := web/node_modules/.bin/next

web-install:
	cd web && npm ci

web-lint:
	@test -x $(WEB_DEPS) || { echo "web-lint: web/ 依赖未安装 —— 先跑 'make web-install'（docs/plan.md T5.4）" >&2; exit 1; }
	cd web && npm run lint
	cd web && npm run typecheck
	@# 与 ruff format --check 同姿态：只比较，不改工作区。生成的 api.ts 也在检查范围内
	@# （scripts/gen_typescript.py 用同版本 prettier 收尾，T5.3），跳过它等于让两个
	@# 格式化器悄悄分叉。
	cd web && npm run format:check

web-test:
	@test -x $(WEB_DEPS) || { echo "web-test: web/ 依赖未安装 —— 先跑 'make web-install'（docs/plan.md T5.4）" >&2; exit 1; }
	cd web && npm run test

web-build:
	@test -x $(WEB_DEPS) || { echo "web-build: web/ 依赖未安装 —— 先跑 'make web-install'（docs/plan.md T5.4）" >&2; exit 1; }
	cd web && npm run build

web-check: web-lint web-test web-build

dev:
	@pids=""; \
	if (cd service && $(UV) run python -c "import app.main") >/dev/null 2>&1; then \
		if [ "$(FAKE_PROVIDER)" = "1" ]; then \
			echo "dev: api -> scripted provider :8000（不调 provider、不花钱；见 scripts/dev_fake_provider.py）"; \
			(cd service && $(UV) run python ../scripts/dev_fake_provider.py) & pids="$$pids $$!"; \
		else \
			echo "dev: api -> uvicorn app.main:app --reload :8000"; \
			(cd service && $(UV) run uvicorn app.main:app --reload --port 8000) & pids="$$pids $$!"; \
		fi; \
	else \
		echo "dev: API 入口 app/main.py 尚不存在（由 T5.2 提供），跳过该进程"; \
	fi; \
	if [ -f web/package.json ]; then \
		if [ -x $(WEB_DEPS) ]; then \
			echo "dev: web -> next dev :3000"; \
			(cd web && npm run dev) & pids="$$pids $$!"; \
		else \
			echo "dev: web/package.json 已存在但依赖未安装 —— 跑 'make web-install'"; \
		fi; \
	else \
		echo "dev: web/ 脚手架尚不存在（由 T5.4 提供），跳过该进程"; \
	fi; \
	if [ -n "$$pids" ]; then \
		trap 'kill $$pids 2>/dev/null || true' INT TERM EXIT; \
		wait; \
	fi
