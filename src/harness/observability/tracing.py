"""OpenTelemetry 追踪功能 —— Route C：观测性升级。

提供分布式追踪、性能分析和观测性数据收集功能。
"""

import functools
import os
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Optional, Union

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource


class TracerManager:
    """OpenTelemetry 追踪管理器。"""
    
    def __init__(self, service_name: str = "harness-engineering", endpoint: str = None):
        self.service_name = service_name
        self.endpoint = endpoint or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "localhost:4317")
        self._tracer_provider = None
        self._initialized = False
    
    def setup(self, enable: bool = True) -> None:
        """设置追踪系统。
        
        Args:
            enable: 是否启用追踪
        """
        if not enable:
            # 使用 NoOp TracerProvider
            trace.set_tracer_provider(trace.NoOpTracerProvider())
            self._initialized = True
            return
        
        try:
            # 创建资源
            resource = Resource.create({
                "service.name": self.service_name,
                "service.version": "0.1.0",
                "deployment.environment": os.getenv("ENVIRONMENT", "development"),
            })
            
            # 创建 TracerProvider
            self._tracer_provider = TracerProvider(resource=resource)
            
            # 配置 OTLP 导出器
            exporter = OTLPSpanExporter(
                endpoint=f"http://{self.endpoint}/v1/traces",
            )
            
            # 添加批处理处理器
            span_processor = BatchSpanProcessor(exporter)
            self._tracer_provider.add_span_processor(span_processor)
            
            # 设置全局 TracerProvider
            trace.set_tracer_provider(self._tracer_provider)
            self._initialized = True
            
            print(f"✅ OpenTelemetry 追踪已启用: {self.service_name} -> {self.endpoint}")
            
        except Exception as e:
            print(f"❌ OpenTelemetry 设置失败: {e}")
            trace.set_tracer_provider(trace.NoOpTracerProvider())
            self._initialized = True
    
    def get_tracer(self, name: str = None) -> trace.Tracer:
        """获取追踪器。
        
        Args:
            name: 追踪器名称
            
        Returns:
            OpenTelemetry 追踪器
        """
        if not self._initialized:
            self.setup()
        
        tracer_name = name or self.service_name
        return trace.get_tracer(tracer_name)
    
    def shutdown(self) -> None:
        """关闭追踪系统。"""
        if self._tracer_provider:
            self._tracer_provider.shutdown()


# 全局追踪管理器实例
_tracer_manager: Optional[TracerManager] = None


def setup_tracing(service_name: str = "harness-engineering", endpoint: str = None, enable: bool = True) -> None:
    """设置全局追踪系统。
    
    Args:
        service_name: 服务名称
        endpoint: OTLP 端点地址
        enable: 是否启用追踪
    """
    global _tracer_manager
    _tracer_manager = TracerManager(service_name, endpoint)
    _tracer_manager.setup(enable)


def get_tracer(name: str = None) -> trace.Tracer:
    """获取追踪器。
    
    Args:
        name: 追踪器名称
        
    Returns:
        OpenTelemetry 追踪器
    """
    global _tracer_manager
    if _tracer_manager is None:
        setup_tracing()
    return _tracer_manager.get_tracer(name)


def trace_span(name: str, attributes: Dict[str, Any] = None) -> Callable:
    """追踪 span 装饰器。
    
    Args:
        name: span 名称
        attributes: span 属性
        
    Returns:
        装饰器函数
    """
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            tracer = get_tracer()
            with tracer.start_as_current_span(name, attributes=attributes) as span:
                if attributes:
                    for key, value in attributes.items():
                        span.set_attribute(key, str(value))
                
                # 记录函数开始时间
                start_time = time.time()
                
                try:
                    result = func(*args, **kwargs)
                    
                    # 记录成功执行
                    span.set_attribute("function.duration_ms", (time.time() - start_time) * 1000)
                    span.set_attribute("function.status", "success")
                    
                    return result
                    
                except Exception as e:
                    # 记录错误信息
                    span.set_attribute("function.status", "error")
                    span.set_attribute("error.message", str(e))
                    span.set_attribute("error.type", type(e).__name__)
                    span.record_exception(e)
                    raise
        
        return wrapper
    return decorator


@contextmanager
def create_span(name: str, attributes: Dict[str, Any] = None):
    """创建追踪 span 的上下文管理器。
    
    Args:
        name: span 名称
        attributes: span 属性
        
    Yields:
        当前 span
    """
    tracer = get_tracer()
    with tracer.start_as_current_span(name, attributes=attributes) as span:
        if attributes:
            for key, value in attributes.items():
                span.set_attribute(key, str(value))
        
        start_time = time.time()
        
        try:
            yield span
            
            # 记录成功执行
            span.set_attribute("span.duration_ms", (time.time() - start_time) * 1000)
            span.set_attribute("span.status", "success")
            
        except Exception as e:
            # 记录错误信息
            span.set_attribute("span.status", "error")
            span.set_attribute("error.message", str(e))
            span.set_attribute("error.type", type(e).__name__)
            span.record_exception(e)
            raise


