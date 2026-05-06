"""Mermaid 图生成功能 —— 支持 Gate 流程可视化和时序图。"""

from typing import Any, Dict, List, Optional
from datetime import datetime


def generate_gate_flowchart(events: List[Dict[str, Any]]) -> str:
    """生成 Gate 执行流程的 Mermaid 流程图。
    
    Args:
        events: 任务事件列表
        
    Returns:
        Mermaid 流程图代码
    """
    # 提取 Gate 执行顺序和状态
    gate_events = [e for e in events if e.get("kind") in ["gate_enter", "gate_exit", "agent_start", "agent_end"]]
    gate_sequence = []
    gate_status = {}
    gate_durations = {}
    gate_start_times = {}
    
    # 分析 Gate 执行状态和耗时
    for e in gate_events:
        if e.get("kind") == "gate_enter" and e.get("gate"):
            gate = e["gate"]
            gate_sequence.append(gate)
            gate_start_times[gate] = e.get("created_at")
            gate_status[gate] = "entered"
        elif e.get("kind") == "gate_exit" and e.get("gate") and e["gate"] in gate_start_times:
            gate = e["gate"]
            start_time = gate_start_times[gate]
            end_time = e.get("created_at")
            if start_time and end_time:
                duration = (end_time - start_time).total_seconds()
                gate_durations[gate] = duration
            gate_status[gate] = "completed"
        elif e.get("kind") == "agent_end" and e.get("gate") and e.get("payload"):
            gate = e["gate"]
            payload = e["payload"]
            if isinstance(payload, dict):
                verdict = payload.get("verdict")
                if verdict == "pass":
                    gate_status[gate] = "passed"
                elif verdict == "fail":
                    gate_status[gate] = "failed"
    
    # 生成 Mermaid 流程图
    lines = ["flowchart TD"]
    
    if gate_sequence:
        # 构建流程图连接
        for i, gate in enumerate(gate_sequence):
            if i == 0:
                lines.append(f"    Start --> {gate}")
            else:
                lines.append(f"    {gate_sequence[i-1]} --> {gate}")
        
        # 添加结束节点
        lines.append(f"    {gate_sequence[-1]} --> End")
        
        # 添加 Gate 节点样式和标签
        for gate in gate_sequence:
            status = gate_status.get(gate, "unknown")
            duration = gate_durations.get(gate)
            
            # 节点标签（包含耗时信息）
            label = gate
            if duration is not None:
                label = f"{gate}\n({duration:.1f}s)"
            
            # 根据状态设置样式
            if status == "passed":
                lines.append(f"    {gate}[{label}]:::passed")
            elif status == "failed":
                lines.append(f"    {gate}[{label}]:::failed")
            elif status == "completed":
                lines.append(f"    {gate}[{label}]:::completed")
            elif status == "entered":
                lines.append(f"    {gate}[{label}]:::entered")
            else:
                lines.append(f"    {gate}[{label}]")
        
        # 添加样式定义
        lines.append("    ")
        lines.append("    classDef passed fill:#4CAF50,color:white,stroke:#388E3C")
        lines.append("    classDef failed fill:#F44336,color:white,stroke:#D32F2F")
        lines.append("    classDef completed fill:#2196F3,color:white,stroke:#1976D2")
        lines.append("    classDef entered fill:#FFC107,color:black,stroke:#FFA000")
        lines.append("    classDef start fill:#FF9800,color:white,stroke:#F57C00")
        lines.append("    classDef end fill:#9C27B0,color:white,stroke:#7B1FA2")
        
        lines.append("    class Start start")
        lines.append("    class End end")
    else:
        # 无 Gate 事件的简单流程图
        lines.append("    Start --> End")
    
    return "\n".join(lines)


def generate_sequence_diagram(events: List[Dict[str, Any]]) -> str:
    """生成 Agent 交互的 Mermaid 时序图。
    
    Args:
        events: 任务事件列表
        
    Returns:
        Mermaid 时序图代码
    """
    # 提取 Agent 交互事件
    agent_events = [e for e in events if e.get("kind") in ["agent_start", "agent_end", "gate_enter", "gate_exit"]]
    
    if not agent_events:
        return "sequenceDiagram\n    participant Start\n    participant End\n    Start->>End: 任务完成"
    
    lines = ["sequenceDiagram"]
    
    # 收集所有参与者
    participants = set()
    for e in agent_events:
        if e.get("gate"):
            participants.add(e["gate"])
        if e.get("agent"):
            participants.add(e["agent"])
    
    # 添加参与者
    for participant in sorted(participants):
        lines.append(f"    participant {participant}")
    
    # 添加时序事件
    for e in agent_events:
        kind = e.get("kind", "")
        gate = e.get("gate", "")
        agent = e.get("agent", "")
        
        if kind == "gate_enter":
            if gate:
                lines.append(f"    Start->>{gate}: 进入")
        elif kind == "agent_start":
            if gate and agent:
                lines.append(f"    {gate}->>{agent}: 开始执行")
        elif kind == "agent_end":
            if gate and agent:
                payload = e.get("payload", {})
                if isinstance(payload, dict):
                    verdict = payload.get("verdict", "完成")
                    lines.append(f"    {agent}-->>{gate}: {verdict}")
        elif kind == "gate_exit":
            if gate:
                lines.append(f"    {gate}-->>End: 退出")
    
    return "\n".join(lines)


