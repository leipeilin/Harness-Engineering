# Route C：观测性升级

## 概述

Route C 观测性升级为 Harness Engineering 系统提供了全面的可观测性能力，包括：

- **OpenTelemetry 分布式追踪**：端到端的任务执行追踪
- **Mermaid 图生成**：Gate 流程可视化、Agent 交互时序图
- **观测性报告**：综合的任务执行分析和性能洞察
- **配置管理**：灵活的观测性功能配置

## 功能特性

### 1. OpenTelemetry 追踪

#### 核心功能
- 任务执行全链路追踪
- Gate 执行状态和耗时监控
- Agent 执行性能分析
- LLM 调用追踪和成本分析

#### 配置示例
```yaml
# config/observability.yaml
opentelemetry:
  enabled: true
  service_name: "harness-engineering"
  endpoint: "localhost:4317"
  timeout: 30
  batch_size: 512
```

#### 使用方式
```python
from harness.observability import setup_tracing, get_tracer, trace_span

# 设置追踪
setup_tracing(service_name="my-service", endpoint="localhost:4317")

# 使用追踪器
tracer = get_tracer("my-tracer")
with tracer.start_as_current_span("my-operation") as span:
    span.set_attribute("key", "value")
    # 执行操作

# 使用装饰器
@trace_span("my-function", {"function.name": "my_function"})
def my_function():
    pass
```

### 2. Mermaid 图生成

#### 支持图表类型
- **流程图**：Gate 执行流程可视化
- **时序图**：Agent 交互时序分析
- **饼图**：Gate 耗时分布统计
- **综合仪表板**：多图表整合展示

#### 使用示例
```python
from harness.observability import (
    generate_gate_flowchart,
    generate_sequence_diagram,
    generate_gate_statistics_chart,
    generate_comprehensive_dashboard,
    export_mermaid_to_file
)

# 生成流程图
flowchart = generate_gate_flowchart(events)
print(flowchart)

# 生成时序图
sequence_diagram = generate_sequence_diagram(events)
print(sequence_diagram)

# 生成综合仪表板
dashboard = generate_comprehensive_dashboard(events)
print(dashboard)

# 导出为 HTML
export_mermaid_to_file(flowchart, "output.html", "Gate 流程图")
```

### 3. CLI 报告命令

#### 新增命令
```bash
# 生成任务观测性报告
he task report <task_id>

# 包含 artifact 内容
he task report <task_id> --include-artifacts

# 输出到文件
he task report <task_id> --output report.md

# 禁用追踪
he task report <task_id> --no-tracing
```

#### 报告内容
- 任务概览信息
- Gate 执行流程图（Mermaid）
- OpenTelemetry 追踪信息
- LLM 调用统计和成本分析
- 性能瓶颈分析
- 关键事件时间线

### 4. 配置管理

#### 配置结构
```yaml
# 观测性配置示例
opentelemetry:
  enabled: true
  service_name: "harness-engineering"
  endpoint: "localhost:4317"

mermaid:
  enabled: true
  theme: "default"
  flowchart:
    use_max_width: true
    html_labels: true

report:
  enabled: true
  include_artifacts: false
  enable_tracing: true
  enable_mermaid: true

metrics:
  enabled: true
  export_interval: 30
```

#### 配置 API
```python
from harness.observability import get_config, ObservabilityConfig

# 获取配置
config = get_config()
print(config.opentelemetry_enabled)
print(config.mermaid_enabled)

# 创建自定义配置
custom_config = ObservabilityConfig({
    "opentelemetry": {"enabled": False},
    "mermaid": {"enabled": True}
})
```

## 快速开始

### 1. 安装依赖
```bash
pip install opentelemetry-api opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
```

### 2. 设置环境变量
```bash
export OTEL_SERVICE_NAME="harness-engineering"
export OTEL_EXPORTER_OTLP_ENDPOINT="localhost:4317"
export MERMAID_ENABLED="true"
export REPORT_ENABLED="true"
```

### 3. 运行测试
```bash
# 运行观测性功能测试
python scripts/test_observability.py

# 生成测试报告
python scripts/test_observability.py --output test_report.md
```

