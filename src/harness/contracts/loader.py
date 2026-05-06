"""workflow.yaml + contracts/*.yaml 加载器。

职责：
- 按固定路径读取 `config/workflow.yaml` 与 8 份 `config/contracts/<agent>.yaml`
- 缺失时抛 `ContractAssetMissing`（含精确错误码：``MISSING_WORKFLOW`` / ``MISSING_CONTRACT:<agent>``）
- 不做 schema / 交叉引用校验（交给 `lint.py`）
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# 与 config/contracts/ 下的文件名一一对应；必须齐备 8 份
REQUIRED_AGENTS: tuple[str, ...] = (
    "planner",
    "architect",
    "generator",
    "code_reviewer",
    "security_reviewer",
    "qa",
    "debugger",
    "observer",
)

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]


class ContractAssetMissing(Exception):
    """齐备性校验失败：缺 workflow 或缺某些 contract 文件。"""

    def __init__(self, codes: list[str]):
        self.codes = codes
        super().__init__("; ".join(codes))


@dataclass
class LoadedContracts:
    workflow: dict[str, Any]
    contracts: dict[str, dict[str, Any]]  # key 为小写 agent 文件名
    workflow_path: Path
    contract_paths: dict[str, Path] = field(default_factory=dict)


def _resolve_paths(repo_root: Path) -> tuple[Path, dict[str, Path]]:
    workflow_path = repo_root / "config" / "workflow.yaml"
    contract_paths = {
        name: repo_root / "config" / "contracts" / f"{name}.yaml"
        for name in REQUIRED_AGENTS
    }
    return workflow_path, contract_paths


def check_presence(repo_root: Path | None = None) -> list[str]:
    """仅做齐备性检查，返回错误码列表；空列表表示通过。"""
    root = repo_root or DEFAULT_REPO_ROOT
    workflow_path, contract_paths = _resolve_paths(root)
    codes: list[str] = []
    if not workflow_path.exists():
        codes.append("MISSING_WORKFLOW")
    for name, path in contract_paths.items():
        if not path.exists():
            codes.append(f"MISSING_CONTRACT:{name}")
    return codes


def load_all(repo_root: Path | None = None) -> LoadedContracts:
    """加载 workflow 与 8 份 contract；齐备性失败抛 :class:`ContractAssetMissing`。"""
    root = repo_root or DEFAULT_REPO_ROOT
    workflow_path, contract_paths = _resolve_paths(root)

    missing = check_presence(root)
    if missing:
        raise ContractAssetMissing(missing)

    with workflow_path.open("r", encoding="utf-8") as f:
        workflow = yaml.safe_load(f) or {}

    contracts: dict[str, dict[str, Any]] = {}
    for name, path in contract_paths.items():
        with path.open("r", encoding="utf-8") as f:
            contracts[name] = yaml.safe_load(f) or {}

    return LoadedContracts(
        workflow=workflow,
        contracts=contracts,
        workflow_path=workflow_path,
        contract_paths=contract_paths,
    )
