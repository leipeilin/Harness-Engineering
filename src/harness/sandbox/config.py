"""SandboxConfig —— 解析 ``config/sandbox.yaml`` + env 覆盖。

API 风格与 :mod:`harness.orchestrator.recovery` 一致：
- :func:`load_sandbox_config` 单例懒加载
- :class:`SandboxConfig` 暴露所有运行时需要的字段
- env 覆盖优先级最高
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from harness.contracts.loader import DEFAULT_REPO_ROOT


@dataclass
class SandboxConfig:
    enabled: bool = True
    isolation: str = "subprocess"           # subprocess | docker
    cpu_limit: float = 1.0
    mem_limit_mb: int = 512
    disk_limit_mb: int = 200
    wall_timeout_sec: int = 60
    cold_start_budget_sec: int = 30
    max_env_retries: int = 2
    count_in_task_cost: bool = True
    network_mode: str = "none"
    default_probe_path: str = "/"
    expected_status: tuple[int, ...] = (200, 301, 302)
    entrypoint_templates: dict[str, list[str]] = field(default_factory=dict)


def _bool_env(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _int_env(name: str, default: int) -> int:
    v = os.environ.get(name)
    if v is None:
        return default
    try:
        return int(v.strip())
    except ValueError:
        return default


def load_sandbox_config(repo_root: Path | None = None) -> SandboxConfig:
    """加载 sandbox 配置；本函数无缓存（调用频率低，且需要每次重读 env）。"""
    root = repo_root or DEFAULT_REPO_ROOT
    path = root / "config" / "sandbox.yaml"
    raw: dict[str, Any] = {}
    if path.is_file():
        try:
            with path.open("r", encoding="utf-8") as f:
                raw = (yaml.safe_load(f) or {}).get("sandbox") or {}
        except (OSError, yaml.YAMLError):
            raw = {}

    cfg = SandboxConfig(
        enabled=bool(raw.get("enabled", True)),
        isolation=str(raw.get("isolation") or "subprocess"),
        cpu_limit=float(raw.get("cpu_limit") or 1.0),
        mem_limit_mb=int(raw.get("mem_limit_mb") or 512),
        disk_limit_mb=int(raw.get("disk_limit_mb") or 200),
        wall_timeout_sec=int(raw.get("wall_timeout_sec") or 60),
        cold_start_budget_sec=int(raw.get("cold_start_budget_sec") or 30),
        max_env_retries=int(raw.get("max_env_retries") or 2),
        count_in_task_cost=bool(raw.get("count_in_task_cost", True)),
        network_mode=str(raw.get("network_mode") or "none"),
        default_probe_path=str(raw.get("default_probe_path") or "/"),
        expected_status=tuple(int(x) for x in (raw.get("expected_status") or [200, 301, 302])),
        entrypoint_templates={
            str(k): [str(t) for t in (v or [])]
            for k, v in (raw.get("entrypoint_templates") or {}).items()
        },
    )

    # ── env 覆盖（优先级最高） ─────────────────────────
    cfg.enabled = _bool_env("HARNESS_SANDBOX_ENABLED", cfg.enabled)
    iso = os.environ.get("HARNESS_SANDBOX_ISOLATION")
    if iso in ("subprocess", "docker"):
        cfg.isolation = iso
    cfg.max_env_retries = _int_env("HARNESS_SANDBOX_MAX_ENV_RETRIES", cfg.max_env_retries)
    cfg.wall_timeout_sec = _int_env("HARNESS_SANDBOX_WALL_TIMEOUT_SEC", cfg.wall_timeout_sec)
    cfg.cold_start_budget_sec = _int_env(
        "HARNESS_SANDBOX_COLD_START_BUDGET_SEC", cfg.cold_start_budget_sec
    )
    return cfg


__all__ = ["SandboxConfig", "load_sandbox_config"]
