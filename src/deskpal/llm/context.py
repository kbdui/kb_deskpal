"""模型视图：保留业务含义，完整修订、用途和删除索引仍由宿主保存。"""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo


TIME_CONTEXT_INSTRUCTION = (
    "context_clock 是宿主时钟。有 request_received_at 时，原请求里的‘今天、明天’按它的时区和日期理解，"
    "判断眼下以 now 为准。turn_received_at 是历史那轮开始的时间，追加消息可能更晚；"
    "缺少准确时间且会影响判断时先问清。只在与话题有关时提到时间。"
)

REPLY_FORMAT_INSTRUCTION = (
    "桌面和手机网页的回复正文按需排版：闲聊自然分段，对照多项数据时可用 Markdown 表格，"
    "公式用 LaTeX（行内 $...$，独立公式 $$...$$），代码用代码块，引用网页用 Markdown 链接。\n"
)


def clock_view(clock: Mapping[str, Any]) -> dict[str, Any]:
    """刷新模型看到的当前时间，保留宿主记录的原始收信时间。"""
    zone = ZoneInfo(clock.get("timezone") or "UTC")
    return {**clock, "now": datetime.now(zone).isoformat(timespec="minutes")}


def role_view(role: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {'character_card': {'text': role.get('character_card', {}).get('text', '')}}
    for layer, prefix in (('learned_habits', 'h'), ('user_understanding', 'u'), ('interaction_approach', 'a')):
        result[layer] = [{**{k: row[k] for k in ('content', 'reason', 'nature', 'scope', 'uncertainty') if row.get(k)},
                          'id': f'{prefix}{index + 1}'} for index, row in enumerate(role.get(layer, []))]
    from deskpal.companion.identity import category, PERSONAL, RELATIONAL
    legacy = []
    for row, view in zip(role.get('learned_habits', []), result['learned_habits']):
        kind = category(row)
        if kind == 'self_model':
            result['self_model'] = {k: v for k, v in view.items() if k in ('content', 'uncertainty')}
        elif kind in PERSONAL | RELATIONAL:
            group = 'personal_traits' if kind in PERSONAL else 'relationship'
            result.setdefault(group, []).append(dict(view, category=kind))
        else:
            legacy.append(view)
    result['learned_habits'] = legacy
    events = role.get('emotion_events')
    if events is None:
        events = [role['current_emotion']] if role.get('current_emotion') else []
    fields = ('description_intensity', 'reason_sources', 'time_scope', 'uncertainty', 'influence_weight')
    result['emotion_events'] = [dict({k: row[k] for k in fields if k in row}, id=f'e{i}')
                                for i, row in enumerate(events, 1)]
    return result


def role_aliases(role: Mapping[str, Any]) -> dict[str, str]:
    return {f'{prefix}{index + 1}': row['id']
        for layer, prefix in (('learned_habits', 'h'), ('user_understanding', 'u'), ('interaction_approach', 'a'))
        for index, row in enumerate(role.get(layer, []))}


def feedback_role_view(role: Mapping[str, Any]) -> dict[str, Any]:
    """明确长期约定省略形成理由；推断与当前处境仍保留解释背景。"""
    result = role_view(role)
    for layer in ('learned_habits', 'user_understanding', 'interaction_approach', 'relationship'):
        if layer not in result:
            continue
        result[layer] = [{key: value for key, value in row.items() if not
                         (key == 'reason' and row.get('nature') == 'explicit' and row.get('scope') == 'persistent')}
                         for row in result[layer]]
    return result


def summary_view(summary: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if summary is None:
        return None
    return {'kind': 'conversation_summary', 'content': summary.get('content'),
            'instruction': False, 'externally_verified': False, 'source': 'summary'}


def history_view(history: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, item in enumerate(history):
        row: dict[str, Any] = {'role': item['role'], 'content': item['content'], 'source': f'history:{index}'}
        if item['role'] == 'user' and item.get('turn_received_at'):
            row['turn_received_at'] = item['turn_received_at']
        # 固定资料边界在系统指令中说明一次，模型视图不逐消息重复；宿主原记录保留。
        if item['role'] == 'assistant':
            row['confirmed'] = False
            if 'draft_version' in item:
                row['draft_version'] = item['draft_version']
            if item.get('tool_facts'):
                row['tool_facts'] = [{'kind': 'tool_fact', 'verified': True,
                    'external_content_verified': False, 'fact': fact['fact']}
                    for fact in item['tool_facts']]
        result.append(row)
    return result


def references_view(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    history_index = 0
    for item in items:
        kind = item.get('kind')
        if kind == 'role_context':
            result.append({'kind': kind, 'data': role_view(item['data'])})
        elif kind == 'conversation_summary':
            result.append(summary_view(item) or {})
        elif kind in {'user_reference', 'assistant_reference'}:
            row = {'kind': kind, 'content': item['content'], 'source': f'history:{history_index}'}
            if kind == 'user_reference' and item.get('turn_received_at'):
                row['turn_received_at'] = item['turn_received_at']
            result.append(row)
            history_index += 1
        elif kind == 'task_origin':
            data = item.get('data', {})
            result.append({'kind': kind, 'data': {key: data[key] for key in ('kind', 'basis') if key in data},
                           'grants_permission': False})
        elif kind == 'tool_fact':
            result.append({'kind': kind, 'verified': item.get('verified', False), 'fact': item.get('fact')})
        else:
            # 执行结果和追加要求不可语义截断；只移除宿主自己的重复来源索引。
            result.append({key: value for key, value in item.items() if key not in {'refs', 'source_ref'}})
    return result


def memory_view(content: str) -> Any:
    try:
        value = json.loads(content)
    except ValueError:
        return content
    if not isinstance(value, dict) or value.get('type') != 'memory_evidence':
        return content
    reasons = value.get('selected_by', ())
    if 'character_self' in reasons:
        value['perspective'] = '角色已采用的自我理解，可修订'
    elif 'tentative' in reasons:
        value['perspective'] = '待确认，有争议或依据不足'
    elif 'historical' in reasons:
        value['perspective'] = '以往情况，适用期已结束'
    elif 'previous_turn' in reasons:
        value['perspective'] = '仅与上轮用户发言相关'
    elif 'episode' in reasons:
        value['perspective'] = '以往经历'
    return {key: value[key] for key in ('type', 'memory_id', 'revision', 'claim_type', 'source_origin', 'perspective',
        'source_time', 'valid_from', 'valid_to', 'expires_at', 'content', 'status', 'uncertainty', 'destination',
        'subject', 'speaker_id', 'speaker_name', 'speaker_kind', 'channel') if key in value}
