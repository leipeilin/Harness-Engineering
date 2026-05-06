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
SAMPLE_SPEC := docs/samples/spec-sample-taskflow.md

.PHONY: install sync check validate lint-contracts bootstrap e2e ci demo-stub demo-real help

help:
	@echo "Targets:"
	@echo "  install         安装 pyproject.toml 的 [project] + [dev] 依赖"
	@echo "  sync            从 SSOT 回灌错误码表与前端 i18n（会写文件）"
	@echo "  check           --check 模式，检测 SSOT 与衍生物漂移（CI 用）"
	@echo "  validate        校验样例 SPEC 的 contract: 块与错误码引用"
	@echo "  lint-contracts  三步校验 workflow.yaml + contracts/*.yaml"
	@echo "  bootstrap       建立本地运行目录 var/ artifacts/"
	@echo "  e2e             运行端到端 walking-skeleton 测试"
	@echo "  ci              PR 流水线推荐入口"
	@echo "  demo-stub       Stub 模式端到端 demo（离线 / 无 Key）"
	@echo "  demo-real       真 LLM 模式端到端 demo（需 .env.local 中 DEEPSEEK_API_KEY）"

install:
	$(PYTHON) -m pip install -e '.[dev]'

sync:
	$(PYTHON) scripts/sync_error_table.py
	$(PYTHON) scripts/gen_i18n.py

check:
	$(PYTHON) scripts/sync_error_table.py --check
	$(PYTHON) scripts/gen_i18n.py --check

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
