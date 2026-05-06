#!/usr/bin/env python3
"""观测性功能设置脚本 —— Route C：观测性升级。

配置 OpenTelemetry 追踪、Mermaid 图生成和观测性报告功能。
"""

import argparse
import os
import sys
from pathlib import Path

# 确保能导入项目模块
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "src"))

from harness.observability import setup_tracing, setup_metrics, setup_logging


def setup_opentelemetry(endpoint: str = None, enable: bool = True) -> None:
    """设置 OpenTelemetry 追踪。
    
    Args:
        endpoint: OTLP 端点地址，如 "localhost:4317"
        enable: 是否启用追踪
    """
    print("🔍 设置 OpenTelemetry 追踪...")
    
    if not enable:
        print("  追踪功能已禁用")
        return
    
    # 从环境变量获取配置
    endpoint = endpoint or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "localhost:4317")
    service_name = os.getenv("OTEL_SERVICE_NAME", "harness-engineering")
    
    try:
        setup_tracing(
            service_name=service_name,
            endpoint=endpoint,
            enable=True,
        )
        print(f"✅ OpenTelemetry 追踪已启用")
        print(f"   服务名称: {service_name}")
        print(f"   端点地址: {endpoint}")
    except Exception as e:
        print(f"❌ OpenTelemetry 设置失败: {e}")
        print("   追踪功能将降级为 NoOp")


def setup_mermaid_support() -> None:
    """设置 Mermaid 图生成支持。"""
    print("📊 设置 Mermaid 图生成支持...")
    
    try:
        # 检查 mermaid 包是否可用
        import mermaid
        print("✅ Mermaid 支持已启用")
        
        # 创建 Mermaid 配置示例
        config_dir = Path("config") / "observability"
        config_dir.mkdir(parents=True, exist_ok=True)
        
        mermaid_config = config_dir / "mermaid_config.yaml"
        if not mermaid_config.exists():
            mermaid_config.write_text("""# Mermaid 图配置

theme: default
flowchart:
  useMaxWidth: true
  htmlLabels: true
  curve: basis

sequenceDiagram:
  mirrorActors: false
  activationWidth: 10

classDiagram:
  useMaxWidth: true
""", encoding="utf-8")
            print(f"✅ Mermaid 配置文件已创建: {mermaid_config}")
        
    except ImportError:
        print("⚠️  Mermaid 包未安装，图生成功能将降级为基本文本")
        print("   运行: pip install mermaid")


def setup_metrics_collection() -> None:
    """设置指标收集。"""
    print("📈 设置指标收集...")
    
    try:
        setup_metrics(enable=True)
        print("✅ 指标收集已启用")
        
        # 创建指标配置
        metrics_config = Path("config") / "observability" / "metrics_config.yaml"
        metrics_config.parent.mkdir(parents=True, exist_ok=True)
        
        if not metrics_config.exists():
            metrics_config.write_text("""# 观测性指标配置

# 任务相关指标
task_metrics:
  - name: task_duration_seconds
    description: "任务执行总时长"
    type: histogram
    buckets: [0.1, 1, 5, 10, 30, 60, 300, 600]
    
  - name: task_cost_usd
    description: "任务总成本"
    type: histogram
    buckets: [0.001, 0.01, 0.1, 0.5, 1, 5, 10]
    
  - name: llm_calls_total
    description: "LLM调用总次数"
    type: counter
    
  - name: llm_tokens_total
    description: "LLM tokens总数"
    type: counter

# Gate相关指标
gate_metrics:
  - name: gate_duration_seconds
    description: "Gate执行时长"
    type: histogram
    buckets: [0.1, 1, 5, 10, 30]
    
  - name: gate_success_total
    description: "Gate成功次数"
    type: counter
    
  - name: gate_failure_total
    description: "Gate失败次数"
    type: counter
""", encoding="utf-8")
            print(f"✅ 指标配置文件已创建: {metrics_config}")
            
    except Exception as e:
        print(f"❌ 指标收集设置失败: {e}")


def setup_logging_integration() -> None:
    """设置日志集成。"""
    print("📝 设置日志集成...")
    
    try:
        setup_logging(level="INFO", enable_structured=True)
        print("✅ 结构化日志已启用")
        
        # 创建日志配置
        log_config = Path("config") / "observability" / "logging_config.yaml"
        log_config.parent.mkdir(parents=True, exist_ok=True)
        
        if not log_config.exists():
            log_config.write_text("""# 观测性日志配置

# 日志级别
level: INFO

# 日志格式
format: json

# 日志字段
fields:
  service: harness-engineering
  version: 0.1.0
  environment: development

# 结构化日志字段
structured_fields:
  - task_id
  - gate
  - agent
  - event_kind
  - llm_model
  - cost_usd
  - duration_ms

# 日志输出
handlers:
  - type: console
    level: INFO
    
  - type: file
    filename: var/logs/harness.log
    level: DEBUG
    max_size: 100MB
    backup_count: 5
""", encoding="utf-8")
            print(f"✅ 日志配置文件已创建: {log_config}")
            
    except Exception as e:
        print(f"❌ 日志集成设置失败: {e}")