def record_task_event(task_id: str, event_type: str, attributes: Dict[str, Any] = None) -> None:
    """记录任务事件到追踪系统。
    
    Args:
        task_id: 任务 ID
        event_type: 事件类型
        attributes: 事件属性
    """
    tracer = get_tracer()
    with tracer.start_as_current_span(f"task.{event_type}") as span:
        span.set_attribute("task.id", task_id)
        span.set_attribute("event.type", event_type)
        
        if attributes:
            for key, value in attributes.items():
                span.set_attribute(f"event.{key}", str(value))


def record_gate_execution(task_id: str, gate: str, status: str, duration_ms: float = None) -> None:
    """记录 Gate 执行信息到追踪系统。
    
    Args:
        task_id: 任务 ID
        gate: Gate 名称
        status: 执行状态 ("started", "completed", "passed", "failed")
        duration_ms: 执行时长（毫秒）
    """
    tracer = get_tracer()
    with tracer.start_as_current_span(f"gate.{gate}") as span:
        span.set_attribute("task.id", task_id)
        span.set_attribute("gate.name", gate)
        span.set_attribute("gate.status", status)
        
        if duration_ms is not None:
            span.set_attribute("gate.duration_ms", duration_ms)


def record_llm_call(
    task_id: str, 
    model: str, 
    prompt_tokens: int, 
    completion_tokens: int,
    duration_ms: float,
    cost_usd: float = None
) -> None:
    """记录 LLM 调用信息到追踪系统。
    
    Args:
        task_id: 任务 ID
        model: LLM 模型名称
        prompt_tokens: 输入 tokens
        completion_tokens: 输出 tokens
        duration_ms: 调用时长（毫秒）
        cost_usd: 调用成本（美元）
    """
    tracer = get_tracer()
    with tracer.start_as_current_span("llm.call") as span:
        span.set_attribute("task.id", task_id)
        span.set_attribute("llm.model", model)
        span.set_attribute("llm.prompt_tokens", prompt_tokens)
        span.set_attribute("llm.completion_tokens", completion_tokens)
        span.set_attribute("llm.duration_ms", duration_ms)
        
        if cost_usd is not None:
            span.set_attribute("llm.cost_usd", cost_usd)


def record_agent_execution(
    task_id: str, 
    agent: str, 
    gate: str, 
    status: str, 
    duration_ms: float = None
) -> None:
    """记录 Agent 执行信息到追踪系统。
    
    Args:
        task_id: 任务 ID
        agent: Agent 名称
        gate: Gate 名称
        status: 执行状态
        duration_ms: 执行时长（毫秒）
    """
    tracer = get_tracer()
    with tracer.start_as_current_span(f"agent.{agent}") as span:
        span.set_attribute("task.id", task_id)
        span.set_attribute("agent.name", agent)
        span.set_attribute("gate.name", gate)
        span.set_attribute("agent.status", status)
        
        if duration_ms is not None:
            span.set_attribute("agent.duration_ms", duration_ms)


def generate_trace_summary(events: list) -> Dict[str, Any]:
    """生成追踪摘要信息。
    
    Args:
        events: 任务事件列表
        
    Returns:
        追踪摘要字典
    """
    if not events:
        return {"total_events": 0, "total_duration": 0}
    
    # 计算总时长
    first_event = events[0].get("created_at")
    last_event = events[-1].get("created_at")
    total_duration = (last_event - first_event).total_seconds() if first_event and last_event else 0
    
    # 统计事件类型
    event_counts = {}
    for e in events:
        kind = e.get("kind", "unknown")
        event_counts[kind] = event_counts.get(kind, 0) + 1
    
    # 统计 Gate 执行情况
    gate_stats = {}
    gate_events = [e for e in events if e.get("gate")]
    for e in gate_events:
        gate = e["gate"]
        if gate not in gate_stats:
            gate_stats[gate] = {"events": 0, "status": "unknown"}
        gate_stats[gate]["events"] += 1
        
        # 更新 Gate 状态
        if e.get("kind") == "agent_end":
            payload = e.get("payload", {})
            if isinstance(payload, dict):
                verdict = payload.get("verdict")
                if verdict == "pass":
                    gate_stats[gate]["status"] = "passed"
                elif verdict == "fail":
                    gate_stats[gate]["status"] = "failed"
    
    # 统计 LLM 调用
    llm_calls = [e for e in events if e.get("kind") == "llm_call"]
    total_tokens = sum(e.get("payload", {}).get("total_tokens", 0) for e in llm_calls)
    total_cost = sum(e.get("payload", {}).get("cost_usd", 0) for e in llm_calls)
    
    return {
        "total_events": len(events),
        "total_duration_seconds": total_duration,
        "event_types": event_counts,
        "gate_stats": gate_stats,
        "llm_calls": len(llm_calls),
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost,
    }