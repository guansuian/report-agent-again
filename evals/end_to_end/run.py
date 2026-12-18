"""第 0 批端到端答题和初判。正式执行会调用付费模型，离线检查请用 pytest。"""

import argparse
import asyncio
import hashlib
import json
import math
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from core.agents.lead_agent.agent import build_middlewares
from core.agents.lead_agent.prompt import apply_prompt_template
from core.agents.thread_state import ThreadState
from core.config.app_config import get_app_config
from core.models.factory import create_chat_model
from core.runtime.request_context import use_company_access
from core.tools import get_available_tools
from evals.common import save_json
from evals.end_to_end.generate_answers import OUTPUT, generate
from evals.end_to_end.grader import CLARIFICATION_PATH, PROMPT_PATH, check_clarification, grade_case, summarize
from evals.end_to_end.mock.client import MockClient
from evals.end_to_end.mock.generate_data import AS_OF
from evals.end_to_end.simulated_user import user_reply

MODEL = "deepseek-flash"


def build_agent(config, model):
    # 只调整评测配置副本，不影响进程中其他使用者或普通聊天。
    local = config.model_copy(deep=True)
    local.memory.enabled = False
    return create_agent(
        model=model,
        tools=get_available_tools(app_config=local),
        middleware=build_middlewares(local, model),
        system_prompt=apply_prompt_template(),
        state_schema=ThreadState,
        checkpointer=InMemorySaver(),
    )


def time_reminder():
    # 生产环境的日期提醒和长期记忆一起挂载，评测用固定快照单独提供时间。
    return SystemMessage(
        content=f"当前北京时间是：{AS_OF:%Y-%m-%d %H:%M:%S}",
        additional_kwargs={"hide_from_ui": True, "dynamic_context_reminder": True,
                           "reminder_date": AS_OF.date().isoformat()},
    )


def read_turn(messages, user):
    """只读本次输入之后的消息，工具请求与结果单独留作复核证据。"""
    start = next(i for i in reversed(range(len(messages))) if isinstance(messages[i], HumanMessage))
    texts, artifacts, evidence = [], [], []
    clarification = None
    for message in messages[start + 1:]:
        if message.additional_kwargs.get("hide_from_ui"):
            continue
        if isinstance(message, AIMessage):
            if message.text:
                texts.append(message.text)
            if message.tool_calls:
                evidence.append({"tool_calls": message.tool_calls})
        elif isinstance(message, ToolMessage):
            evidence.append({"name": message.name, "tool_call_id": message.tool_call_id,
                             "status": message.status, "result": message.content})
            artifact = message.artifact
            if not artifact:
                continue
            if message.name == "ask_clarification" and "human_input" in artifact:
                if clarification is not None:
                    raise ValueError("同轮包含多张追问卡片，无法确定回答对象")
                clarification = artifact["human_input"]
            elif artifact.get("artifact_type") in ("chart", "export"):
                artifacts.append(artifact)

    return {
        "user": user.text, "assistant": "\n\n".join(texts), "clarification": clarification,
        "artifacts": artifacts, "tool_evidence": evidence,
    }


async def conversation(case, record, agent, judge, evaluation):
    config = {"configurable": {"thread_id": record["thread_id"]}}
    card = None
    for step in case["dialogue"]:
        user = user_reply(step, card)
        inputs = [user]
        if not record["turns"]:
            inputs.insert(0, time_reminder())
        state = await asyncio.wait_for(agent.ainvoke({"messages": inputs}, config=config), evaluation["timeout"])
        turn = read_turn(state["messages"], user)
        expected = step["expected_action"]
        turn["question_number"] = step["question_number"]
        turn["expected_action"] = expected
        record["turns"].append(turn)

        # 只承认追问工具实际交给用户的卡片。普通文字由整题裁判核对。
        card = turn["clarification"]
        if card is not None and (card.get("source") != "ask_clarification"
                                 or card.get("kind") != "human_input_request" or not card.get("request_id")):
            return "本轮没有有效的 ask_clarification 追问卡片"
        if expected == "answer":
            if card is not None:
                return "本轮应直接回答，却要求用户补充信息"
            continue
        if card is None:
            return "应先澄清意图，未使用追问工具" if expected == "clarify_intent" else "未用追问工具补齐必要参数"
        check = await check_clarification(record["turns"], step, judge, evaluation)
        turn["clarification_check"] = check
        if check["status"] != "completed":
            raise ValueError("追问审核异常：" + check["error"])
        if not check["value"]["reasonable"]:
            return check["value"]["reason"]
    return None


async def execute_case(case, agent, judge, client, evaluation):
    record = {"id": case["id"], "thread_id": uuid4().hex, "turns": []}
    try:
        with use_company_access(client, None):
            violation = await conversation(case, record, agent, judge, evaluation)
        record["execution_status"] = "rule_violation" if violation else "completed"
        record["reason"] = violation
    except Exception as exc:
        # 无法完成执行与答错分开登记。保留已有轮次，不重跑。
        record["execution_status"] = "error"
        record["reason"] = f"{type(exc).__name__}: {exc}"
    return record


