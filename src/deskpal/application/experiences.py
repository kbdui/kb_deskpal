"""由有效情景记忆和执行账本即时组织经历，复用学习关联、回执与复查事务。"""

from datetime import datetime
import json
from typing import TYPE_CHECKING

from deskpal.agent.context import PreparedTurn
from deskpal.memory.contracts import ClaimType, MemoryDraft, MemoryItem, MemorySource, MemoryStatus, UsePolicy
from deskpal.memory.feedback import FeedbackValidationError, moment
from deskpal.memory.retrieval import _score, _terms
from deskpal.workflow.experience import read
from deskpal.workflow.models import WorkflowBlocked

if TYPE_CHECKING:
    from .learning import FeedbackLearning


def _current(item: MemoryItem, now: datetime) -> bool:
    return (item.status == MemoryStatus.ACCEPTED and item.draft.destination == 'episode'
            and item.source.content != '[原消息已清除]'
            and (not item.draft.valid_from or item.draft.valid_from <= now)
            and (not item.draft.valid_to or item.draft.valid_to > now))


def _events(links: list[dict]) -> set[str]:
    # 聊天、工具和思考可能都来自同一个任务。只靠另一条记忆转述不构成新事件。
    events = set()
    for ref in links:
        if not ref.get('available', True):
            continue
        if ref['kind'] in ('dialogue_turn', 'tool_result'):
            events.add(ref['id'].rsplit(':', 1)[0])
        elif ref['kind'] in ('reflection', 'work_event', 'plugin_experience'):
            events.add(ref['id'])
    return events


def _tokens(events: set[str]) -> dict[str, str]:
    return {'experience:' + task: 'v1' for task in events}


