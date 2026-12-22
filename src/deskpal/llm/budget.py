"""模型输入保留完整决策依据，工具大正文留在执行账本按需读取。"""
import json
from typing import Any

REFERENCE_BYTES = 65536
MESSAGE_BYTES = 131072


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def size(value: Any) -> int:
    return len(encode(value).encode())


def page(text: str, offset: int, limit: int) -> dict[str, Any]:
    if not 0 <= offset <= len(text) or not 1 <= limit <= 8000:
        raise ValueError('Invalid page')
    end = min(len(text), offset + limit)
    return dict(text=text[offset:end], offset=offset, next_offset=end if end < len(text) else None,
                total_chars=len(text))


def compact(result: dict[str, Any]) -> dict[str, Any]:
    output = result.get('output')
    if output is None or output == {'output_omitted': True}:
        return result
    summary: dict[str, Any] = {'partial': True, 'chars': len(encode(output))}
    if result.get('call_id'):
        summary['read_with'] = 'tool_result_page'
    if isinstance(output, dict):
        for key in ('status','changed','count','path','offset','next_offset','total_chars','id','revision','repeat_hours'):
            if key in output and size(output[key]) <= 256:
                summary[key] = output[key]
        if isinstance(output.get('items'), list):
            summary['item_count'] = len(output['items'])
    elif isinstance(output, list):
        summary['item_count'] = len(output)
    return {**result, 'output': summary}


def fit_references(rows: list[dict[str, Any]], limit: int) -> str:
    # 新结果优先。绝不截断 JSON、用户追加要求或拒绝记录。
    rows = [dict(row) for row in rows]
    for row in rows:
        if row.get('kind') in ('execution_observations', 'server_web_observations'):
            row['results'] = list(row.get('results', []))
    total = size(rows)
    for row in rows:
        if total <= limit:
            break
        if row.get('kind') not in ('execution_observations', 'server_web_observations'):
            continue
        for index, result in enumerate(row['results']):
            if total <= limit:
                break
            if isinstance(result, dict) and 'output' in result:
                reduced = compact(result)
                saved = size(result) - size(reduced)
                if saved > 0:
                    row['results'][index] = reduced
                    total -= saved
    for kinds in (('related_topics',), ('unorganized_materials',), ('user_reference', 'assistant_reference', 'tool_fact'), ('conversation_summary',)):
        while total > limit:
            index = next((i for i, row in enumerate(rows) if row.get('kind') in kinds), None)
            if index is None:
                break
            old = rows.pop(index)
            if old.get('kind') == 'user_reference':
                while index < len(rows) and rows[index].get('kind') in ('assistant_reference', 'tool_fact'):
                    rows.pop(index)
            total = size(rows)
    if total > limit:
        raise ValueError('Essential planning references exceed byte limit')
    return encode(rows)
