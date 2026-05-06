"""观测性配置管理 —— Route C：观测性升级。

管理 OpenTelemetry、Mermaid 和观测性报告的配置设置。
"""

import os
from typing import Any, Dict, Optional


class ObservabilityConfig:
    """观测性配置类。"""
    
    def __init__(self, config_dict: Dict[str, Any] = None):
        self._config = config_dict or {}
        self._load_from_env()
    
    def _load_from_env(self) -> None:
        """从环境变量加载配置。"""
        # OpenTelemetry 配置
        self._config.setdefault("opentelemetry", {
            "enabled": os.getenv("OTEL_ENABLED", "true").lower() == "true",
            "service_name": os.getenv("OTEL_SERVICE_NAME", "harness-engineering"),
            "endpoint": os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "localhost:4317"),
            "timeout": int(os.getenv("OTEL_EXPORTER_TIMEOUT", "30")),
            "batch_size": int(os.getenv("OTEL_BATCH_SIZE", "512")),
        })
        
        # Mermaid 配置
        self._config.setdefault("mermaid", {
            "enabled": os.getenv("MERMAID_ENABLED", "true").lower() == "true",
            "theme": os.getenv("MERMAID_THEME", "default"),
            "flowchart": {
                "use_max_width": os.getenv("MERMAID_FLOWCHART_MAX_WIDTH", "true").lower() == "true",
                "html_labels": os.getenv("MERMAID_FLOWCHART_HTML_LABELS", "true").lower() == "true",
                "curve": os.getenv("MERMAID_FLOWCHART_CURVE", "basis"),
            },
            "sequence_diagram": {
                "mirror_actors": os.getenv("MERMAID_SEQUENCE_MIRROR_ACTORS", "false").lower() == "true",
                "activation_width": int(os.getenv("MERMAID_SEQUENCE_ACTIVATION_WIDTH", "10")),
            },
        })
        
        # 报告配置
        self._config.setdefault("report", {
            "enabled": os.getenv("REPORT_ENABLED", "true").lower() == "true",
            "include_artifacts": os.getenv("REPORT_INCLUDE_ARTIFACTS", "false").lower() == "true",
            "enable_tracing": os.getenv("REPORT_ENABLE_TRACING", "true").lower() == "true",
            "enable_mermaid": os.getenv("REPORT_ENABLE_MERMAID", "true").lower() == "true",
            "max_events": int(os.getenv("REPORT_MAX_EVENTS", "1000")),
            "max_llm_calls": int(os.getenv("REPORT_MAX_LLM_CALLS", "100")),
        })
        
        # 指标配置
        self._config.setdefault("metrics", {
            "enabled": os.getenv("METRICS_ENABLED", "true").lower() == "true",
            "export_interval": int(os.getenv("METRICS_EXPORT_INTERVAL", "30")),
            "buckets": {
                "task_duration": [0.1, 1, 5, 10, 30, 60, 300, 600],
                "gate_duration": [0.1, 1, 5, 10, 30],
                "llm_cost": [0.001, 0.01, 0.1, 0.5, 1, 5, 10],
            },
        })
    
    @property
    def opentelemetry_enabled(self) -> bool:
        """是否启用 OpenTelemetry。"""
        return self._config["opentelemetry"]["enabled"]
    
    @property
    def opentelemetry_service_name(self) -> str:
        """OpenTelemetry 服务名称。"""
        return self._config["opentelemetry"]["service_name"]
    
    @property
    def opentelemetry_endpoint(self) -> str:
        """OpenTelemetry 端点地址。"""
        return self._config["opentelemetry"]["endpoint"]
    
    @property
    def mermaid_enabled(self) -> bool:
        """是否启用 Mermaid。"""
        return self._config["mermaid"]["enabled"]
    
    @property
    def mermaid_theme(self) -> str:
        """Mermaid 主题。"""
        return self._config["mermaid"]["theme"]
    
    @property
    def report_enabled(self) -> bool:
        """是否启用报告功能。"""
        return self._config["report"]["enabled"]
    
    @property
    def report_include_artifacts(self) -> bool:
        """报告是否包含 artifact 内容。"""
        return self._config["report"]["include_artifacts"]
    
    @property
    def report_enable_tracing(self) -> bool:
        """报告是否启用追踪。"""
        return self._config["report"]["enable_tracing"]
    
    @property
    def report_enable_mermaid(self) -> bool:
        """报告是否启用 Mermaid。"""
        return self._config["report"]["enable_mermaid"]
    
    @property
    def metrics_enabled(self) -> bool:
        """是否启用指标收集。"""
        return self._config["metrics"]["enabled"]
    
    def get_mermaid_config(self) -> Dict[str, Any]:
        """获取 Mermaid 配置。"""
        return self._config["mermaid"]
    
    def get_opentelemetry_config(self) -> Dict[str, Any]:
        """获取 OpenTelemetry 配置。"""
        return self._config["opentelemetry"]
    
    def get_report_config(self) -> Dict[str, Any]:
        """获取报告配置。"""
        return self._config["report"]
    
    def get_metrics_config(self) -> Dict[str, Any]:
        """获取指标配置。"""
        return self._config["metrics"]
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典格式。"""
        return self._config.copy()
    
    def update(self, updates: Dict[str, Any]) -> None:
        """更新配置。"""
        for key, value in updates.items():
            if key in self._config:
                if isinstance(value, dict) and isinstance(self._config[key], dict):
                    self._config[key].update(value)
                else:
                    self._config[key] = value


def load_config_from_file(config_path: str) -> ObservabilityConfig:
    """从配置文件加载配置。
    
    Args:
        config_path: 配置文件路径
        
    Returns:
        观测性配置实例
    """
    import yaml
    
    if not os.path.exists(config_path):
        return ObservabilityConfig()
    
    with open(config_path, "r", encoding="utf-8") as f:
        config_dict = yaml.safe_load(f) or {}
    
    return ObservabilityConfig(config_dict)


def save_config_to_file(config: ObservabilityConfig, config_path: str) -> None:
    """保存配置到文件。
    
    Args:
        config: 观测性配置实例
        config_path: 配置文件路径
    """
    import yaml
    
    os.makedirs(os.path.dirname(config_path), exist_ok=True)
    
    with open(config_path, "w", encoding="utf-8") as f:
        yaml.dump(config.to_dict(), f, default_flow_style=False, allow_unicode=True)


def get_default_config() -> ObservabilityConfig:
    """获取默认配置。"""
    return ObservabilityConfig({
        "opentelemetry": {
            "enabled": True,
            "service_name": "harness-engineering",
            "endpoint": "localhost:4317",
            "timeout": 30,
            "batch_size": 512,
        },
        "mermaid": {
            "enabled": True,
            "theme": "default",
            "flowchart": {
                "use_max_width": True,
                "html_labels": True,
                "curve": "basis",
            },
            "sequence_diagram": {
                "mirror_actors": False,
                "activation_width": 10,
            },
        },
        "report": {
            "enabled": True,
            "include_artifacts": False,
            "enable_tracing": True,
            "enable_mermaid": True,
            "max_events": 1000,
            "max_llm_calls": 100,
        },
        "metrics": {
            "enabled": True,
            "export_interval": 30,
            "buckets": {
                "task_duration": [0.1, 1, 5, 10, 30, 60, 300, 600],
                "gate_duration": [0.1, 1, 5, 10, 30],
                "llm_cost": [0.001, 0.01, 0.1, 0.5, 1, 5, 10],
            },
        },
    })


def create_sample_config_file(config_path: str) -> None:
    """创建示例配置文件。
    
    Args:
        config_path: 配置文件路径
    """
    sample_config = """# Harness Engineering 观测性配置