def create_example_report() -> None:
    """创建示例报告。"""
    print("📋 创建示例观测性报告...")
    
    example_dir = Path("docs") / "examples" / "observability"
    example_dir.mkdir(parents=True, exist_ok=True)
    
    example_report = example_dir / "sample_report.md"
    if not example_report.exists():
        example_report.write_text("""# 任务观测性报告示例

## 概览

| 字段 | 值 |
|---|---|
| task_id | `demo-task-001` |
| title | 示例任务 |
| status | **DONE** |
| current_gate | `G8_Deliver` |
| 总耗时 | 45.2秒 |
| LLM调用次数 | 12（其中缓存命中 3） |
| tokens_in 合计 | 15,234 |
| tokens_out 合计 | 8,567 |
| 总成本 | $0.0234 |
| 任务预算 | $0.0500 |

## Gate 执行流程图 (Mermaid)

```mermaid
flowchart TD
    Start --> G0_Intake
    G0_Intake --> G1_Plan
    G1_Plan --> G2_Arch
    G2_Arch --> G3_Gen
    G3_Gen --> G4_LintBuild
    G4_LintBuild --> G5_Review
    G5_Review --> G6_Security
    G6_Security --> G7_Test
    G7_Test --> G8_Deliver
    G8_Deliver --> End
    
    classDef passed fill:#4CAF50,color:white,stroke:#388E3C
    classDef failed fill:#F44336,color:white,stroke:#D32F2F
    classDef completed fill:#2196F3,color:white,stroke:#1976D2
    classDef start fill:#FF9800,color:white,stroke:#F57C00
    classDef end fill:#9C27B0,color:white,stroke:#7B1FA2
    
    class Start start
    class End end
    class G0_Intake,G1_Plan,G2_Arch,G3_Gen,G4_LintBuild,G5_Review,G6_Security,G7_Test,G8_Deliver passed
```

## OpenTelemetry 追踪信息

### 追踪概览

- 总执行时间：45.2秒
- LLM调用时间：12.8秒 (28.3%)
- 事件数量：89个
- LLM调用次数：12次

### 性能瓶颈分析

| Gate | 耗时(秒) | 占比 |
|---|---|---:|
| `G3_Gen` | 15.2 | 33.6% |
| `G2_Arch` | 8.7 | 19.2% |
| `G5_Review` | 6.3 | 13.9% |
| `G7_Test` | 5.1 | 11.3% |
| `G6_Security` | 4.2 | 9.3% |
| `G4_LintBuild` | 3.1 | 6.9% |
| `G1_Plan` | 1.8 | 4.0% |
| `G0_Intake` | 0.8 | 1.8% |

## 使用说明

### 生成报告

```bash
# 基本报告
he task report <task_id>

# 包含artifact内容
he task report <task_id> --include-artifacts

# 输出到文件
he task report <task_id> --output docs/reports/task-001.md

# 禁用追踪
he task report <task_id> --no-tracing
```

### 环境变量配置

```bash
# OpenTelemetry 配置
export OTEL_SERVICE_NAME="harness-engineering"
export OTEL_EXPORTER_OTLP_ENDPOINT="localhost:4317"

# 观测性配置
export HARNESS_OBSERVABILITY_ENABLED="true"
export HARNESS_METRICS_ENABLED="true"
export HARNESS_TRACING_ENABLED="true"
```
""", encoding="utf-8")
        print(f"✅ 示例报告已创建: {example_report}")


def main() -> None:
    """主函数。"""
    parser = argparse.ArgumentParser(description="设置观测性功能")
    parser.add_argument("--otel-endpoint", help="OpenTelemetry 端点地址")
    parser.add_argument("--disable-tracing", action="store_true", help="禁用追踪")
    parser.add_argument("--skip-metrics", action="store_true", help="跳过指标设置")
    parser.add_argument("--skip-logs", action="store_true", help="跳过日志设置")
    parser.add_argument("--create-example", action="store_true", help="创建示例报告")
    
    args = parser.parse_args()
    
    print("🚀 开始设置观测性功能 (Route C)...")
    print("=" * 60)
    
    # 设置各项功能
    setup_opentelemetry(
        endpoint=args.otel_endpoint,
        enable=not args.disable_tracing,
    )
    print()
    
    setup_mermaid_support()
    print()
    
    if not args.skip_metrics:
        setup_metrics_collection()
        print()
    
    if not args.skip_logs:
        setup_logging_integration()
        print()
    
    if args.create_example:
        create_example_report()
        print()
    
    print("=" * 60)
    print("✅ 观测性功能设置完成！")
    print()
    print("📋 使用说明:")
    print("   he task report <task_id>           # 生成观测性报告")
    print("   he task report <task_id> --output   # 输出到文件")
    print("   he task report <task_id> --include-artifacts  # 包含artifact内容")
    print()
    print("🔧 环境配置:")
    print("   export OTEL_SERVICE_NAME=harness-engineering")
    print("   export OTEL_EXPORTER_OTLP_ENDPOINT=localhost:4317")


if __name__ == "__main__":
    main()