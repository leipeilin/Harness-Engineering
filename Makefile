# Harness Engineering — 管线守门脚本入口
#
# 使用：
#   make install         # 安装 Python 依赖
#   make sync            # 一键回灌：错误码表 + 前端 i18n
#   make check           # CI 模式：只读，检测漂移
#   make validate        # 校验样例 SPEC（开发期自检）
#   make lint-contracts  # 三步校验 workflow.yaml + contracts/*.yaml
#   make bootstrap       # 建 ./var 与 ./artifacts
#   make e2e             # 端到端 walking-skeleton 测试
#   make ci              # = lint-contracts + check + validate + pytest
#   make demo-stub       # 跑一次 Stub 模式端到端 demo（无需 Key / 网络）
#   make demo-real       # 跑一次真 LLM 端到端 demo（需 .env.local）

PYTHON ?= python3
NPM    ?= npm
SAMPLE_SPEC := docs/samples/spec-sample-taskflow.md

.PHONY: install install-web sync check validate lint-contracts bootstrap e2e ci demo-stub demo-real web web-build web-dev web-test help

help:
	@echo "Targets:"
	@echo "  install         安装 pyproject.toml 的 [project] + [dev] 依赖"
	@echo "  install-web     安装 Web 服务依赖（fastapi + uvicorn + playwright）"
	@echo "  sync            从 SSOT 回灌错误码表与前端 i18n（会写文件）"
	@echo "  check           --check 模式，检测 SSOT 与衍生物漂移 + 状态枚举一致性（CI 用）"
	@echo "  validate        校验样例 SPEC 的 contract: 块与错误码引用"
	@echo "  lint-contracts  三步校验 workflow.yaml + contracts/*.yaml"
	@echo "  bootstrap       建立本地运行目录 var/ artifacts/"
	@echo "  e2e             运行端到端 walking-skeleton 测试"
	@echo "  ci              PR 流水线推荐入口"
	@echo "  demo-stub       Stub 模式端到端 demo（离线 / 无 Key）"
	@echo "  demo-real       真 LLM 模式端到端 demo（需 .env.local 中 DEEPSEEK_API_KEY）"
	@echo "  web             启动 Web UI 服务（http://localhost:8080，需先 web-build）"
	@echo "  web-build       构建前端 SPA（Vue3+Vite）至 web/static/"
	@echo "  web-dev         启动前端 Vite 开发服务器（自带 HMR + API 代理）"
	@echo "  web-test        运行 Playwright 浏览器端到端测试"

install:
	$(PYTHON) -m pip install -e '.[dev]'

install-web:
	$(PYTHON) -m pip install -e '.[web,web-test]'
	$(PYTHON) -m playwright install chromium

sync:
	$(PYTHON) scripts/sync_error_table.py
	$(PYTHON) scripts/gen_i18n.py

check:
	$(PYTHON) scripts/sync_error_table.py --check
	$(PYTHON) scripts/gen_i18n.py --check
	$(PYTHON) scripts/check_status_consistency.py

validate:
	$(PYTHON) scripts/validate_spec.py $(SAMPLE_SPEC)

lint-contracts:
	$(PYTHON) -m harness.contracts.lint

bootstrap:
	mkdir -p var artifacts

e2e:
	$(PYTHON) -m pytest tests/e2e -q

ci: lint-contracts check validate
	$(PYTHON) -m pytest -q

demo-stub: bootstrap
	bash scripts/demo_run.sh --mode=stub $(REQ)

demo-real: bootstrap
	bash scripts/demo_run.sh --mode=real $(REQ)

web-build:
	cd frontend && $(NPM) install && $(NPM) run build

web-dev:
	cd frontend && $(NPM) install && $(NPM) run dev

web: bootstrap
	@if [ ! -f "web/static/index.html" ]; then \
		echo "[web] 前端产物不存在，先执行 make web-build..."; \
		$(MAKE) web-build; \
	fi
	$(PYTHON) -m uvicorn web.server:app --host 0.0.0.0 --port 8080 --reload \
		--reload-dir src \
		--reload-dir web \
		--reload-exclude '$(CURDIR)/artifacts' \
		--reload-exclude '$(CURDIR)/var' \
		--reload-exclude '$(CURDIR)/tmp' \
		--reload-exclude '$(CURDIR)/test_output' \
		--reload-exclude '$(CURDIR)/frontend' \
		--reload-exclude '$(CURDIR)/web/static'

web-test:
	$(PYTHON) -m pytest web/tests/ -v --tb=short
