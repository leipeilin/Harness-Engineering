# conftest.py 保证在无 editable install 的情况下也能导入 src/harness
import os
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Phase 1+：默认关闭所有 Agent 的真 LLM 开关，避免常规单测误打外网。
# 单个 LLM 测试用例会在 fixture 内按需显式打开（或通过 env 覆写）。
os.environ.setdefault("HARNESS_LLM_AGENT_PLANNER", "off")
os.environ.setdefault("HARNESS_LLM_AGENT_ARCHITECT", "off")
os.environ.setdefault("HARNESS_LLM_AGENT_GENERATOR", "off")
os.environ.setdefault("HARNESS_LLM_AGENT_CODEREVIEWER", "off")
os.environ.setdefault("HARNESS_LLM_AGENT_SECURITYREVIEWER", "off")
os.environ.setdefault("HARNESS_LLM_AGENT_QA", "off")
os.environ.setdefault("HARNESS_LLM_AGENT_DEBUGGER", "off")
os.environ.setdefault("HARNESS_LLM_AGENT_OBSERVER", "off")

# 测试环境下允许 Stub 路径的批准类 Agent（CodeReviewer/SecurityReviewer/QA）返回 PASS，
# 以保证 orchestrator 路由集成测试能跑通全链路。
# 生产环境不设置此变量，Stub 会返回 FAIL 阻断流水线，防止低质量产物通过。
os.environ.setdefault("HARNESS_STUB_PASS", "on")

# Phase 2h（失败恢复）：测试默认关闭"自动重试 + 人工干预"两个开关，
# 让所有失败回归到经典 FAILED 行为，使现有测试断言保持稳定。
# test_orchestrator_recovery.py 中的用例会按需 monkeypatch 重新打开。
os.environ.setdefault("HARNESS_AUTO_RETRY", "off")
os.environ.setdefault("HARNESS_MANUAL_RETRY", "off")
