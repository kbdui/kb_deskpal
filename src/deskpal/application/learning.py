"""应用层同步反馈与独立整理入口；模型等待期间不持数据库或发布锁。"""
from dataclasses import replace, asdict
from datetime import datetime, timezone, timedelta
import json
from typing import Any, TYPE_CHECKING
from uuid import uuid4
from threading import RLock

from deskpal.agent.context import PreparedTurn
from deskpal.conversation.models import ConversationRef
from deskpal.llm.errors import LLMError, RetryableLLMError
from deskpal.memory.contracts import ClaimType, MemoryDraft, MemoryItem, MemorySource, MemoryStatus, UsePolicy, RetrievalBundle, RevisionConflict
from deskpal.memory.coordinator import MemoryCoordinator
from deskpal.memory.feedback import evaluate, feedback_view, moment, FeedbackValidationError
from deskpal.memory.learning_store import LearningStore
from deskpal.memory.models import MemoryKind
from deskpal.memory.retrieval import _lexical, _terms
from deskpal.workflow.models import WorkflowBlocked, TaskCancellationRequested
from deskpal.tasks.models import TaskStatus

if TYPE_CHECKING:
    from .service import ApplicationService


# 将既有提交校验转换为固定诊断类别；不持久化异常文本或模型输出。
_COMMIT_RULES = {
    'Follow-up is outside the supported check window': 'followup_window',
    'Follow-up requires actual available evidence': 'followup_evidence',
    'Inferred growth requires an existing buffer': 'habit_buffer',
    'Inferred habit must review and consume its buffer': 'habit_adoption',
    'Explicit habit needs an actual user request': 'habit_authority',
    'Habit requires actual evidence': 'habit_evidence',
    'Unknown or repeated review target': 'review_target',
    'Habit adoption requires role delivery': 'role_delivery',
    'Temporal change requires an existing fact': 'temporal_fact',
    'Invalid merge target': 'merge_target',
    'Emotion requires an actual exchange or event': 'emotion_evidence',
}


class _DeferReview(Exception):
    """在两次模型调用之间交回唯一工作线程。"""