### 4. 使用观测性功能
```bash
# 生成任务报告
he task report demo-task-001

# 设置观测性功能
python scripts/setup_observability.py

# 创建示例配置
python scripts/setup_observability.py --create-example
```

## 架构设计

### 模块结构
```
src/harness/observability/
├── __init__.py          # 模块入口
├── config.py            # 配置管理
├── tracing.py           # OpenTelemetry 追踪
├── mermaid.py           # Mermaid 图生成
└── metrics.py           # 指标收集（预留）
```

### 数据流
1. **任务执行** → 生成事件数据
2. **事件处理** → 记录到追踪系统
3. **报告生成** → 整合追踪数据和 Mermaid 图
4. **可视化展示** → 生成 Markdown 报告

## 高级功能

### 自定义追踪
```python
from harness.observability import record_task_event, record_gate_execution

# 记录自定义事件
record_task_event(
    task_id="task-001",
    event_type="custom_operation",
    attributes={"operation": "data_processing", "duration_ms": 150}
)

# 记录 Gate 执行
record_gate_execution(
    task_id="task-001",
    gate="G1_Plan",
    status="completed",
    duration_ms=2500
)
```

### 性能分析
```python
from harness.observability import generate_trace_summary

# 生成追踪摘要
summary = generate_trace_summary(events)
print(f"总事件数: {summary['total_events']}")
print(f"总耗时: {summary['total_duration_seconds']:.2f}秒")
print(f"LLM 调用次数: {summary['llm_calls']}")
print(f"总成本: ${summary['total_cost_usd']:.4f}")
```

### 集成测试
```python
# 测试脚本示例
from scripts.test_observability import (
    test_opentelemetry_tracing,
    test_mermaid_generation,
    test_config_management
)

# 运行测试
assert test_opentelemetry_tracing()
assert test_mermaid_generation()
assert test_config_management()
```

## 故障排除

### 常见问题

1. **OpenTelemetry 连接失败**
   - 检查 OTLP 端点是否可达
   - 验证服务名称配置
   - 查看网络连接状态

2. **Mermaid 图生成异常**
   - 验证事件数据结构
   - 检查 Mermaid 配置参数
   - 查看浏览器兼容性

3. **报告生成失败**
   - 确认任务 ID 存在
   - 检查事件数据完整性
   - 验证权限设置

### 调试模式
```bash
# 启用调试日志
export OTEL_LOG_LEVEL=DEBUG
export HARNESS_DEBUG=true

# 运行测试
python scripts/test_observability.py
```

## 扩展开发

### 添加新追踪类型
```python
# 在 tracing.py 中添加新函数
def record_custom_event(task_id: str, event_type: str, **kwargs):
    tracer = get_tracer()
    with tracer.start_as_current_span(f"custom.{event_type}") as span:
        span.set_attribute("task.id", task_id)
        for key, value in kwargs.items():
            span.set_attribute(f"custom.{key}", str(value))
```

### 添加新图表类型
```python
# 在 mermaid.py 中添加新函数
def generate_custom_chart(events: list) -> str:
    # 实现自定义图表逻辑
    return "graph TD\n    A --> B"
```

## 性能考虑

### 优化建议
- 使用批量事件处理减少追踪开销
- 配置合适的采样率避免数据过载
- 使用缓存机制优化图表生成性能
- 设置合理的追踪数据保留策略

### 资源监控
- 监控追踪数据存储使用量
- 跟踪 Mermaid 图生成性能
- 定期清理临时文件
- 优化报告生成的内存使用

## 相关文档

- [OpenTelemetry 官方文档](https://opentelemetry.io/docs/)
- [Mermaid 语法指南](https://mermaid.js.org/syntax/flowchart.html)
- [观测性最佳实践](docs/best-practices/observability.md)
- [性能优化指南](docs/performance/optimization.md)

---

**Route C 观测性升级**为 Harness Engineering 系统提供了企业级的可观测性能力，帮助团队更好地理解系统行为、优化性能并快速定位问题。