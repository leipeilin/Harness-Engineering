"""Agent 实现（MVP：Stub）。

按合同名字注册，Orchestrator 可按 `workflow.yaml.stages[*].default_owner` 取实现。
"""
from __future__ import annotations

from typing import Any

from harness.agents.architect import Architect
from harness.agents.base import AgentContext, BaseAgent, PostconditionFailed, PreconditionFailed
from harness.agents.code_reviewer import CodeReviewer
from harness.agents.debugger import Debugger
from harness.agents.generator import Generator
from harness.agents.observer import Observer
from harness.agents.planner import Planner
from harness.agents.qa import QA
from harness.agents.security_reviewer import SecurityReviewer

# ── 合同名 → 类（与 config/contracts/*.yaml 的 `agent` 字段一致） ──
AGENT_REGISTRY: dict[str, type[BaseAgent]] = {
    "Planner": Planner,
    "Architect": Architect,
    "Generator": Generator,
    "CodeReviewer": CodeReviewer,
    "SecurityReviewer": SecurityReviewer,
    "QA": QA,
    "Debugger": Debugger,
    "Observer": Observer,
}

# ── 合同文件名（小写下划线）→ 合同名 ──
CONTRACT_FILE_TO_AGENT: dict[str, str] = {
    "planner": "Planner",
    "architect": "Architect",
    "generator": "Generator",
    "code_reviewer": "CodeReviewer",
    "security_reviewer": "SecurityReviewer",
    "qa": "QA",
    "debugger": "Debugger",
    "observer": "Observer",
}


def build_agent(name: str, contract: dict[str, Any]) -> BaseAgent:
    cls = AGENT_REGISTRY.get(name)
    if cls is None:
        raise KeyError(f"UNKNOWN_AGENT:{name}")
    return cls(contract)


__all__ = [
    "AGENT_REGISTRY",
    "CONTRACT_FILE_TO_AGENT",
    "AgentContext",
    "BaseAgent",
    "PreconditionFailed",
    "PostconditionFailed",
    "build_agent",
]