def select_cases(reference, batch, category, case_ids=None):
    cases = []
    for case in reference["cases"]:
        if case["batch"] != batch or (category and case["category"] != category):
            continue
        if case_ids and case["id"] not in case_ids:
            continue
        if "environment_correlation" in json.dumps(case, ensure_ascii=False):
            raise ValueError(f"{case['id']} 依赖本批排除的工具")
        cases.append(case)
    if case_ids:
        missing = set(case_ids) - {case["id"] for case in cases}
        if missing:
            raise ValueError(f"在所选范围找不到题号 {sorted(missing)}")
    if not cases:
        raise ValueError("所选批次和类别没有题目")
    return cases


async def run_selection(cases, agent, client, output, evaluation, *, judge, secrets=()):
    slots = asyncio.Semaphore(evaluation["concurrency"])
    output.mkdir(parents=True, exist_ok=False)
    summary = {
        "status": "running", "evaluation": evaluation,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "selected_case_ids": [case["id"] for case in cases],
        "mode_counts": dict(Counter(case["mode"] for case in cases)),
    }
    save_json(output / "summary.json", summary, secrets)
    save_json(output / "cases.json", cases, secrets)

    async def run_one(case):
        async with slots:
            record = await execute_case(case, agent, judge, client, evaluation)
            save_json(output / case["category"] / (case["id"] + ".json"), record, secrets)
            grade = await grade_case(case, record, judge, evaluation)
            save_json(output / "grades" / case["category"] / (case["id"] + ".json"), grade, secrets)
            return record["execution_status"], grade

    results = await asyncio.gather(*(run_one(case) for case in cases))
    summary["execution_counts"] = dict(Counter(status for status, grade in results))
    grades = [grade for status, grade in results]
    metrics, review = summarize(grades)
    summary["initial_metrics"] = metrics
    save_json(output / "review.json", review, secrets)
    summary["status"] = "finished"
    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    save_json(output / "summary.json", summary, secrets)
    return summary


def main():
    parser = argparse.ArgumentParser(description="通过真实 Agent 和本地 Mock 收集答卷并初判，会调用 DeepSeek。")
    parser.add_argument("--batch", type=int, default=0)
    parser.add_argument("--case", dest="case_ids", action="append", help="限定题号，可重复指定")
    parser.add_argument("--category", help="题库中的业务类别全名，如 数据基础查询")
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--timeout", type=float, default=120, help="每次 Agent 运行、追问审核或判分的超时秒数")
    args = parser.parse_args()
    if args.concurrency < 1 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("并发数和超时时间必须为正数")

    reference = generate()
    if not OUTPUT.exists() or json.loads(OUTPUT.read_text(encoding="utf-8")) != reference:
        parser.error("标准答案缺失或与题库、数据不一致，请先运行 generate_answers.py")
    cases = select_cases(reference, args.batch, args.category, args.case_ids)
    config = get_app_config()
    profile = config.get_model_config(MODEL)
    options = {"app_config": config, "attach_tracing": False, "max_retries": 0, "timeout": args.timeout}
    model = create_chat_model(MODEL, **options)
    judge = create_chat_model(MODEL, **options, temperature=0,
                              model_kwargs={"response_format": {"type": "json_object"}})
    agent = build_agent(config, model)
    evaluation = {
        "model": MODEL, "provider": profile.provider,
        "clarification_prompt": CLARIFICATION_PATH.read_text(encoding="utf-8"),
        "system_prompt": apply_prompt_template(), "memory": False, "as_of": reference["as_of"],
        "csv_sha256": reference["csv_sha256"], "rules": reference["rules"], "max_retries": 0,
        "concurrency": args.concurrency, "timeout": args.timeout, "batch": args.batch,
        "category": args.category, "grading": True, "judge_model": MODEL,
        "judge_prompt": PROMPT_PATH.read_text(encoding="utf-8"), "judge_temperature": 0,
    }
    files = [Path(__file__), HERE / "simulated_user.py", HERE / "mock/client.py", HERE / "generate_answers.py",
             HERE / "grader.py", PROMPT_PATH, CLARIFICATION_PATH]
    evaluation["sha256"] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    name = f"batch{args.batch}_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{uuid4().hex[:8]}"
    output = OUTPUT.parent / "runs" / name
    with MockClient() as client:
        summary = asyncio.run(run_selection(cases, agent, client, output, evaluation,
                                            judge=judge, secrets=(profile.api_key,)))
    print(f"答卷目录 {output}")
    print(f"初判统计（失败题待复核） {summary['initial_metrics']}")


if __name__ == "__main__":
    main()