# OpenTelemetry 配置
opentelemetry:
  enabled: true
  service_name: "harness-engineering"
  endpoint: "localhost:4317"
  timeout: 30
  batch_size: 512

# Mermaid 图配置
mermaid:
  enabled: true
  theme: "default"
  flowchart:
    use_max_width: true
    html_labels: true
    curve: "basis"
  sequence_diagram:
    mirror_actors: false
    activation_width: 10

# 报告配置
report:
  enabled: true
  include_artifacts: false
  enable_tracing: true
  enable_mermaid: true
  max_events: 1000
  max_llm_calls: 100

# 指标配置
metrics:
  enabled: true
  export_interval: 30
  buckets:
    task_duration: [0.1, 1, 5, 10, 30, 60, 300, 600]
    gate_duration: [0.1, 1, 5, 10, 30]
    llm_cost: [0.001, 0.01, 0.1, 0.5, 1, 5, 10]
"""
    
    os.makedirs(os.path.dirname(config_path), exist_ok=True)
    with open(config_path, "w", encoding="utf-8") as f:
        f.write(sample_config)


# 全局配置实例
_global_config: Optional[ObservabilityConfig] = None


def get_config() -> ObservabilityConfig:
    """获取全局配置实例。"""
    global _global_config
    if _global_config is None:
        # 尝试从默认路径加载配置
        default_config_path = os.path.join(
            os.path.dirname(__file__), "..", "..", "config", "observability.yaml"
        )
        _global_config = load_config_from_file(default_config_path)
    return _global_config


def set_config(config: ObservabilityConfig) -> None:
    """设置全局配置实例。"""
    global _global_config
    _global_config = config