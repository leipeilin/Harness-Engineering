"""观测性模块 —— Route C：观测性升级。

提供 OpenTelemetry 追踪、Mermaid 图生成和观测性报告功能。
"""

from .tracing import setup_tracing, get_tracer, trace_span, TracerManager
from .mermaid import (
    generate_gate_flowchart,
    generate_sequence_diagram,
    generate_gate_statistics_chart,
    generate_comprehensive_dashboard,
    export_mermaid_to_file,
    generate_mermaid_config,
)
from .config import (
    ObservabilityConfig,
    load_config_from_file,
    save_config_to_file,
    get_default_config,
    create_sample_config_file,
    get_config,
    set_config,
)

__all__ = [
    # OpenTelemetry 追踪
    "setup_tracing",
    "get_tracer", 
    "trace_span",
    "TracerManager",
    
    # Mermaid 图生成
    "generate_gate_flowchart",
    "generate_sequence_diagram",
    "generate_gate_statistics_chart",
    "generate_comprehensive_dashboard",
    "export_mermaid_to_file",
    "generate_mermaid_config",
    
    # 配置管理
    "ObservabilityConfig",
    "load_config_from_file",
    "save_config_to_file",
    "get_default_config",
    "create_sample_config_file",
    "get_config",
    "set_config",
]