class ExperienceIndex:
    def __init__(self, learning: 'FeedbackLearning') -> None:
        self.app, self.store = learning.app, learning.store

    def _episodes(self, items, now: datetime) -> list[dict]:
        rows = []
        with self.app.store.read_connection() as db:
            for item in items:
                if not _current(item, now):
                    continue
                links = self.store.refs(item.id)
                events = _events(links)
                if not events or len(events) > 8:
                    continue
                labels, outcomes, groups = [], [], set()
                for task in sorted(events):
                    work = read(db, task)
                    if not work or (work['use_policy'] != 'cloud_allowed' and
                                    item.source.use_policy.value != 'local_only'):
                        continue
                    meta = work['experience_metadata']
                    groups.update(meta['goals'] + meta['topics'] + [meta['root']])
                    labels.extend(meta['related'])
                    outcomes.append(work['content'])
                rows.append(dict(item=item, events=events, groups=groups,
                    details=dict(related=list(dict.fromkeys(labels))[:3],
                        outcomes=[text for text in outcomes if len(text.encode()) <= 1024][:2],
                        reason=item.draft.reason, uncertainty=item.draft.uncertainty)))
        covered = self.store.organized_messages(_tokens(set().union(*(row['events'] for row in rows))))
        for row in rows:
            row['details']['fresh'] = bool(_tokens(row['events']).keys() - covered)
        return rows

    def select(self, now: datetime) -> list[dict]:
        # 固定一页近期材料，轮转一页历史材料，旧经历不会永久被最近的记录挤掉。
        restricted = self.app._interaction.allow_restricted
        items = self.store.episode_page(now, restricted, 0)
        if len(items) == 32:
            offset = int(self.app.proactive._meta('experience_offset') or 32)
            older = self.store.episode_page(now, restricted, offset)
            self.app.proactive._meta('experience_offset', str(offset + 32 if len(older) == 32 else 32))
            items.extend(older)
        rows = self._episodes(items, now)
        anchor = next((row for row in rows if row['details']['fresh']), None)
        if not anchor:
            return []
        # 首选同一目标、主题或连续工作的其他阶段，再选新材料和较早经历作对照。
        text = anchor['item'].draft.content
        terms = _terms(text)
        rows.sort(key=lambda row: (row is not anchor, not (anchor['groups'] & row['groups']),
                                   -_score(text, terms, row['item'].draft.content),
                                   not row['details']['fresh'], row['item'].source.created_at))
        seen, refs = set(), []
        for row in rows:
            if seen & row['events']:
                continue
            item = row['item']
            refs.append(dict(kind='memory', id=item.id, revision=item.revision))
            seen.update(row['events'])
            if len(refs) == 6:
                break
        return refs if len(refs) >= 2 else []

    def supporting(self, refs: list[dict], now: datetime) -> list[MemoryItem]:
        ids = {r['id']: r['revision'] for r in refs if r['kind'] == 'memory' and r.get('available', True)}
        live = self.store.selected(ids, now, self.app._interaction.allow_restricted)
        return [live[key] for key, revision in ids.items() if key in live and live[key].revision == revision
                and _current(live[key], now)]

    def build_input(self, refs: list[dict], context: PreparedTurn) -> tuple[dict, list, dict]:
        now = self.app.proactive.clock()
        rows = self._episodes(self.supporting(refs, now), now)
        if len(rows) != len(refs) or not 2 <= len(rows) <= 6 or not any(r['details']['fresh'] for r in rows):
            raise WorkflowBlocked('Experience batch no longer available')
        catalog, covered = {}, {}
        for index, row in enumerate(rows):
            tokens = _tokens(row['events'])
            if covered.keys() & tokens.keys():
                raise WorkflowBlocked('Repeated experience evidence')
            covered.update(tokens)
            item = row['item']
            catalog[f'episode{index}'] = dict(content=item.draft.content, role='evidence', origin='episode',
                created_at=item.source.created_at.isoformat(), use_policy=item.source.use_policy.value,
                refs=[refs[index]], experience_metadata=row['details'])
        # 材料偏长时整体移除辅助解释，保留完整经历正文及不确定性。
        if len(json.dumps(catalog, ensure_ascii=False).encode()) > 56000:
            for entry in catalog.values():
                details = entry['experience_metadata']
                entry['experience_metadata'] = dict(fresh=details['fresh'], uncertainty=details['uncertainty'])
        prior = self.store.recent_insights(now, self.app._interaction.allow_restricted, 'character:' + context.role_id)
        checks = [dict(kind='memory', id=s.id, revision=s.revision) for s in prior]
        payload = dict(experience_synthesis=True, catalog=catalog, understandings=[], _coverage=covered,
                       _restricted_prior=any(s.source.use_policy == UsePolicy.LOCAL_ONLY for s in prior),
                       previous_insights=[dict(content=s.draft.content, status=s.status.value) for s in prior],
                       role=json.loads(context.role_json), now=now.isoformat())
        return payload, refs + checks, {s.id: s for s in prior}

    @staticmethod
    def draft(row: dict, payload: dict, context: PreparedTurn) -> tuple[MemorySource, MemoryDraft]:
        # 原经历的引文只用于校验。角色此刻写下的感想是新原文，依据单独关联到各段经历的确切版本。
        from deskpal.memory.coordinator import _content
        _content(row['content'])
        subject = 'character:' + context.role_id
        restricted = context.use_policy == 'local_only' or payload['_restricted_prior'] or any(
            entry['use_policy'] == 'local_only' for entry in payload['catalog'].values())
        source = MemorySource(row['content'], origin='character_reflection', task_id=context.task_id,
            session_id=context.conversation_id, use_policy=UsePolicy.LOCAL_ONLY if restricted else UsePolicy.CLOUD_ALLOWED,
            speaker_id=subject, speaker_name='当前角色', speaker_kind='character', channel='deskpal',
            created_at=datetime.fromisoformat(payload['now']))
        draft = MemoryDraft(row['content'], row['content'], subject=subject, predicate='experience_synthesis',
            claim_type=ClaimType.HYPOTHESIS, reason=row['reason'], uncertainty=row['uncertainty'],
            review_after=moment(row['review_after']), archive_after=moment(row['archive_after']),
            valid_from=moment(row['valid_from']), valid_to=moment(row['valid_to']))
        return source, draft

    @staticmethod
    def validate(result: dict, catalog: dict) -> None:
        if len(result['memories']) > 1 or any(value for key, value in result.items() if key != 'memories'):
            raise FeedbackValidationError('fields_invalid', 'feedback')
        for row in result['memories']:
            sources = [catalog[key] for key in set(row['sources'])]
            if (len(sources) < 2 or not any(s['experience_metadata']['fresh'] for s in sources)
                    or row['subject'] or row['claim_type'] != 'hypothesis' or row['destination'] != 'facts'):
                raise FeedbackValidationError('source_invalid', 'memories')
            if not any(row['quote'] in s['content'] for s in sources):
                raise FeedbackValidationError('quote_invalid', 'quote')
