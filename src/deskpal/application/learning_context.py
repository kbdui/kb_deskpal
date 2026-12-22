"""组织本轮学习材料，以实际来源、权限与输入预算为界。"""
import json
from typing import Any, TYPE_CHECKING

from deskpal.agent.context import PreparedTurn
from deskpal.memory.contracts import MemoryItem
from deskpal.memory.feedback import feedback_view
from deskpal.proactive import management as attention_management
from deskpal.workflow.models import WorkflowBlocked

if TYPE_CHECKING:
    from .learning import FeedbackLearning


def build_input(learning: "FeedbackLearning", task_id: str, request: str, response: str, observations: tuple[dict[str, Any], ...],
           context: PreparedTurn, batch: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, MemoryItem]]:
    catalog: dict[str, Any] = {}
    refs: list[dict[str, Any]] = []
    now = learning.app.proactive.clock()
    source_task = learning.app.tasks.get(task_id)
    snapshot = learning.app.journal.get_plan(task_id)
    management = list(snapshot.plan.memory_requests) if snapshot else []
    created_at = source_task.created_at.isoformat() if source_task else now.isoformat()
    current_ref = dict(kind='dialogue_turn', id=task_id + ':user', revision=max(1, context.sequence),
                       conversation_id=context.conversation_id, available=True, use_policy=context.use_policy)
    user_speaker = dict(speaker_id='local:user', speaker_name='用户', speaker_kind='person', channel='deskpal')
    character_speaker = dict(speaker_id='character:' + context.role_id, speaker_name='当前角色', speaker_kind='character', channel='deskpal')
    if context.origin == 'user':
        from deskpal.conversation.exchanges import user_text
        with learning.app.store.read_connection() as db:
            request = user_text(db, task_id, request)
            additions = [row[0] for row in db.execute('SELECT content FROM task_amendment WHERE task_id=? ORDER BY sequence', (task_id,))]
        if additions:
            request += '\n\n' + '\n\n'.join(additions)
    if management and (context.origin != 'user' or any(row['quote'] not in request for row in management)):
        raise WorkflowBlocked('Memory management requires actual current user words')
    catalog['user'] = dict(content=request, role='user', origin='user_message', refs=[current_ref], use_policy=context.use_policy, created_at=created_at, **user_speaker)
    refs.append(current_ref)
    if context.origin == 'proactive':
        catalog.pop('user', None)
        refs.remove(current_ref)
    # 助手草稿可供理解，不可作为独立事实或习惯的授权依据。
    catalog['assistant'] = dict(content=response, role='assistant', origin='assistant_output', refs=[], published=False, **character_speaker)
    organized = learning.store.organized_messages({entry['source_ref']['id']: str(entry.get('content', ''))
        for entry in context.history if entry.get('source_ref')})
    for index, entry in enumerate(context.history):
        source = entry.get('source_ref')
        if not source or source['id'] in organized:
            continue
        ref = dict(kind='dialogue_turn', id=source['id'], revision=source['revision'],
            conversation_id=context.conversation_id, available=True, use_policy=source.get('use_policy', context.use_policy))
        historical_task = learning.app.tasks.get(source['id'].rsplit(':', 1)[0])
        catalog[f'history{index}'] = dict(content=str(entry.get('content', '')), role=entry.get('role', 'assistant'),
            origin='user_message' if entry.get('role') == 'user' else 'assistant_output', refs=[ref],
            published=True, source_task_id=source['id'].rsplit(':', 1)[0], source_session_id=context.conversation_id,
            **(user_speaker if entry.get('role') == 'user' else character_speaker),
            use_policy=source.get('use_policy', context.use_policy), created_at=historical_task.created_at.isoformat() if historical_task else created_at)
        refs.append(ref)
    for index, observation in enumerate(observations):
        if observation.get('tool_name') in {'character_goal_list','character_goal_create','character_goal_update',
                                            'character_goal_status','reflection_record', 'attention_list', 'topic_list', 'work_history',
                                            'tool_result_page', 'work_checkpoint'}:
            continue  # 思考成果和关注清单独立读取，不把旧计划当成新事实。
        content = json.dumps(observation, ensure_ascii=False, allow_nan=False)
        if len(content.encode('utf-8')) > 6000:
            content = json.dumps({key: observation.get(key) for key in ('tool_name', 'call_id', 'success', 'outcome')})
        ref = dict(kind='tool_result', id=task_id + ':' + str(index), revision=1,
            conversation_id=context.conversation_id, available=True)
        catalog[f'tool{index}'] = dict(content=content, role='tool', origin='tool_result', refs=[ref], use_policy=context.use_policy, created_at=created_at)
        refs.append(ref)
    if context.origin == 'proactive':
        from deskpal.proactive.reflection import read
        thought = read(learning.app, task_id)
        if thought:
            ref = dict(kind='reflection', id=task_id, revision=1, available=True)
            catalog['reflection'] = dict(content=thought['content'], role='assistant',
                origin='character_reflection', refs=[ref], published=False, available=True,
                created_at=thought['created_at'], use_policy=thought['use_policy'], **character_speaker)
            refs.append(ref)
    materials = batch.get('materials', []) if batch is not None else learning.materials.select()
    admitted = {(ref['kind'], ref['id']) for entry in catalog.values() for ref in entry.get('refs', [])}
    for index, material in enumerate(materials):
        material_entry = learning.materials.load(material)
        if material_entry is None:
            raise WorkflowBlocked('Frozen deferred learning source changed')
        source = material_entry['refs'][0]
        if (source['kind'], source['id']) in admitted:
            continue
        speaker = user_speaker if material_entry['role'] == 'user' else character_speaker
        catalog['deferred' + str(index)] = {**speaker, **material_entry}
        refs.append(source)
        admitted.add((source['kind'], source['id']))
    restricted = learning.app._interaction.allow_restricted
    selected = []
    if batch is None:
        due_ids = [ref['id'] for ref in learning.review_candidates(now)]
        ids = due_ids[:4] if request else due_ids
        due = learning.store.selected(ids, now, restricted)
        selected = [due[key] for key in ids if key in due]
        if request:
            tasks = {str(entry.get('source_ref', {}).get('id', '')).rsplit(':', 1)[0]
                     for entry in context.history}
            selected.extend(learning.store.relevant(request, now, restricted,
                {row.id for row in context.memory_records}, tasks | {task_id}, due_ids))
    else:
        eligible = learning.store.selected([ref['id'] for ref in batch['refs']], now, restricted)
        for ref in batch['refs']:
            item = eligible.get(ref['id'])
            if item is None or item.revision != ref['revision']:
                raise WorkflowBlocked('Frozen review target changed or became unavailable')
            selected.append(item)
    # 显式管理目标不参与普通相关性淘汰；仍只接收真实、可用的现行记忆。
    if management:
        required_ids = {key for row in management for key in row['targets']}
        eligible = learning.store.selected(required_ids, now, restricted, management=True)
        selected = [eligible[key] for key in sorted(required_ids) if key in eligible] + [item for item in selected if item.id not in required_ids]
    items = {item.id: item for item in selected}
    understandings: list[dict[str, Any]] = []
    for index, item in enumerate(selected):
        ref = dict(kind='memory', id=item.id, revision=item.revision, conversation_id=item.source.session_id, available=True)
        refs.append(ref)
        original_refs = learning.store.refs(item.id)
        available = item.source.content != '[原消息已清除]'
        evidence = item.source.content
        if request and batch is None:
            # Keep only the quotation attached to the understanding.
            # Reading the complete source chat is an explicit lookup.
            evidence = item.draft.quote if item.draft.quote in evidence else ''
        catalog[f'memory{index}'] = dict(content=evidence if available else '', role='evidence',
            origin=item.source.origin, refs=[ref], available=available, use_policy=item.source.use_policy.value)
        catalog[f'memory{index}']['created_at'] = item.source.created_at.isoformat()
        catalog[f'memory{index}'].update(source_task_id=item.source.task_id, source_session_id=item.source.session_id)
        catalog[f'memory{index}'].update({key: getattr(item.source, key) for key in
            ('speaker_id', 'speaker_name', 'speaker_kind', 'channel')})
        understandings.append(dict(id=item.id, revision=item.revision, status=item.status.value,
            content=item.draft.content, destination=item.draft.destination, claim_type=item.draft.claim_type.value,
            subject=item.draft.subject,
            reason=item.draft.reason, uncertainty=item.draft.uncertainty,
            quote=item.draft.quote,
            review_after=item.draft.review_after.isoformat() if item.draft.review_after else None,
            archive_after=item.draft.archive_after.isoformat() if item.draft.archive_after else None,
            valid_from=item.draft.valid_from.isoformat() if item.draft.valid_from else None,
            valid_to=item.draft.valid_to.isoformat() if item.draft.valid_to else None,
            original_source_key=f'memory{index}', source_refs=original_refs))
        if item.draft.predicate == 'experience_synthesis':
            supporting = learning.experiences.supporting(original_refs, now)[:6]
            understandings[-1]['supporting_episodes'] = [s.draft.content for s in supporting]
            understandings[-1]['profile_eligible'] = (
                item.status.value == 'candidate' and len(supporting) >= 2
                and any(s.source.origin in ('user_message', 'user_confirmation', 'tool_result', 'plugin_experience')
                        for s in supporting))
            refs.extend(dict(kind='memory', id=s.id, revision=s.revision) for s in supporting)
    previous = learning.app._conversation_repository.context_summary(context.conversation_id, context.conversation_epoch,
        allow_restricted=learning.app._interaction.allow_restricted) if not context.conversation_id.startswith('single:') else None
    if previous and not previous.get('unavailable'):
        refs.extend(dict(kind=ref['kind'], id=ref['id'], revision=ref['revision'],
            conversation_id=context.conversation_id, available=True,
            use_policy=ref.get('use_policy', context.use_policy)) for ref in previous['refs'])
    payload = dict(catalog=catalog, understandings=understandings, role=json.loads(context.role_json),
        previous_summary=previous, now=now.isoformat())
    if request and context.origin != 'plugin':
        with learning.app.store.read_connection() as db:
            execution = learning.app.execution.resolve(task_id)
            row = db.execute("""SELECT w.origin,w.criteria,s.number,s.progress,a.goal,i.title AS topic
                FROM work_stage s JOIN work_item w USING(root_task) JOIN attention a ON a.id=s.attention_id
                LEFT JOIN interest_topic i ON i.id=w.topic_id AND i.use_policy='cloud_allowed' AND i.status='active'
                WHERE s.attention_id=? OR s.attention_id IN (SELECT attention_id FROM work_checkpoint WHERE source_task=?)
                ORDER BY s.number DESC LIMIT 1""", (execution.attention_id, task_id)).fetchone()
            if row:
                payload['work'] = dict(row)
            from deskpal.proactive.pursuits import current
            goal = current(db, task_id) if execution.goal_id else None
            if goal and (goal['use_policy']=='cloud_allowed' or learning.app._interaction.allow_restricted):
                payload['character_goal'] = {k:goal[k] for k in ('title','motivation','status','progress','decision_reason')}
    if management:
        payload['memory_requests'] = management
    rejections = learning.app.journal.rejected_authorizations(task_id)
    if rejections:
        payload['authorization_rejections'] = list(rejections)
    if batch is not None:
        payload['review_goal'] = batch.get('goal')
    # 宿主恢复实际可读原消息；模型旧理由不能冒充新的依据。
    source_refs: list[dict[str, Any]] = []
    if not request or batch is not None:
        source_refs = [ref for item in selected for ref in learning.store.refs(item.id)]
        if batch is not None:
            source_refs.extend(batch['sources'])
        emotion = payload['role'].get('current_emotion')
        if emotion:
            source_refs.extend(emotion['source'].get('refs', []))
    for ref in source_refs[:64]:
        if ref['kind'] == 'work_event' and ref.get('available', True):
            entry = learning.materials._entry(ref)
            if (entry and (restricted or entry['use_policy'] == 'cloud_allowed')
                    and not any(ref in row['refs'] for row in catalog.values())):
                catalog['source:work:' + ref['id']] = dict(**character_speaker, **entry, previously_organized=True)
                refs.append(ref)
            continue
        if ref['kind'] == 'plugin_experience' and ref.get('available', True):
            from deskpal.plugins.experiences import read as read_experience
            experience = read_experience(learning.app, ref['id'])
            if experience and (experience['use_policy'] != 'local_only' or learning.app._interaction.allow_restricted):
                catalog['source:plugin:' + ref['id']] = dict(experience, origin='plugin_experience',
                    role='assistant', available=True, refs=[ref], published=False, previously_organized=True,
                    source_task_id=ref['id'], source_session_id='plugin:' + experience['plugin_id'] + ':' + experience['account_id'] + ':' + experience['source_conversation'],
                    experience_metadata={key: experience[key] for key in ('plugin_id', 'account_id', 'source_conversation', 'events')})
                refs.append(ref)
            continue
        if ref['kind'] == 'reflection' and ref.get('available', True):
            from deskpal.proactive.reflection import read
            thought = read(learning.app, ref['id'])
            if thought and (thought['use_policy'] != 'local_only' or learning.app._interaction.allow_restricted):
                catalog['source:' + ref['id']] = dict(thought, origin='character_reflection',
                    role='assistant', available=True, refs=[ref], published=False)
                refs.append(ref)
            continue
        if ref['kind'] != 'dialogue_turn' or not ref.get('available', True):
            continue
        policy = learning.app._humanization.reference_policy(ref['kind'], ref['id'], ref['revision'])
        if policy is None or (policy == 'local_only' and not learning.app._interaction.allow_restricted):
            continue
        source_task = learning.app.tasks.get(ref['id'].rsplit(':', 1)[0])
        if source_task is None:
            continue
        key = 'source:' + ref['id']
        if key in catalog:
            continue
        is_user = ref['id'].endswith(':user')
        content = source_task.request if is_user else str((source_task.result or {}).get('response', ''))
        if not content or len(content.encode('utf-8')) > 8000:
            continue
        value = dict(content=content, role='user' if is_user else 'assistant',
            origin='user_message' if is_user else 'assistant_output', refs=[ref],
            published=True, **(user_speaker if is_user else character_speaker),
            available=True, use_policy=policy, created_at=source_task.created_at.isoformat())
        if len(json.dumps(payload, ensure_ascii=False).encode('utf-8')) + len(json.dumps(value, ensure_ascii=False).encode('utf-8')) > 85000:
            continue
        catalog[key] = value
        refs.append(ref)
    # 整个历史单元按预算省略；不截断原话或否定词。
    while len(json.dumps(payload, ensure_ascii=False).encode('utf-8')) > 90000 and understandings:
        if management and any(understandings[-1]['id'] in row['targets'] for row in management):
            raise WorkflowBlocked('Memory management context exceeds budget')
        removed = understandings.pop()
        catalog.pop(removed['original_source_key'])
        items.pop(removed['id'])
        refs = [ref for ref in refs if not (ref['kind'] == 'memory' and ref['id'] == removed['id'])]
    # 不把本轮刚刚明确处理的事项再交给自动整理改一遍。
    touched = {obs['output'].get('id') for obs in observations if obs.get('tool_name') in
               {'attention_schedule', 'attention_update', 'attention_end', 'work_checkpoint'} and isinstance(obs.get('output'), dict)}
    if context.origin != 'plugin':
        pending = attention_management.for_learning(learning.app.proactive, task_id, context.conversation_id, refs)
        candidates = [row for row in pending if row['id'] not in touched]
        if candidates:
            payload['pending_attention'] = candidates
            if len(json.dumps(feedback_view(payload), ensure_ascii=False).encode()) > 95000:
                payload.pop('pending_attention')
    return payload, refs, items
