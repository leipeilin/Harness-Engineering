"""Prompt 模板渲染工具。

使用 Jinja2，在 ``src/harness/agents/prompts/`` 下按 ``<name>.j2`` 组织每个
Agent 的 prompt。渲染时关闭 autoescape（我们输出纯文本/JSON，不输出 HTML）。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined

_PROMPTS_DIR = Path(__file__).resolve().parent


@lru_cache(maxsize=1)
def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(_PROMPTS_DIR)),
        autoescape=False,
        undefined=StrictUndefined,            # 模板变量未提供时报错，防静默吞问题
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )


def render(template_name: str, /, **vars: Any) -> str:
    """加载 ``<template_name>`` 并用 ``vars`` 渲染；模板名省略 ``.j2`` 后缀。"""
    if not template_name.endswith(".j2"):
        template_name = f"{template_name}.j2"
    tpl = _env().get_template(template_name)
    return tpl.render(**vars)


__all__ = ["render"]
