#!/usr/bin/env bash
# 顺序运行四类用例的执行、判分、汇总；任一步失败即停止。
set -euo pipefail

usage() {
    echo "用法：$0 --version v1 [--model deepseek-flash]"
}

EVAL_VERSION=""
EVAL_MODEL=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --version|--model)
            if [ "$#" -lt 2 ] || [[ "$2" == --* ]]; then
                echo "$1 缺少参数值。" >&2
                exit 2
            fi
            if [ "$1" = "--version" ]; then
                EVAL_VERSION="$2"
            else
                EVAL_MODEL="$2"
            fi
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "未知参数：$1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ -z "${EVAL_VERSION//[[:space:]]/}" || "$EVAL_VERSION" == *"/"* || "$EVAL_VERSION" == *"\\"* ]]; then
    echo "请用 --version 指定非空版本，如 v1；版本不能包含 / 或 \\。" >&2
    exit 2
fi

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
EVAL_PYTHON="$PROJECT_ROOT/.venv/bin/python"
cd "$PROJECT_ROOT"

CURRENT_DATASET="准备"
CURRENT_STEP="读取模型和生成目录名"
OUTPUT_DIR=""
on_error() {
    local status="$1"
    echo "评测停止：${CURRENT_DATASET} / ${CURRENT_STEP}（退出码 ${status}）。" >&2
    if [ -n "$OUTPUT_DIR" ]; then
        echo "本次结果目录：${OUTPUT_DIR}；已生成的文件会保留。" >&2
    fi
    exit "$status"
}
trap 'on_error "$?"' ERR

# 未传 --model 时，读取与 run.py 相同的默认模型，再明确传给四次运行。
EVAL_MODEL="$("$EVAL_PYTHON" - "$EVAL_MODEL" <<'PY'
import sys
from core.config.app_config import get_app_config

model_name = sys.argv[1]
if not model_name:
    model_name = get_app_config().models[0].name
if "/" in model_name or "\\" in model_name:
    raise SystemExit("模型名不能包含目录分隔符 / 或 \\。")
print(model_name)
PY
)"

# 四类共用一个运行名称，分别存入各自的分类目录。
RUN_SUFFIX="$("$EVAL_PYTHON" - <<'PY'
from datetime import datetime, timezone
from uuid import uuid4

timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
print(f"{timestamp}-{uuid4().hex[:8]}")
PY
)"
RUN_NAME="${EVAL_VERSION}_${EVAL_MODEL}_${RUN_SUFFIX}"
OUTPUT_ROOT="$PROJECT_ROOT/artifacts/evals/intent"
DATASETS=(base_cases contrast_cases action_cases context_cases)

for CURRENT_DATASET in "${DATASETS[@]}"; do
    OUTPUT_DIR="$OUTPUT_ROOT/$CURRENT_DATASET/$RUN_NAME"
    CURRENT_STEP="执行"
    echo "[$CURRENT_DATASET] $CURRENT_STEP"
    "$EVAL_PYTHON" evals/intent/run.py \
        --dataset "evals/intent/datasets/$CURRENT_DATASET.json" \
        --version "$EVAL_VERSION" --model "$EVAL_MODEL" --output-dir "$OUTPUT_DIR"

    CURRENT_STEP="判分"
    echo "[$CURRENT_DATASET] $CURRENT_STEP"
    "$EVAL_PYTHON" evals/intent/grader.py "$OUTPUT_DIR/results.json"

    CURRENT_STEP="汇总"
    echo "[$CURRENT_DATASET] $CURRENT_STEP"
    "$EVAL_PYTHON" evals/intent/summarize.py "$OUTPUT_DIR/graded_results.json"
done

echo "四类评测已完成，可在前端分别导入以下目录："
for CURRENT_DATASET in "${DATASETS[@]}"; do
    echo "$OUTPUT_ROOT/$CURRENT_DATASET/$RUN_NAME"
done
