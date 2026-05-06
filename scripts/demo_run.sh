#!/usr/bin/env bash
# scripts/demo_run.sh —— 一键跑一次端到端 demo 并生成任务报告
#
# 用法：
#   scripts/demo_run.sh --mode=stub [需求文件路径]
#   scripts/demo_run.sh --mode=real [需求文件路径]
#
# 默认需求文件：tmp/requirement/demo.txt（不存在则自动写一个示例）
# Stub 模式：强制所有 Agent 走 Stub，不依赖网络 / Key；适合 smoke test
# Real 模式：要求 .env.local 存在且含 DEEPSEEK_API_KEY；调用真实 DeepSeek
#
# 产物：
#   - artifacts/<task_id>/              9 Gate 完整产物
#   - docs/demos/<mode>-<task_id>.md    任务报告（gen_task_report.py 生成）
#
# 详见 docs/08-LLM接入指南.md

set -euo pipefail

MODE=""
REQ_FILE=""
for arg in "$@"; do
    case "$arg" in
        --mode=*) MODE="${arg#--mode=}" ;;
        -h|--help)
            sed -n '2,18p' "$0"; exit 0 ;;
        *) REQ_FILE="$arg" ;;
    esac
done

if [[ "$MODE" != "stub" && "$MODE" != "real" ]]; then
    echo "❌ 必须指定 --mode=stub 或 --mode=real" >&2
    exit 2
fi

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

# 需求文件：未给出则用默认示例
if [[ -z "$REQ_FILE" ]]; then
    REQ_FILE="tmp/requirement/demo.txt"
    mkdir -p "$(dirname "$REQ_FILE")"
    if [[ ! -f "$REQ_FILE" ]]; then
        cat > "$REQ_FILE" <<'EOF'
实现一个 hello 接口：
- POST /api/v1/hello
- 请求体：{"name": "string, 必填, 最多 64 字"}
- 响应体：{"message": "string"}
- 成功时返回 {"message": "hello, <name>"}；name 为空返回 E_VALIDATION_ERROR
EOF
        echo "📝 已写入默认需求到 $REQ_FILE"
    fi
fi

if [[ ! -f "$REQ_FILE" ]]; then
    echo "❌ 需求文件不存在：$REQ_FILE" >&2
    exit 2
fi

# 运行目录初始化
mkdir -p var artifacts docs/demos

# 模式专属前置检查 / env
if [[ "$MODE" == "real" ]]; then
    if [[ ! -f .env.local ]]; then
        echo "❌ real 模式需要 .env.local。请先： cp .env.local.example .env.local && vim .env.local" >&2
        exit 2
    fi
    # 显式确认 Key 已在文件里（不输出 Key 本身）
    if ! grep -qE '^DEEPSEEK_API_KEY=sk-[^R]' .env.local 2>/dev/null; then
        echo "❌ .env.local 中的 DEEPSEEK_API_KEY 看起来仍是占位（sk-REPLACE_ME），请填入真实 Key" >&2
        exit 2
    fi
    echo "🧭 Real 模式：所有 8 个 Agent 将调用真实 DeepSeek（预算默认 \$0.50）"
else
    # Stub 模式：强制关闭所有 Agent 的 LLM 开关（env 优先级高于 config/agents.yaml）
    export HARNESS_LLM_AGENT_PLANNER=off
    export HARNESS_LLM_AGENT_ARCHITECT=off
    export HARNESS_LLM_AGENT_GENERATOR=off
    export HARNESS_LLM_AGENT_CODEREVIEWER=off
    export HARNESS_LLM_AGENT_SECURITYREVIEWER=off
    export HARNESS_LLM_AGENT_QA=off
    export HARNESS_LLM_AGENT_DEBUGGER=off
    export HARNESS_LLM_AGENT_OBSERVER=off
    echo "🧪 Stub 模式：全部 Agent 走 Stub 实现，不发起任何网络请求"
fi

echo "📥 需求文件：$REQ_FILE"
echo "----- 需求原文 -----"
cat "$REQ_FILE"
echo "--------------------"

# 提交任务（同步跑完 9 个 Gate）
echo "🚀 提交任务中..."
SUBMIT_OUT="$(he task submit "$REQ_FILE")"
echo "$SUBMIT_OUT"

# 从输出中抓 task_id（形如 "任务已创建: <id>" 或 "任务 <id> 已送达 G8_Deliver"）
TASK_ID="$(echo "$SUBMIT_OUT" | grep -oE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | head -1 || true)"
if [[ -z "$TASK_ID" ]]; then
    echo "❌ 未从 submit 输出中识别到 task_id；请检查 he task submit 的日志" >&2
    exit 1
fi
echo "🆔 Task ID: $TASK_ID"

# 打印概览
echo "----- Task Show -----"
he task show "$TASK_ID" || true

# 生成报告
REPORT_PATH="docs/demos/${MODE}-${TASK_ID}.md"
echo "📝 生成报告到 $REPORT_PATH"
python3 scripts/gen_task_report.py "$TASK_ID" --mode "$MODE" --output "$REPORT_PATH"

echo ""
echo "✅ Demo 完成"
echo "   Task ID : $TASK_ID"
echo "   Report  : $REPORT_PATH"
echo "   Artifacts: artifacts/$TASK_ID/"