def generate_gate_statistics_chart(events: List[Dict[str, Any]]) -> str:
    """生成 Gate 统计信息的 Mermaid 饼图。
    
    Args:
        events: 任务事件列表
        
    Returns:
        Mermaid 饼图代码
    """
    # 统计 Gate 耗时
    gate_durations = {}
    gate_start_times = {}
    
    for e in events:
        if e.get("kind") == "gate_enter" and e.get("gate"):
            gate_start_times[e["gate"]] = e.get("created_at")
        elif e.get("kind") == "gate_exit" and e.get("gate") and e["gate"] in gate_start_times:
            start_time = gate_start_times[e["gate"]]
            end_time = e.get("created_at")
            if start_time and end_time:
                duration = (end_time - start_time).total_seconds()
                gate_durations[e["gate"]] = duration
    
    if not gate_durations:
        return "pie\n    title 无 Gate 耗时数据\n    \"无数据\" : 100"
    
    lines = ["pie title Gate 耗时分布"]
    
    # 按耗时排序并生成饼图数据
    total_duration = sum(gate_durations.values())
    for gate, duration in sorted(gate_durations.items(), key=lambda x: x[1], reverse=True):
        percentage = (duration / total_duration * 100) if total_duration > 0 else 0
        lines.append(f"    \"{gate} ({duration:.1f}s)\" : {percentage:.1f}")
    
    return "\n".join(lines)


def generate_comprehensive_dashboard(events: List[Dict[str, Any]]) -> str:
    """生成综合观测性仪表板，包含多种图表。
    
    Args:
        events: 任务事件列表
        
    Returns:
        包含多个图表的 Mermaid 代码
    """
    lines = ["# 综合观测性仪表板"]
    
    # 流程图
    lines.append("## 1. Gate 执行流程图")
    lines.append("```mermaid")
    lines.append(generate_gate_flowchart(events))
    lines.append("```")
    lines.append("")
    
    # 时序图
    lines.append("## 2. Agent 交互时序图")
    lines.append("```mermaid")
    lines.append(generate_sequence_diagram(events))
    lines.append("```")
    lines.append("")
    
    # 饼图
    lines.append("## 3. Gate 耗时分布图")
    lines.append("```mermaid")
    lines.append(generate_gate_statistics_chart(events))
    lines.append("```")
    
    return "\n".join(lines)


def export_mermaid_to_file(mermaid_code: str, output_path: str, title: str = "Gate Flowchart") -> None:
    """将 Mermaid 代码导出到文件。
    
    Args:
        mermaid_code: Mermaid 代码
        output_path: 输出文件路径
        title: 图表标题
    """
    html_template = f"""<!DOCTYPE html>
<html>
<head>
    <title>{title}</title>
    <script type="module">
        import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.esm.min.mjs';
        mermaid.initialize({{ startOnLoad: true }});
    </script>
</head>
<body>
    <div class="mermaid">
{mermaid_code}
    </div>
</body>
</html>"""
    
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_template)


def generate_mermaid_config() -> str:
    """生成 Mermaid 配置示例。"""
    return """# Mermaid 配置示例

theme: default

# 流程图配置
flowchart:
  useMaxWidth: true
  htmlLabels: true
  curve: basis

# 时序图配置  
sequenceDiagram:
  mirrorActors: false
  activationWidth: 10

# 饼图配置
pie:
  showData: true
  textPosition: 0.5

# 自定义样式
classDef passed fill:#4CAF50,color:white,stroke:#388E3C
classDef failed fill:#F44336,color:white,stroke:#D32F2F
classDef completed fill:#2196F3,color:white,stroke:#1976D2
classDef entered fill:#FFC107,color:black,stroke:#FFA000
classDef start fill:#FF9800,color:white,stroke:#F57C00
classDef end fill:#9C27B0,color:white,stroke:#7B1FA2"""