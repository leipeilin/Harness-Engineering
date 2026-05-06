#!/usr/bin/env python3
"""观测性功能测试脚本 —— Route C：观测性升级验证。

测试 OpenTelemetry 追踪、Mermaid 图生成和报告功能的集成效果。
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# 确保能导入项目模块
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "src"))

from harness.observability import (
    setup_tracing,
    get_tracer,
    trace_span,
    generate_gate_flowchart,
    generate_sequence_diagram,
    generate_gate_statistics_chart,
    generate_comprehensive_dashboard,
    export_mermaid_to_file,
    ObservabilityConfig,
    get_config,
)


def create_sample_events() -> list:
    """创建示例事件数据用于测试。"""
    base_time = datetime.now(timezone.utc)
    
    events = [
        {
            "id": "event-001",
            "task_id": "test-task-001",
            "kind": "task_start",
            "created_at": base_time,
            "gate": None,
            "agent": None,
            "payload": {"title": "测试任务"},
        },
        {
            "id": "event-002",
            "task_id": "test-task-001",
            "kind": "gate_enter",
            "created_at": base_time.replace(second=1),
            "gate": "G0_Intake",
            "agent": None,
            "payload": None,
        },
        {
            "id": "event-003",
            "task_id": "test-task-001",
            "kind": "agent_start",
            "created_at": base_time.replace(second=2),
            "gate": "G0_Intake",
            "agent": "intake_agent",
            "payload": {"input": "用户需求"},
        },
        {
            "id": "event-004",
            "task_id": "test-task-001",
            "kind": "agent_end",
            "created_at": base_time.replace(second=8),
            "gate": "G0_Intake",
            "agent": "intake_agent",
            "payload": {"verdict": "pass", "output": "需求分析完成"},
        },
        {
            "id": "event-005",
            "task_id": "test-task-001",
            "kind": "gate_exit",
            "created_at": base_time.replace(second=9),
            "gate": "G0_Intake",
            "agent": None,
            "payload": None,
        },
        {
            "id": "event-006",
            "task_id": "test-task-001",
            "kind": "gate_enter",
            "created_at": base_time.replace(second=10),
            "gate": "G1_Plan",
            "agent": None,
            "payload": None,
        },
        {
            "id": "event-007",
            "task_id": "test-task-001",
            "kind": "agent_start",
            "created_at": base_time.replace(second=11),
            "gate": "G1_Plan",
            "agent": "plan_agent",
            "payload": {"input": "需求文档"},
        },
        {
            "id": "event-008",
            "task_id": "test-task-001",
            "kind": "llm_call",
            "created_at": base_time.replace(second=12),
            "gate": "G1_Plan",
            "agent": "plan_agent",
            "payload": {
                "model": "gpt-4",
                "prompt_tokens": 120,
                "completion_tokens": 80,
                "total_tokens": 200,
                "cost_usd": 0.002,
                "duration_ms": 2500,
            },
        },
        {
            "id": "event-009",
            "task_id": "test-task-001",
            "kind": "agent_end",
            "created_at": base_time.replace(second=15),
            "gate": "G1_Plan",
            "agent": "plan_agent",
            "payload": {"verdict": "pass", "output": "计划制定完成"},
        },
        {
            "id": "event-010",
            "task_id": "test-task-001",
            "kind": "gate_exit",
            "created_at": base_time.replace(second=16),
            "gate": "G1_Plan",
            "agent": None,
            "payload": None,
        },
        {
            "id": "event-011",
            "task_id": "test-task-001",
            "kind": "gate_enter",
            "created_at": base_time.replace(second=17),
            "gate": "G2_Arch",
            "agent": None,
            "payload": None,
        },
        {
            "id": "event-012",
            "task_id": "test-task-001",
            "kind": "agent_start",
            "created_at": base_time.replace(second=18),
            "gate": "G2_Arch",
            "agent": "arch_agent",
            "payload": {"input": "架构设计"},
        },
        {
            "id": "event-013",
            "task_id": "test-task-001",
            "kind": "agent_end",
            "created_at": base_time.replace(second=25),
            "gate": "G2_Arch",
            "agent": "arch_agent",
            "payload": {"verdict": "fail", "output": "架构设计失败"},
        },
        {
            "id": "event-014",
            "task_id": "test-task-001",
            "kind": "gate_exit",
            "created_at": base_time.replace(second=26),
            "gate": "G2_Arch",
            "agent": None,
            "payload": None,
        },
        {
            "id": "event-015",
            "task_id": "test-task-001",
            "kind": "task_end",
            "created_at": base_time.replace(second=27),
            "gate": None,
            "agent": None,
            "payload": {"status": "failed", "reason": "架构设计失败"},
        },
    ]
    
    return events


def test_opentelemetry_tracing() -> bool:
    """测试 OpenTelemetry 追踪功能。"""
    print("🔍 测试 OpenTelemetry 追踪功能...")
    
    try:
        # 设置追踪
        setup_tracing(service_name="test-harness", endpoint="localhost:4317", enable=True)
        
        # 测试追踪器获取
        tracer = get_tracer("test-tracer")
        
        # 测试 span 创建
        with tracer.start_as_current_span("test-span") as span:
            span.set_attribute("test.attribute", "test-value")
            span.add_event("test-event", {"key": "value"})
        
        # 测试装饰器
        @trace_span("test-function", {"function.name": "test_function"})
        def test_function():
            time.sleep(0.1)
            return "success"
        
        result = test_function()
        assert result == "success"
        
        print("✅ OpenTelemetry 追踪功能测试通过")
        return True
        
    except Exception as e:
        print(f"❌ OpenTelemetry 追踪功能测试失败: {e}")
        return False


def test_mermaid_generation() -> bool:
    """测试 Mermaid 图生成功能。"""
    print("📊 测试 Mermaid 图生成功能...")
    
    try:
        events = create_sample_events()
        
        # 测试流程图生成
        flowchart = generate_gate_flowchart(events)
        assert "flowchart TD" in flowchart
        assert "G0_Intake" in flowchart
        assert "G1_Plan" in flowchart
        assert "G2_Arch" in flowchart
        
        # 测试时序图生成
        sequence_diagram = generate_sequence_diagram(events)
        assert "sequenceDiagram" in sequence_diagram
        assert "intake_agent" in sequence_diagram
        assert "plan_agent" in sequence_diagram
        
        # 测试饼图生成
        pie_chart = generate_gate_statistics_chart(events)
        assert "pie title" in pie_chart
        
        # 测试综合仪表板
        dashboard = generate_comprehensive_dashboard(events)
        assert "综合观测性仪表板" in dashboard
        
        # 测试文件导出
        output_path = Path("test_output") / "mermaid_test.html"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        export_mermaid_to_file(flowchart, str(output_path), "测试流程图")
        assert output_path.exists()
        
        # 清理测试文件
        output_path.unlink()
        
        print("✅ Mermaid 图生成功能测试通过")
        return True
        
    except Exception as e:
        print(f"❌ Mermaid 图生成功能测试失败: {e}")
        return False


def test_config_management() -> bool:
    """测试配置管理功能。"""
    print("⚙️  测试配置管理功能...")
    
    try:
        # 测试默认配置
        config = ObservabilityConfig()
        assert config.opentelemetry_enabled == True
        assert config.mermaid_enabled == True
        assert config.report_enabled == True
        
        # 测试配置获取
        opentelemetry_config = config.get_opentelemetry_config()
        assert "service_name" in opentelemetry_config
        
        mermaid_config = config.get_mermaid_config()
        assert "theme" in mermaid_config
        
        # 测试配置更新
        config.update({"opentelemetry": {"enabled": False}})
        assert config.opentelemetry_enabled == False
        
        # 测试全局配置
        global_config = get_config()
        assert isinstance(global_config, ObservabilityConfig)
        
        print("✅ 配置管理功能测试通过")
        return True
        
    except Exception as e:
        print(f"❌ 配置管理功能测试失败: {e}")
        return False


def test_integration() -> bool:
    """测试集成功能。"""
    print("🔗 测试集成功能...")
    
    try:
        events = create_sample_events()
        
        # 在追踪 span 中生成 Mermaid 图
        tracer = get_tracer("integration-test")
        with tracer.start_as_current_span("generate-mermaid-dashboard") as span:
            span.set_attribute("task.id", "test-task-001")
            span.set_attribute("event.count", len(events))
            
            # 生成综合仪表板
            dashboard = generate_comprehensive_dashboard(events)
            
            span.set_attribute("dashboard.size", len(dashboard))
            span.add_event("dashboard-generated", {"content_type": "markdown"})
        
        # 验证集成结果
        assert "Gate 执行流程图" in dashboard
        assert "Agent 交互时序图" in dashboard
        assert "Gate 耗时分布图" in dashboard
        
        print("✅ 集成功能测试通过")
        return True
        
    except Exception as e:
        print(f"❌ 集成功能测试失败: {e}")
        return False


def generate_test_report() -> str:
    """生成测试报告。"""
    events = create_sample_events()
    
    report = ["# Route C：观测性升级测试报告", ""]
    report.append(f"生成时间：{datetime.now(timezone.utc).isoformat(timespec='seconds')}")
    report.append("")
    
    # 测试结果摘要
    report.append("## 测试结果摘要")
    report.append("")
    report.append("| 功能模块 | 测试结果 | 备注 |")
    report.append("|---|---|---:|")
    
    test_results = []
    
    # 运行测试
    test_results.append(("OpenTelemetry 追踪", test_opentelemetry_tracing()))
    test_results.append(("Mermaid 图生成", test_mermaid_generation()))
    test_results.append(("配置管理", test_config_management()))
    test_results.append(("集成功能", test_integration()))
    
    for name, result in test_results:
        status = "✅ 通过" if result else "❌ 失败"
        report.append(f"| {name} | {status} | - |")
    
    report.append("")
    
    # 生成示例图表
    report.append("## 示例观测性图表")
    report.append("")
    
    # 流程图
    report.append("### Gate 执行流程图")
    report.append("```mermaid")
    report.append(generate_gate_flowchart(events))
    report.append("```")
    report.append("")
    
    # 时序图
    report.append("### Agent 交互时序图")
    report.append("```mermaid")
    report.append(generate_sequence_diagram(events))
    report.append("```")
    report.append("")
    
    # 饼图
    report.append("### Gate 耗时分布图")
    report.append("```mermaid")
    report.append(generate_gate_statistics_chart(events))
    report.append("```")
    report.append("")
    
    # 配置信息
    report.append("## 配置信息")
    report.append("```yaml")
    config = get_config()
    import yaml
    report.append(yaml.dump(config.to_dict(), default_flow_style=False, allow_unicode=True))
    report.append("```")
    
    return "\n".join(report)


def main() -> None:
    """主函数。"""
    parser = argparse.ArgumentParser(description="观测性功能测试脚本")
    parser.add_argument("--output", "-o", type=Path, help="测试报告输出路径")
    parser.add_argument("--skip-tests", action="store_true", help="跳过测试，只生成报告")
    
    args = parser.parse_args()
    
    print("🚀 Route C：观测性升级功能测试")
    print("=" * 60)
    
    if not args.skip_tests:
        # 运行所有测试
        test_results = []
        
        test_results.append(("OpenTelemetry 追踪", test_opentelemetry_tracing()))
        print()
        test_results.append(("Mermaid 图生成", test_mermaid_generation()))
        print()
        test_results.append(("配置管理", test_config_management()))
        print()
        test_results.append(("集成功能", test_integration()))
        print()
        
        # 汇总结果
        passed = sum(1 for _, result in test_results if result)
        total = len(test_results)
        
        print("=" * 60)
        print(f"📊 测试结果：{passed}/{total} 项测试通过")
        
        if passed == total:
            print("🎉 所有观测性功能测试通过！")
        else:
            print("⚠️  部分功能测试失败，请检查配置和依赖。")
    
    # 生成测试报告
    if args.output:
        report = generate_test_report()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report, encoding="utf-8")
        print(f"📋 测试报告已保存到：{args.output}")
    
    print("=" * 60)
    print("✅ Route C：观测性升级功能测试完成")


if __name__ == "__main__":
    main()