class FeedbackLearning:
    def __init__(self, app: 'ApplicationService', memory: MemoryCoordinator) -> None:
        self.app, self.memory = app, memory
        # 生产装配保证具体持久化适配器；Core 只依赖 TurnFeedback 协议。
        from deskpal.memory.repository import SQLiteMemoryRepository
        if not isinstance(memory.repository, SQLiteMemoryRepository):
            raise ValueError('Feedback requires the owned memory repository')
        self.repository = memory.repository
        self.store = LearningStore(self.repository)
        self._delivery_lock = RLock()
        from .deferred_learning import DeferredLearningSources
        self.materials = DeferredLearningSources(app, self.store)
        from .experiences import ExperienceIndex
        self.experiences = ExperienceIndex(self)
        # 旧版已明确保存的内容也补接真实消息关联；不推测缺失会话。
        for memory_id, task in self.store.unlinked():
            link = app._humanization.turn(task)
            if link:
                self.store.link(memory_id, [dict(kind='dialogue_turn', id=task + ':user',
                    revision=link['sequence'], conversation_id=link['conversation_id'], available=True)])

    def _source_valid(self, refs: list[dict[str, Any]]) -> None:
        for ref in refs:
            if ref['kind'] == 'memory':
                item = self.repository.get(ref['id'])
                if (item is None or item.status == MemoryStatus.DELETED or item.revision != ref['revision']
                        or (item.source.use_policy != UsePolicy.CLOUD_ALLOWED and not self.app._interaction.allow_restricted)):
                    raise WorkflowBlocked('Learning source changed')
            elif ref['kind'] == 'dialogue_turn' and ref.get('available', True):
                policy = self.app._humanization.reference_policy('dialogue_turn', ref['id'], ref['revision'])
                if policy is None:
                    # 本轮用户消息尚未发布，但真实任务和本轮归属已由宿主登记。
                    root = ref['id'].rsplit(':', 1)[0]
                    task = self.app.tasks.get(root)
                    turn = self.app._humanization.turn(root)
                    current = (ref['id'].endswith(':user') and task is not None
                        and task.status in {TaskStatus.CREATED, TaskStatus.PLANNING, TaskStatus.RUNNING}
                        and turn is not None and turn['sequence'] == ref['revision'])
                    policy = self.app._humanization.reference_policy('dialogue_turn', root, 1) if current else None
                if policy is None or (policy == 'local_only' and not self.app._interaction.allow_restricted):
                    raise WorkflowBlocked('Learning original message is no longer available')

            elif ref['kind'] == 'work_event':
                event = self.materials._entry(ref)
                if event is None or (event['use_policy'] == 'local_only' and not self.app._interaction.allow_restricted):
                    raise WorkflowBlocked('Work event is no longer available')
            elif ref['kind'] == 'reflection':
                from deskpal.proactive.reflection import read
                value = read(self.app, ref['id'])
                if (ref['revision'] != 1 or value is None
                        or (value['use_policy'] == 'local_only' and not self.app._interaction.allow_restricted)):
                    raise WorkflowBlocked('Internal reflection is no longer available')
            elif ref['kind'] == 'plugin_experience':
                from deskpal.plugins.experiences import read
                value = read(self.app, ref['id'])
                if (ref['revision'] != 1 or value is None or
                        (value['use_policy'] == 'local_only' and not self.app._interaction.allow_restricted)):
                    raise WorkflowBlocked('Plugin experience is no longer available')

    def recover(self) -> None:
        """只投递已提交的角色调整，绝不重新运行来源任务或盲目覆盖新角色。"""
        from .learning_delivery import deliver
        with self._delivery_lock:
            self._recover_summaries()
            for row in self.store.pending_effects():
                deliver(self, row)

    def _recover_summaries(self) -> None:
        from deskpal.conversation.runtime import ConversationConflict
        for row in self.store.pending_summaries():
            try:
                payload = json.loads(row['payload'])
                with self.app._privacy.publication(row['privacy_epoch']):
                    self.app._conversation_repository.save_context_summary(
                        row['conversation_id'], row['conversation_epoch'], payload['expected_revision'],
                        payload['content'], tuple(ConversationRef(**ref) for ref in payload['refs']),
                        delivery_id=row['job_id'], reset_sources=payload.get('reset_sources', False))
                self.store.summary_status(row['job_id'], 'applied')
            except (ConversationConflict, WorkflowBlocked, KeyError):
                # 已清空会话或更新版本胜出时，旧摘要不能覆盖新内容。
                self.store.summary_status(row['job_id'], 'invalidated', 'summary_source_changed')
            except Exception:
                self.store.summary_status(row['job_id'], 'pending', 'summary_delivery_failed')
                continue

    def review_candidates(self, now: datetime) -> list[dict[str, Any]]:
        """全体有效记录中选有界批次；已看修订和尝试时间分开，遗漏项不会被假记完成。"""
        attempts = json.loads(self.app.proactive._meta('review_attempts') or '{}')
        return self.store.due(now, self.app._interaction.allow_restricted, attempts)

    def _note_review_attempt(self, items: dict[str, MemoryItem]) -> None:
        """轮转记录不代表复查成功；无输出和失败项仍有资格在后续批次出现。"""
        with self.app.store.transaction():
            attempts = json.loads(self.app.proactive._meta('review_attempts') or '{}')
            stamp = self.app.proactive.clock().timestamp()
            for item in items.values():
                old = attempts.get(item.id, {})
                attempts[item.id] = dict(revision=item.revision, at=stamp,
                    count=old.get('count', 0) + 1 if old.get('revision') == item.revision else 1)
            self.app.proactive._meta('review_attempts', json.dumps(attempts))

    def planning_materials(self, task_id: str) -> dict[str, Any]:
        """把少量实际未整理正文交给已有规划判断；不据数量启动学习。"""
        items = []
        for material in self.materials.select():
            entry = self.materials.load(material)
            if (entry is not None and (entry['use_policy'] != 'local_only'
                    or self.app._humanization.task_policy(task_id) == 'local_only')):
                items.append({key: entry[key] for key in
                    ('content', 'origin', 'role', 'created_at', 'speaker_name', 'refs') if key in entry})
        return dict(items=items)

    def _input(self, task_id: str, request: str, response: str, observations: tuple[dict[str, Any], ...],
               context: PreparedTurn, batch: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, MemoryItem]]:
        if batch and batch.get('synthesis'):
            return self.experiences.build_input(batch['refs'], context)
        from .learning_context import build_input
        return build_input(self, task_id, request, response, observations, context, batch)

    def _lookup_organized_history(self, query: str, context: PreparedTurn, payload: dict[str, Any],
                                  refs: list[dict[str, Any]]) -> None:
        """Read bounded, eligible source turns in the current conversation."""
        terms = tuple(dict.fromkeys((query, *sorted(_terms(query), key=lambda term: (-len(term), term)))))
        turns = self.app._conversation_repository.load(context.conversation_id, context.conversation_epoch,
            context.sequence, search_terms=terms)
        organized = self.store.organized_messages({turn.task_id + ':' + side: body
            for turn in turns for side, body in (('user', turn.request), ('assistant', turn.response))})
        ranked = sorted(
            (turn for turn in turns if self.app._interaction.allow_restricted or turn.use_policy != 'local_only'),
            key=lambda turn: (-_lexical(query, turn.request + '\n' + turn.response), -turn.sequence))
        catalog = payload['catalog']
        size = 0
        count = 0
        for turn in ranked:
            if count >= 3:
                break
            if size + turn.history_bytes > 8192:
                continue
            task = self.app.tasks.get(turn.task_id)
            if task is None:
                continue
            entries: dict[str, Any] = {}
            for side, body in (('user', turn.request), ('assistant', turn.response)):
                if not body:
                    continue
                ref = dict(kind='dialogue_turn', id=turn.task_id + ':' + side, revision=turn.sequence,
                    conversation_id=context.conversation_id, available=True, use_policy=turn.use_policy)
                entries[f'history_lookup{count}_{side}'] = dict(content=body, role=side, refs=[ref],
                    origin='user_message' if side == 'user' else 'assistant_output',
                    speaker_id='local:user' if side == 'user' else 'character:' + context.role_id,
                    speaker_name='用户' if side == 'user' else '当前角色',
                    speaker_kind='person' if side == 'user' else 'character', channel='deskpal', published=True,
                    use_policy=turn.use_policy, created_at=task.created_at.isoformat(), previously_organized=ref['id'] in organized)
            if not entries:
                continue
            lookup_refs = [entry['refs'][0] for entry in entries.values()]
            self._source_valid(lookup_refs)
            catalog.update(entries)
            if len(json.dumps(feedback_view(payload), ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > 95000:
                for key in entries:
                    del catalog[key]
                continue
            refs.extend(lookup_refs)
            size += turn.history_bytes
            count += 1
        payload['history_lookup_result'] = 'found' if count else 'no_match'

    def resume_work(self) -> None:
        """唯一后台的安全空闲边界：恢复未提交的评估，不重放来源工具。"""
        for job in self.store.recoverable():
            if self.app._closing or self.app.task_control.foreground_pending():
                return
            if job['task_id'] in self.store.organized_turns({job['task_id']}):
                self.store.finish(job['id'], 'cancelled', 'covered_by_later_learning')
                continue
            if job['attempts'] >= 3:
                self.store.finish(job['id'], 'failed', 'retry_budget_exhausted')
                continue
            try:
                self.app._privacy.check(job['privacy_epoch'])
                self._source_valid(json.loads(job['refs']))
                task = self.app.tasks.get(job['task_id'])
                if task is None or task.status in (TaskStatus.CANCELLED, TaskStatus.FAILED):
                    raise WorkflowBlocked('Learning source task is unavailable')
                snapshot = self.app.journal.get_plan(task.id)
                if (isinstance(task.result, dict) and
                        (task.result.get('organize_memory') is False or task.result.get('learning_receipt', {}).get('status') == 'skipped')
                        or snapshot is not None and not snapshot.plan.organize_memory) and not (snapshot and snapshot.plan.memory_requests):
                    self.store.finish(job['id'], 'cancelled', 'model_deferred')
                    continue
                turn = self.app._interaction.prepare(task.id, task.request, RetrievalBundle(epoch=self.memory.epoch))
                response = str((task.result or {}).get('response', snapshot.plan.reply if snapshot else ''))
                observations = tuple(asdict(attempt.result) for attempt in self.app.journal.attempts(task.id) if attempt.result)
                self._run(job['id'], 'turn', task.id, task.request, response, observations, turn)
            except (ValueError, WorkflowBlocked):
                self.store.finish(job['id'], 'cancelled', 'recovery_source_unavailable')
            finally:
                self.app._interaction.discard_tasks((job['task_id'],))

    @staticmethod
    def _references(row: dict[str, Any], catalog: dict[str, Any]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for key in row['sources']:
            for ref in catalog[key]['refs']:
                if ref not in result:
                    result.append(ref)
        return result

    def _draft(self, row: dict[str, Any], catalog: dict[str, Any], context: PreparedTurn,
               *, fresh: bool = False) -> tuple[MemorySource, MemoryDraft]:
        permitted = {'observed_event': {'tool_result', 'plugin_experience'}, 'user_report': {'user_message', 'user_confirmation'},
            'external_claim': {'user_message', 'user_confirmation', 'imported_document', 'plugin_experience'},
            'hypothesis': {'user_message', 'user_confirmation', 'tool_result', 'imported_document', 'assistant_output', 'character_reflection', 'plugin_experience'}}
        evidence = next((catalog[key] for key in row['sources'] if catalog[key].get('origin') in permitted[row['claim_type']]
            and catalog[key].get('available', True) and row['quote'] in catalog[key]['content']
            and (catalog[key]['origin'] != 'assistant_output' or bool(catalog[key].get('refs')))
            and (not fresh or not catalog[key].get('previously_organized'))), None)
        if evidence is None:
            raise FeedbackValidationError('quote_invalid', 'quote')
        from deskpal.memory.coordinator import _content
        _content(row['content'])
        _content(row['quote'])
        policy = ('local_only' if context.use_policy == 'local_only' or any(catalog[key].get('use_policy') == 'local_only'
                  for key in row['sources']) else 'cloud_allowed')
        source = MemorySource(row['quote'], id=uuid4().hex, origin=evidence['origin'],
            task_id=evidence.get('source_task_id', context.task_id), session_id=evidence.get('source_session_id', context.conversation_id),
            use_policy=UsePolicy(policy), created_at=datetime.fromisoformat(evidence['created_at']),
            **{key: evidence.get(key, '') for key in ('speaker_id', 'speaker_name', 'speaker_kind', 'channel')})
        draft = MemoryDraft(row['content'], row['quote'], claim_type=ClaimType(row['claim_type']),
            kind=MemoryKind.EPISODIC if row['destination'] == 'episode' else MemoryKind.SEMANTIC,
            subject=row.get('subject') or (source.speaker_id if source.speaker_id not in ('', 'local:user') else 'user'),
            destination=row['destination'], reason=row['reason'], uncertainty=row['uncertainty'],
            review_after=moment(row['review_after']), archive_after=moment(row['archive_after']),
            valid_from=moment(row['valid_from']), valid_to=moment(row['valid_to']))
        return source, draft

    def finish(self, *, task_id: str, request: str, response: str,
               observations: tuple[dict[str, Any], ...], context: PreparedTurn | None) -> tuple[str, ...]:
        if context is None or self.memory.mode == 'paused':
            return ()
        # 管理工具可能已刷新本轮人格，使用最新的宿主快照。
        context = self.app._interaction.current_turn(task_id)
        if not context.conversation_id:
            # 独立任务保留真实的内部会话归属，不查询不存在的持久会话摘要。
            link = self.app._humanization.turn(task_id)
            if link is None or not link['conversation_id'].startswith('single:'):
                raise WorkflowBlocked('Missing standalone turn identity')
            context = replace(context, conversation_id=link['conversation_id'])
        return self._run('turn:' + task_id, 'turn', task_id, request, response, observations, context)

    def receipt(self, task_id: str) -> dict[str, Any]:
        """只报告本轮已提交的事实，不把一次模型提议当作保存成功。"""
        task = self.app.tasks.get(task_id)
        if task is not None and isinstance(task.result, dict):
            actual = task.result.get('learning_receipt', {})
            if actual.get('status') == 'skipped':
                return dict(actual)
        identity = 'turn:' + task_id
        return self._job_receipt(identity)

    def _job_receipt(self, identity: str) -> dict[str, Any]:
        job = self.store.job(identity)
        saved: list[dict[str, Any]] = []
        with self.repository._lock:
            has_management = self.repository._db.execute(
                "SELECT 1 FROM learning_record WHERE job_id=? AND action='management' LIMIT 1", (identity,)).fetchone() is not None
        if job and job['status'] == 'completed':
            with self.store.memory._lock:
                rows = self.store.memory._db.execute(
                    'SELECT memory_id,action FROM learning_record WHERE job_id=? AND memory_id IS NOT NULL LIMIT 8',
                    (identity,)).fetchall()
                for row in rows:
                    item = self.memory.repository.get(row['memory_id'])
                    if item is not None:
                        saved.append(dict(id=item.id, status=item.status.value, action=row['action'],
                            **({'content': item.draft.content} if has_management and item.status != MemoryStatus.DELETED else {})))
        reports = []
        with self.repository._lock:
            for row in self.repository._db.execute(
                    "SELECT understanding FROM learning_record WHERE job_id=? AND action='management' ORDER BY rowid", (identity,)):
                reports.append(json.loads(row[0]))
            delivery = self.repository._db.execute("SELECT status,json_extract(payload,'$._delivery') FROM learning_role_outbox WHERE job_id=?", (identity,)).fetchone()
            summary = self.repository._db.execute('SELECT status FROM learning_summary_outbox WHERE job_id=?', (identity,)).fetchone()
        status = job['status'] if job else 'not_run'
        states = [item[0] for item in (delivery, summary) if item]
        progress = json.loads(delivery[1]) if delivery and delivery[1] else {}
        if summary:
            progress['summary'] = {'status': summary[0]}
        if status == 'completed' and 'pending' in states:
            status = 'delivery_pending'
        if status == 'completed' and 'invalidated' in states:
            status = 'delivery_partial'
        return dict(status=status, saved_understandings=saved,
                    **({'delivery': progress} if progress else {}), **({'management': reports} if reports else {}))

    def _release_turn_sources(self, task_id: str, changes: dict[str, Any], forgotten: list[str]) -> None:
        """先更新当前轮次所依赖的快照，避免把本次遗忘误判成外部修改。"""
        if not changes:
            return
        ids = set(changes)
        if self.app._interaction.has_turn(task_id):
            self.app._interaction.settle_learning(task_id, ids, drop_summary=bool(forgotten))
        else:
            snapshot_context = self.app._humanization.context(task_id, 'planning')
            if snapshot_context:
                from .interaction import _refs
                items = tuple(item for item in snapshot_context['items']
                    if not (forgotten and item.get('kind') == 'conversation_summary')
                    and not any(kind == 'memory' and name in ids for kind, name, _ in _refs(item.get('refs', ()))))
                from .recall import update_selection
                self.app._humanization.renew_memory(task_id, '', 0, update_selection(items, removed=ids))
        self.app.core.release_memory(task_id, ids)
        # 先撤下依赖，再持久化后续快照；删除不能擦除实际聊天正文。
        with self.app.store.transaction() as db:
            for identity in ids:
                db.execute("DELETE FROM dependency WHERE task_id=? AND kind='memory' AND object_id=?", (task_id, identity))
                db.execute("DELETE FROM context_dependency WHERE task_id=? AND kind='memory' AND object_id=?", (task_id, identity))
        snapshot = self.app.journal.get_plan(task_id)
        task = self.app.tasks.get(task_id)
        if snapshot and any(ref[0] in ids for ref in snapshot.memory_refs) and task and task.status in (TaskStatus.RUNNING, TaskStatus.PLANNING):
            from deskpal.planner.models import Plan
            self.app.journal.save_round(task_id, Plan(snapshot.plan.reply, action=snapshot.plan.action,
                organize_memory=snapshot.plan.organize_memory, memory_requests=snapshot.plan.memory_requests),
                tuple(self.app.tools.list_tools()), str(self.app.core.workspace_dir),
                tuple(ref for ref in snapshot.memory_refs if ref[0] not in ids))

    def _settle_memory_changes(self, task_id: str, changes: dict[str, Any], forgotten: list[str]) -> None:
        """重启时没有当前轮次，需先恢复快照，再清理其它引用。"""
        if not self.app._interaction.has_turn(task_id):
            self._release_turn_sources(task_id, changes, forgotten)
        for identity in changes:
            self.app._conversation_repository.invalidate_memory_summaries(identity)
        for identity in forgotten:
            affected = self.app.journal.scrub_memory(identity, keep_task=task_id)
            self.app.core.revoke_pending(affected)
            self.app._dispatcher.clear_cached(affected)

    def review(self, command_id: str, context: PreparedTurn, batch: dict[str, Any] | None = None) -> tuple[str, ...]:
        """P5/独立整理复用同一协议；不发布聊天、不调用来源工具。"""
        if not command_id or len(command_id) > 200:
            raise ValueError('Review requires stable work identity')
        return self._run('review:' + command_id, 'review', context.task_id, '', '', (), context, batch)

    def run_review(self, command_id: str) -> None:
        """由唯一 Dispatcher 调用；内部工作不发布消息，也没有工具执行能力。"""
        if self.app._closing or self.app._cleanup_pending or self.app._humanization.privacy()['blocked']:
            return
        prior = self.store.job('review:' + command_id)
        if prior and prior['status'] in ('completed', 'cancelled'):
            return
        saved = self.app.proactive._meta('review_batch:' + command_id)
        if not saved:
            self.app.proactive.freeze_review(command_id, self.review_candidates(self.app.proactive.clock()),
                materials=self.materials.select())
            saved = self.app.proactive._meta('review_batch:' + command_id)
        batch = json.loads(saved)
        if batch.get('attention_id'):
            with self.app.store.read_connection() as db:
                attention = db.execute('SELECT * FROM attention WHERE id=?', (batch['attention_id'],)).fetchone()
            if attention is None or not self.app.proactive.valid(dict(attention)) or attention['status'] != 'running':
                return
            batch['goal'] = attention['goal']
        task = self.app.tasks.get(prior['task_id']) if prior else None
        try:
            # 上面的状态检查与创建任务之间仍可能发生清理，以实际创建结果为准。
            if task is None:
                try:
                    task = self.app.tasks.create('内部维护复查')
                except WorkflowBlocked:
                    return  # 尚未开始工作，不消耗模型次数、不写完成覆盖。
            if task.status == TaskStatus.CREATED:
                self.app.tasks.update_status(task.id, TaskStatus.PLANNING)
                self.app.tasks.update_status(task.id, TaskStatus.RUNNING)
            role = getattr(self.app.core.companion_runtime, 'context')('single:' + task.id, 0, task.id,
                allow_restricted=self.app._interaction.allow_restricted)
            context = PreparedTurn(task.id, self.app._humanization.privacy()['epoch'],
                conversation_id='single:' + task.id, role_id=role['role_id'], role_revision=role['revision'],
                role_json=json.dumps(role, ensure_ascii=False), profile_id=self.app._interaction.profile_id,
                runtime_id=self.app._interaction.runtime_id)
            warnings = self.review(command_id, context, batch)
            stamp = self.app.proactive.clock().timestamp()
            job = self.store.job('review:' + command_id)
            if not job or job['status'] != 'completed':
                with self.app.store.transaction() as db:
                    db.execute('DELETE FROM proactive_meta WHERE key=?', ('review_batch:' + command_id,))
                self.app.tasks.update_status(task.id, TaskStatus.FAILED, error='内部整理未完成')
                return
            coverage = json.loads(self.app.proactive._meta('review_coverage') or '{}')
            for row in self.store.records(100):
                if row['job_id'] == 'review:' + command_id and row['memory_id'] and row['action'] in {'retain', 'adopt', 'update', 'archive', 'merge'}:
                    current = self.repository.get(row['memory_id'])
                    if current:
                        coverage[current.id] = dict(revision=current.revision, at=stamp)
            self.app.proactive._meta('review_coverage', json.dumps(coverage))
            with self.app.store.transaction() as db:
                db.execute('DELETE FROM proactive_meta WHERE key=?', ('review_batch:' + command_id,))
            self.app.tasks.update_status(task.id, TaskStatus.COMPLETED,
                result={'internal_learning': True, 'task_purpose': 'memory_review', 'delivery': 'silent',
                        'learning_receipt': self._job_receipt('review:' + command_id), 'warnings': list(warnings)})
        except _DeferReview:
            self.app.enqueue_learning_review(command_id)
            return
        except Exception:
            if task is None:
                raise  # 非预期的存储/创建故障仍须暴露，不能伪装成正常跳过。
            if self.store.job('review:' + command_id) is None:
                self.store.register('review:' + command_id, kind='review', task_id=task.id,
                    conversation_id='single:' + task.id, conversation_epoch=0,
                    privacy_epoch=self.app._humanization.privacy()['epoch'], role_revision=0, refs=batch['refs'])
                self.store.finish('review:' + command_id, 'cancelled', 'frozen_source_unavailable')
            self.app.tasks.update_status(task.id, TaskStatus.FAILED, error='内部整理未完成')

    def _run(self, identity: str, kind: str, task_id: str, request: str, response: str,
             observations: tuple[dict[str, Any], ...], context: PreparedTurn, batch: dict[str, Any] | None = None) -> tuple[str, ...]:
        if kind == 'turn' and task_id in self.store.organized_turns({task_id}):
            return ()
        payload, refs, items = self._input(task_id, request, response, observations, context, batch)
        if kind == 'review':
            payload['catalog'].pop('user', None)
            payload['catalog'].pop('assistant', None)
            refs = [ref for ref in refs if not ref['id'].startswith(task_id + ':')]
        job = self.store.register(identity, kind=kind, task_id=task_id, conversation_id=context.conversation_id,
            conversation_epoch=context.conversation_epoch, privacy_epoch=context.privacy_epoch,
            role_revision=context.role_revision, refs=refs)
        if job['status'] in ('completed', 'cancelled'):
            return ()
        can_lookup = (kind == 'turn' and context.origin == 'user' and bool(context.conversation_id)
                      and not context.conversation_id.startswith('single:'))
        lookup_used = False
        def guard() -> None:
            self.app._privacy.check(context.privacy_epoch)
            if self.app._closing:
                raise TaskCancellationRequested('Application closing')
            task = self.app.tasks.get(task_id)
            if task is not None and task.cancel_requested:
                raise TaskCancellationRequested('Task cancellation requested')
            if kind == 'turn':
                self.app._interaction.check(task_id)
            else:
                role = getattr(self.app.core.companion_runtime, 'context')(context.conversation_id, 0, task_id,
                    allow_restricted=self.app._interaction.allow_restricted)
                if role['revision'] != context.role_revision:
                    raise WorkflowBlocked('Role changed during review')
            self._source_valid(refs)
            if batch and any(self.materials.load(material) is None for material in batch.get('materials', [])):
                raise WorkflowBlocked('Deferred learning material changed while reviewing')
            if kind == 'review' and (identity.startswith('review:proactive-review:') or (batch and batch.get('attention_id'))):
                if not self.app.config.proactive.enabled or self.memory.mode != 'automatic':
                    raise WorkflowBlocked('Automatic follow-up disabled during review')
                if identity.startswith('review:proactive-review:'):
                    with self.app.store.read_connection() as db:
                        enabled = db.execute("SELECT enabled FROM proactive_method WHERE name='fallback'").fetchone()[0]
                    if not enabled:
                        raise WorkflowBlocked('Review trigger disabled during evaluation')
            if batch and batch.get('attention_id'):
                with self.app.store.read_connection() as db:
                    attention = db.execute('SELECT * FROM attention WHERE id=?', (batch['attention_id'],)).fetchone()
                if attention is None or attention['status'] != 'running' or not self.app.proactive.valid(dict(attention)):
                    raise WorkflowBlocked('Scheduled maintenance changed while reviewing')
        correction_code, correction_field = '', ''
        correction_diagnostics: dict[str, Any] = {}
        for _ in range(max(0, 3 - job['attempts'])):
            if kind == 'review' and self.app.task_control.foreground_pending():
                self.store.finish(identity, 'pending', 'waiting_for_foreground')
                raise _DeferReview
            attempt = self.store.attempt(identity)
            stage, evaluation_started = 'validate', False
            outcome = 'source_invalidated'
            attempt_diagnostics = dict(learning_kind=kind, learning_attempt=attempt, learning_attempt_limit=3,
                learning_correction=int(bool(correction_code)), learning_catalog_count=len(payload.get('catalog', {})),
                learning_understanding_count=len(payload.get('understandings', [])))
            try:
                guard()
                # 证据保持原批次；只刷新事实时钟，避免等待/重试后仍按旧 now 安排复查。
                payload['now'] = self.app.proactive.clock().isoformat()
                payload['history_lookup_available'] = can_lookup and not lookup_used and attempt < 3
                provider = (self.app._interaction.calls(task_id, 'memory_evaluation') if kind == 'turn' else
                            self.app._interaction.gateway.bind(task_id, 'memory_evaluation', guard))
                if not payload.get("experience_synthesis"):
                    self._note_review_attempt(items)
                evaluation_started = True
                result = evaluate(provider, payload, correction=bool(correction_code),
                    correction_code=correction_code, correction_field=correction_field,
                    correction_diagnostics=correction_diagnostics)
                guard()
                if 'history_query' in result:
                    outcome = 'history_lookup'
                    lookup_used = True
                    self._lookup_organized_history(result['history_query'], context, payload, refs)
                    guard()
                    self.app._interaction.gateway.annotate(task_id, 'memory_evaluation', {'processing_code': 'ok'})
                    correction_code, correction_field = '', ''
                    correction_diagnostics = {}
                    continue
                stage = 'commit'
                self._commit(identity, result, payload, items, context, guard)
                outcome = 'saved'
                self.app._interaction.gateway.annotate(task_id, 'memory_evaluation', {'processing_code': 'ok'})
                return ()
            except RetryableLLMError as error:
                stage, outcome = 'model', 'provider_failure'
                self.store.finish(identity, 'pending' if kind == 'review' and attempt < 3 else 'failed', 'temporary_model_failure')
                # 超时没有产生新提议，不能清掉此前已确认的字段/时间错误。
                # 后续仍带同一份纠错诊断；新校验错误或补查换入资料时再更新它。
                delay = min(1.0, .25 * 2 ** (attempt - 1)) if attempt < 3 else 0.0
                self.app._interaction.gateway.annotate(task_id, 'memory_evaluation',
                    {'processing_code': error.code, 'retry_delay_ms': int(delay * 1000)})
                if delay:
                    try:
                        guard()
                        self.app._rule_stop.wait(delay)
                        guard()
                    except (WorkflowBlocked, TaskCancellationRequested):
                        self.store.finish(identity, 'cancelled', 'source_or_task_invalidated')
                        raise
            except (WorkflowBlocked, TaskCancellationRequested):
                outcome = 'source_invalidated'
                self.store.finish(identity, 'cancelled', 'source_or_task_invalidated')
                raise
            except LLMError as error:
                stage, outcome = 'model', 'provider_failure'
                self.app._interaction.gateway.annotate(task_id, 'memory_evaluation', {'processing_code': error.code})
                self.store.finish(identity, 'failed', 'permanent_model_failure')
                return ('本轮记忆整理未完成，模型连接或输出不支持重试；实际操作和回复正常提交。',)
            except ValueError as error:
                current = self.store.job(identity)
                if current and current['status'] == 'completed':
                    outcome = 'delivery_pending'
                    return ('记忆已保存，后续状态投递将在后台恢复时核对。',)
                if isinstance(error, RevisionConflict):
                    outcome = 'revision_conflict'
                    self.app._interaction.gateway.annotate(task_id, 'memory_evaluation', {'processing_code': 'revision_conflict'})
                    self.store.finish(identity, 'failed', 'revision_conflict')
                    return ('记忆来源修订已变化，本轮未覆盖新内容；请稍后复核。',)
                correction_code = error.code if isinstance(error, FeedbackValidationError) else 'proposal_invalid'
                outcome = 'input_limit' if correction_code == 'input_limit' else 'invalid_proposal'
                correction_field = error.field if isinstance(error, FeedbackValidationError) else 'feedback'
                details = (error.diagnostics if isinstance(error, FeedbackValidationError) else
                           {'processing_rule': _COMMIT_RULES.get(str(error), 'unknown')})
                stage = details.get('processing_stage', stage)
                correction_diagnostics = details
                self.app._interaction.gateway.annotate(task_id, 'memory_evaluation',
                    {'processing_code': correction_code, 'processing_field': correction_field, **details})
                self.store.finish(identity, 'pending' if kind == 'review' and attempt < 3 and correction_code != 'input_limit'
                                  else 'failed', 'invalid_feedback_proposal')
                if correction_code == 'input_limit':
                    return ('本轮记忆整理输入超出上限，未重发模型请求；实际操作和回复正常提交。',)
                continue
            except Exception:
                current = self.store.job(identity)
                if current and current['status'] == 'completed':
                    outcome = 'delivery_pending'
                    return ('记忆已保存，后续状态投递将在后台恢复时核对。',)
                self.store.finish(identity, 'failed', 'evaluation_or_commit_failed')
                outcome = 'commit_failed'
                self.app._interaction.gateway.annotate(task_id, 'memory_evaluation', {'processing_code': 'commit_failed'})
                return ('本轮记忆整理未完成，已保留工作记录；实际操作和回复正常提交。',)
            finally:
                if evaluation_started:
                    self.app._interaction.gateway.annotate(task_id, 'memory_evaluation',
                        {**attempt_diagnostics, 'processing_stage': stage, 'learning_outcome': outcome})
        return ('本轮记忆整理重试已用尽；实际操作和回复正常提交。',)

    def _check_pending_deadline(self, draft: MemoryDraft, status: MemoryStatus) -> None:
        # 模型返回期间也可能已过所选时间，按实际提交时间再核对。
        if status in (MemoryStatus.CANDIDATE, MemoryStatus.DISPUTED) and (
                draft.review_after is None or draft.review_after <= self.app.proactive.clock()):
            raise FeedbackValidationError('time_invalid', 'feedback.review_after', processing_rule='review_schedule')
        if status in (MemoryStatus.CANDIDATE, MemoryStatus.DISPUTED) and (
                draft.archive_after is None or draft.archive_after <= self.app.proactive.clock()
                or (draft.review_after is not None and draft.review_after > draft.archive_after)):
            raise FeedbackValidationError('time_invalid', 'feedback.archive_after', processing_rule='archive_schedule')

    def _commit(self, identity: str, result: dict[str, Any], payload: dict[str, Any],
                items: dict[str, MemoryItem], context: PreparedTurn, guard: Any) -> None:
        from deskpal.memory.management import validate_result
        synthesis = payload.get('experience_synthesis')
        if synthesis:
            self.experiences.validate(result, payload['catalog'])
        reports = validate_result(result, payload)
        items = dict(items)
        catalog = payload['catalog']
        forgotten = [row['id'] for row in result['reviews'] if row['decision'] == 'forget']
        changed: dict[str, tuple[str, int]] = {}
        role_habits: list[dict[str, Any]] = []
        snapshots = {row['id']: row['revision'] for row in payload.get('pending_attention', [])}
        attention_changes = [dict(id=row['id'], revision=snapshots[row['id']], end=row['action'] == 'end',
                                  **({'due_at': row['due_at']} if 'due_at' in row else {}))
                             for row in result.get('attention_changes', [])]
        followups: list[dict[str, Any]] = []
        for row in result.get('followups', []):
            due = moment(row['due_at'])
            if due is None or due > self.app.proactive.clock() + timedelta(days=6):
                raise ValueError('Follow-up is outside the supported check window')
            actual = self._references(row, catalog)
            if any(ref['kind'] == 'tool_result' for ref in actual):
                if context.origin == 'user':
                    actual.append(dict(kind='dialogue_turn', id=context.task_id + ':user', revision=max(1, context.sequence)))
                else:
                    with self.app.store.read_connection() as db:
                        parent = db.execute('SELECT refs FROM attention WHERE task_id=?', (context.task_id,)).fetchone()
                    if parent:
                        actual.extend(json.loads(parent['refs']))
            actual = [ref for ref in actual if ref['kind'] in {'memory', 'dialogue_turn', 'reflection', 'plugin_experience'} and ref.get('available', True)]
            actual = list({(ref['kind'], ref['id'], ref['revision']): ref for ref in actual}.values())
            if not actual or not any(catalog[key]['origin'] != 'assistant_output' and catalog[key].get('available', True) for key in row['sources']):
                raise ValueError('Follow-up requires actual available evidence')
            followups.append(dict(goal=row['goal'], reason=row['reason'], due_at=row['due_at'], mode=row['mode'], refs=actual[:16]))
        for habit in result['habits']:
            buffer = items.get(habit['buffer_id'])
            if not habit['explicit'] and (buffer is None or buffer.draft.destination != 'habit'):
                raise ValueError('Inferred growth requires an existing buffer')
            if not habit['explicit'] and buffer is not None and not any(row['id'] == buffer.id and row['decision'] == 'adopt' for row in result['reviews']):
                raise ValueError('Inferred habit must review and consume its buffer')
            if habit['explicit'] and not any(catalog[key]['origin'] in ('user_message', 'user_confirmation')
                    and catalog[key].get('speaker_id', '') in ('', 'local:user')
                    and catalog[key].get('available', True)
                    and (not identity.startswith('turn:') or (catalog[key]['role'] == 'user'
                         and not catalog[key].get('previously_organized'))) for key in habit['sources']):
                raise ValueError('Explicit habit needs an actual user request')
            if not any(catalog[key]['origin'] != 'assistant_output' and catalog[key].get('available', True)
                       for key in habit['sources']):
                raise ValueError('Habit requires actual evidence')
            role_habits.append(habit)
        from .identity_learning import changes as identity_changes
        profile = identity_changes(result, payload, items)
        if profile:
            role_habits.append(profile)
        used: set[str] = set()
        with self.app._privacy.publication(context.privacy_epoch), self.repository.batch():
            guard()
            for row in result['memories']:
                if synthesis:
                    source, draft = self.experiences.draft(row, payload, context)
                else:
                    source, draft = self._draft(row, catalog, context, fresh=identity.startswith('turn:'))
                self._check_pending_deadline(draft, MemoryStatus.CANDIDATE)
                # 精确相同文本只作为确定性去重；语义合并由 reviews 决定。
                duplicate = next((item for item in items.values() if item.draft.content == draft.content
                    and item.draft.destination == draft.destination and item.draft.subject == draft.subject
                    and item.source.speaker_id == source.speaker_id), None)
                if duplicate:
                    self.store.link(duplicate.id, self._references(row, catalog))
                    self.store.record(identity, duplicate.id, 'duplicate_retained', draft.content, draft.reason, draft.uncertainty)
                    continue
                item = self.repository.ingest(source, draft, idempotency_key=identity + ':' + str(len(used)))
                used.add(item.id)
                self.store.link(item.id, self._references(row, catalog))
                self.store.record(identity, item.id, 'buffered', draft.content, draft.reason, draft.uncertainty)
            for row in result['reviews']:
                previous = items.get(row['id'])
                if previous is None or row['revision'] != previous.revision or row['id'] in used:
                    raise ValueError('Unknown or repeated review target')
                used.add(row['id'])
                decision = row['decision']
                if decision == 'forget':
                    # 删除最后执行，避免清理学习副本影响本事务的其他操作。
                    continue
                if decision in ('retain', 'archive') and previous.source.content == '[原消息已清除]':
                    source, draft = previous.source, replace(previous.draft, reason=row['reason'],
                        uncertainty=row['uncertainty'], review_after=moment(row['review_after']),
                        archive_after=moment(row['archive_after']))
                else:
                    source, draft = self._draft(row, catalog, context)
                    if not row['temporal'] and draft.valid_from is None:
                        draft = replace(draft, valid_from=previous.draft.valid_from or previous.source.created_at,
                                        valid_to=draft.valid_to or previous.draft.valid_to)
                status = (MemoryStatus.ARCHIVED if decision in ('archive', 'merge') else
                          MemoryStatus.ACCEPTED if decision == 'adopt' else previous.status)
                if previous.draft.predicate == 'experience_synthesis':
                    draft = replace(draft, predicate=previous.draft.predicate)
                    if decision == 'adopt':
                        support = self.experiences.supporting(self.store.refs(previous.id), self.app.proactive.clock())
                        if len([s for s in support if s.id not in forgotten]) < 2:
                            raise FeedbackValidationError('source_invalid', 'reviews')
                if status == MemoryStatus.DISPUTED:
                    status = MemoryStatus.CANDIDATE
                if draft.destination == 'habit' and status == MemoryStatus.ACCEPTED:
                    if not any(habit['buffer_id'] == previous.id for habit in role_habits):
                        raise ValueError('Habit adoption requires role delivery')
                    status = MemoryStatus.ARCHIVED
                self._check_pending_deadline(draft, status)
                if row['temporal']:
                    if previous.status != MemoryStatus.ACCEPTED or draft.destination == 'habit':
                        raise ValueError('Temporal change requires an existing fact')
                    item = self.repository.revise(previous.id, previous.revision, source,
                        replace(draft, valid_from=draft.valid_from or datetime.now(timezone.utc)), temporal=True)
                else:
                    item = self.repository.update_understanding(previous.id, previous.revision, source, draft, status)
                changed[previous.id] = (item.id, item.revision)
                new_refs = [ref for ref in self._references(row, catalog) if not (ref['kind'] == 'memory' and ref['id'] == item.id)]
                self.store.link(item.id, self.store.refs(previous.id) + new_refs)
                if decision == 'merge':
                    target = items.get(row['target'])
                    if target is None or target.id == previous.id or target.id in used or target.status not in (MemoryStatus.ACCEPTED, MemoryStatus.CANDIDATE):
                        raise ValueError('Invalid merge target')
                    used.add(target.id)
                    self._check_pending_deadline(draft, target.status)
                    merged = self.repository.update_understanding(target.id, target.revision, source, draft, target.status)
                    changed[target.id] = (merged.id, merged.revision)
                    self.store.link(target.id, self.store.refs(previous.id) + new_refs)
                self.store.record(identity, item.id, decision, draft.content, draft.reason, draft.uncertainty)
                items[item.id] = item
            for habit in role_habits:
                self.store.record(identity, habit['buffer_id'], 'self_model' if habit is profile else 'habit',
                                  habit['content'], habit['reason'], habit['uncertainty'])
            emotion = result['emotion']
            if emotion is not None:
                if not any(catalog[key]['origin'] != 'assistant_output' and catalog[key].get('available', True)
                           for key in emotion['sources']):
                    raise ValueError('Emotion requires an actual exchange or event')
                expiry = moment(emotion['expires_at'])
                emotion = {**emotion, 'expires_at': expiry.timestamp() if expiry else None}
                self.store.record(identity, None, 'emotion', emotion['description_intensity'], emotion['reason_sources'], emotion['uncertainty'])
            # 输入候选不等于学习依据。只保存实际选用的来源，避免无关资料被遗忘时连带删习惯。
            selected_refs: list[dict[str, Any]] = []
            for row in [*result['memories'], *[row for row in result['reviews'] if row['decision'] != 'forget'], *role_habits]:
                selected_refs.extend(self._references(row, catalog))
            if emotion is not None:
                selected_refs.extend(self._references(emotion, catalog))
            for followup in followups:
                selected_refs.extend(followup['refs'])
            for change in result.get('attention_changes', []):
                selected_refs.extend(self._references(change, catalog))
            def committed(values: list[dict[str, Any]]) -> list[dict[str, Any]]:
                return [dict(ref, id=changed[ref['id']][0], revision=changed[ref['id']][1])
                    if ref['kind'] == 'memory' and ref['id'] in changed else ref for ref in values]
            committed_refs = [ref for ref in committed(selected_refs) if not (ref['kind'] == 'memory' and ref['id'] in forgotten)]
            self.repository._db.execute('UPDATE learning_job SET refs=? WHERE id=?', (json.dumps(committed_refs), identity))
            for memory_id in forgotten:
                receipt = self.repository.forget(memory_id, items[memory_id].revision)
                changed[memory_id] = (memory_id, receipt.revision)
                self.store.record(identity, memory_id, 'forget', '', '', '')
            for report in reports:
                request = payload['memory_requests'][report['request']]
                value = dict(report, action=request['action'], targets=request['targets'])
                if request['action'] == 'forget' and report['status'] == 'applied':
                    value['reason'] = '已遗忘指定提炼记忆，聊天原文保留。'
                self.store.record(identity, None, 'management', json.dumps(value, ensure_ascii=False), '', '')
            if role_habits or emotion is not None or followups or attention_changes or changed:
                for habit in role_habits:
                    habit['host_refs'] = committed(self._references(habit, catalog))
                if profile:
                    profile['host_refs'].extend(dict(kind='memory', id=item.id, revision=item.revision)
                        for item in self.experiences.supporting(self.store.refs(profile['buffer_id']),
                            self.app.proactive.clock())[:6])
                if emotion is not None:
                    emotion['host_refs'] = committed(self._references(emotion, catalog))
                role_sources = [key for habit in role_habits for key in habit['sources']]
                if emotion is not None:
                    role_sources.extend(emotion['sources'])
                role_policy = ('local_only' if context.use_policy == 'local_only' or
                    any(catalog[key].get('use_policy') == 'local_only' for key in role_sources) else 'cloud_allowed')
                self.store.role_effect(identity, dict(expected_revision=context.role_revision,
                    source=dict(task_id=context.task_id, conversation_id=context.conversation_id, revision=max(1, context.sequence),
                        conversation_epoch=context.conversation_epoch, refs=committed_refs, memory_epoch=self.memory.epoch,
                        learning_at=self.app.proactive.clock().timestamp()),
                    habits=role_habits, emotion=emotion, use_policy=role_policy,
                    followups=[dict(row, refs=committed(row['refs'])) for row in followups],
                    attention_changes=attention_changes,
                    attention_sources=[committed(self._references(edit, catalog)) for edit in result.get('attention_changes', [])],
                    memory_changes=changed, forgotten=forgotten))
            summary = result['summary']
            if summary is not None and not changed and not context.conversation_id.startswith('single:'):
                sources = [ref for key, entry in catalog.items() if key == 'user' or key.startswith('history')
                           for ref in entry['refs'] if ref['kind'] == 'dialogue_turn']
                sources = list({(ref['kind'], ref['id']): ConversationRef(ref['kind'], ref['id'], ref['revision'],
                    ref.get('use_policy', context.use_policy)).to_dict() for ref in sources}.values())
                if sources:
                    self.store.summary_effect(identity, dict(content=summary, refs=sources,
                        expected_revision=(payload['previous_summary'] or {}).get('revision', 0),
                        reset_sources=not payload['previous_summary'] or bool(payload['previous_summary'].get('unavailable'))))
            self.store.finish(identity, 'completed')
            messages = {ref['id']: entry['content'] for key, entry in catalog.items()
                if key == 'user' or entry.get('published')
                for ref in entry.get('refs', []) if ref['kind'] == 'dialogue_turn'}
            # 草稿无真实消息引用，不会获得最终正文覆盖回执；后台也只标实际读过的正文。
            if synthesis:
                self.store.mark_messages(payload['_coverage'])
            self.store.mark_messages(messages)
            self.store.mark_messages({self.materials.key(ref): entry['content'] for entry in catalog.values()
                for ref in entry.get('refs', []) if ref['kind'] in {'reflection', 'plugin_experience', 'work_event'}})
        # SQLite 事务已提交；跨库靠幂等回执恢复，不把网络或另一个库放进本库事务。
        if changed and self.app._interaction.has_turn(context.task_id):
            self._release_turn_sources(context.task_id, changed, forgotten)
        delivery_failed = False
        try:
            self.recover()
        except Exception:
            delivery_failed = True  # 本库已经提交，不能退回未完成后重复保存。
        if (role_habits or emotion is not None) and self.app._interaction.has_turn(context.task_id):
            role = getattr(self.app.core.companion_runtime, 'context')(context.conversation_id, context.conversation_epoch,
                context.task_id, allow_restricted=self.app._interaction.allow_restricted)
            self.app._interaction.refresh_role(context.task_id, role['revision'])
        if delivery_failed:
            raise OSError('Committed learning delivery awaits recovery')
