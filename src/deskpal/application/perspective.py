"""规划时组合角色与事项的背景，保留各自来源，不改变用户原话。"""
import json
from typing import Any

from deskpal.memory.contracts import RetrievalBundle
from deskpal.memory.recall import TurnRecall


def _query(origin: dict, request: str) -> str:
    if origin['kind'] != 'proactive':
        return request
    try:
        source = json.loads(origin['basis'])
    except (ValueError, TypeError):
        return request
    if not isinstance(source, dict):
        return request
    work = source.get('work')
    if isinstance(source.get('character_goal'), dict):
        hints = [source['character_goal'].get(k) for k in ('title','motivation','success_criteria')]
    elif isinstance(work, dict):
        hints = [work.get('criteria'), (work.get('topic') or {}).get('title') if isinstance(work.get('topic'), dict) else None]
    elif isinstance(source.get('topics'), list):
        hints = [t.get('title') for t in source['topics'][:3] if isinstance(t, dict)]
    else:
        return request
    return ' '.join([request] + [hint for hint in hints if isinstance(hint, str) and hint][:3])


def prepare_perspective(interaction: Any, origin: dict, role_id: str, request: str, *, history=()):
    extra = []
    if origin['kind'] == 'plugin':
        return interaction.retrieve(request), extra
    previous = ''
    if origin['kind'] == 'user':
        previous = next((row['content'] for row in reversed(history) if row.get('kind') == 'user_reference'), '')
    bundle = interaction.retrieve(_query(origin, request), TurnRecall(role_id, previous[-256:]))
    if origin['kind'] == 'user':
        from deskpal.proactive.topics import related
        topics = related(interaction.persistence.store, request)
        if topics:
            extra.append(dict(kind='related_topics', items=topics, instruction=False, grants_permission=False))
    return bundle, extra


def character_preview(app: Any, role_id: str) -> list[dict]:
    runtime = app._memory_runtime
    enrich = getattr(runtime, 'with_character', None)
    if not enrich:
        return []
    bundle = enrich(RetrievalBundle(epoch=runtime.epoch), role_id)
    if not runtime.valid(bundle.revisions):
        return []
    result = []
    for record in bundle.records:
        item = json.loads(record.content)
        result.append(dict(content=item['content'], uncertainty=item['uncertainty']))
    return result
