"""从任务回执提取执行记录，不依赖界面控件。"""
from collections import Counter, defaultdict
from typing import Any
from deskpal.response.templates import tool_result_text


def operation_records(review: dict[str, Any]) -> list[dict[str, Any]]:
    """Associate facts only by stable identity or an unambiguous legacy name.

    Planned calls without evidence stay explicitly unexecuted/unknown. An
    attempt's status is evidence of that attempt, never a fabricated result.
    """
    steps = [step for step in review.get("steps", []) if isinstance(step, dict)]
    task = review.get("task", {})
    result = task.get("result") if isinstance(task, dict) else None
    results = [item for item in result.get("tool_results", []) if isinstance(item, dict)] if isinstance(result, dict) else []
    summary = review.get("attempt_summary", {})
    attempts = [item for item in summary.get("items", []) if isinstance(item, dict)] if isinstance(summary, dict) else []
    records: list[dict[str, Any]] = []
    used: set[int] = set()
    covered_attempts: set[int] = set()
    identities = Counter(str(step.get("call_id") or "") for step in steps)
    names = Counter(str(step.get("tool_name") or "") for step in steps)
    results_by_id: dict[str, list[int]] = defaultdict(list)
    legacy_results: dict[str, list[int]] = defaultdict(list)
    for result_index, item in enumerate(results):
        if item.get("call_id"):
            results_by_id[str(item["call_id"])].append(result_index)
        else:
            legacy_results[str(item.get("tool_name", item.get("name")) or "")].append(result_index)
    attempts_by_index = {item.get("index"): (index, item) for index, item in enumerate(attempts)}
    for position, step in enumerate(steps):
        call_id = str(step.get("call_id") or "")
        name = str(step.get("tool_name") or "")
        matches = [index for index in results_by_id.get(call_id, []) if identities[call_id] == 1
                   and results[index].get("tool_name", results[index].get("name")) == name]
        if not matches and not call_id:
            if names[name] == 1:
                matches = legacy_results.get(name, [])
        index = step.get("index", position)
        found = attempts_by_index.get(index)
        attempt = found[1] if found is not None else None
        if found is not None:
            covered_attempts.add(found[0])
        if matches:
            for result_index in matches:
                used.add(result_index)
                records.append({"step": step, "result": results[result_index], "attempt": attempt})
        else:
            records.append({"step": step, "result": None, "attempt": attempt})
    # A result with an unknown identity is still a recorded fact. Do not attach
    # an unrelated planned argument set by list position.
    records.extend({"step": None, "result": item, "attempt": None}
                   for index, item in enumerate(results) if index not in used)
    records.extend({"step": None, "result": None, "attempt": item}
                   for index, item in enumerate(attempts) if index not in covered_attempts)
    return records


def studio_operation_records(review: dict[str, Any]) -> list[dict[str, Any]]:
    """给新版侧栏补齐已完成步骤的显示名；原始事实及关联规则保持不变。"""
    from deskpal.application.tool_catalog import display_name
    records = operation_records(review)
    for record in records:
        step, result, attempt = (record.get(key) or {} for key in ('step', 'result', 'attempt'))
        name = str(step.get('tool_name') or result.get('tool_name') or attempt.get('tool_name') or '')
        record['display_name'] = step.get('display_name') or display_name(name) or '工具执行'
        record['summary'] = tool_result_text(result) if result else ''
    return records
