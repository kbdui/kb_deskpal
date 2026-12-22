"""P5 主动协调器：只安排机会；思考、工具和学习仍由唯一 worker 执行。"""
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import sqlite3
from typing import Any
from uuid import uuid4

from .scheduler import settle_runs
from . import pursuits
from deskpal.tasks.models import TaskStatus
from deskpal.workflow.models import WorkflowBlocked
from deskpal.workflow.store import canonical
from .policy import NotificationPolicy
from deskpal.work import resources
from deskpal.agent.capabilities import WORKSPACE_EDITS


_FOLLOWUP_ARTIFACT_TOOLS = (*sorted(WORKSPACE_EDITS), 'screenshot_capture')
_HAS_FOLLOWUP_RESULT = f"""EXISTS(
    SELECT 1 FROM attempt a WHERE a.task_id=t.id
    AND json_extract(a.result,'$.tool_name') IN ({','.join('?' for _ in _FOLLOWUP_ARTIFACT_TOOLS)})
    AND json_extract(a.result,'$.outcome')='known'
    AND (
        (a.status='Succeeded' AND json_extract(a.result,'$.success')=1
         AND json_type(a.result,'$.output')='object'
         AND COALESCE(json_extract(a.result,'$.output.changed'),1)!=0
         AND COALESCE(json_extract(a.result,'$.output.status'),'') NOT IN ('unchanged','previously_applied'))
        OR (a.status='Failed' AND json_extract(a.result,'$.tool_name')='document_move'
            AND json_extract(a.result,'$.output.destination_created')=1
            AND json_extract(a.result,'$.output.source_removed')=0)
    )
)"""


class AttentionCapacityReached(WorkflowBlocked):
    """Reject a new opportunity while letting already scheduled work run."""


class ProactiveCoordinator:
    MIN_INTERVAL = 900
    FREE_RETRY_SECONDS = (60, 180)
    MAX_ATTENTIONS = 1000

    def __init__(self, app: Any, policy: NotificationPolicy, *, clock: Callable[[], datetime] | None = None) -> None:
        self.app, self.store, self.policy = app, app.store, policy
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        # 可信内置方法注册表；扩展方法只报告机会，不是插件执行框架。
        self.trigger_errors: dict[str, str] = {}
        self.triggers: dict[str, Callable[[], None]] = {
            'event': self.collect, 'review': lambda: None,
            'opportunity': self.opportunity, 'fallback': self._review, 'maintenance': lambda: None,
            'reflection': lambda: None}
        with self.store.transaction() as db:
            db.execute("INSERT OR IGNORE INTO proactive_method VALUES('maintenance',1)")
            db.execute("INSERT OR IGNORE INTO proactive_method VALUES('reflection',1)")
            db.execute("INSERT OR IGNORE INTO proactive_method VALUES('work',1)")

    def register_trigger(self, name: str, trigger: Callable[[], None]) -> None:
        if not isinstance(name, str) or name == 'work' or not 1 <= len(name) <= 32 or not name.replace('_', '').isalnum() or not callable(trigger):
            raise ValueError('Invalid internal trigger')
        with self.store.transaction() as db:
            db.execute('INSERT OR IGNORE INTO proactive_method VALUES(?,1)', (name,))
        self.triggers[name] = trigger

    def unregister_trigger(self, name: str) -> None:
        self.method(name, False)
        self.triggers.pop(name, None)
        self.trigger_errors.pop(name, None)

    def page(self, offset: int = 0, limit: int = 50) -> dict[str, Any]:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('Invalid attention page')
        with self.store.read_connection() as db:
            self.store.check_privacy(db)
            rows = db.execute('SELECT id,goal AS title,basis AS description,method,due_at,expires_at,status,attempts,task_id,created_at,repeat_hours FROM attention ORDER BY created_at DESC,id LIMIT ? OFFSET ?', (limit+1, offset)).fetchall()
            return dict(items=[dict(row) for row in rows[:limit]], offset=offset, has_more=len(rows)>limit)

    def method(self, name: str, enabled: bool) -> None:
        if name not in self.triggers or type(enabled) is not bool:
            raise ValueError('Invalid proactive trigger')
        with self.store.transaction() as db:
            db.execute('UPDATE proactive_method SET enabled=? WHERE name=?', (int(enabled), name))
            if not enabled:
                if name == 'fallback':
                    self._meta('pending_review', '')
                if name == 'reflection':
                    self._meta('free_reflection_run', '')
                db.execute("UPDATE attention SET status='cancelled' WHERE method=? AND status IN ('pending','running','blocked')", (name,))

    def end_attention(self, id: str, expected_status: str, command_id: str) -> dict[str, Any]:
        """用户结束尚未开始的关注；状态核对与幂等回执同一事务提交。

        已在执行的事项通过任务控制取消，不能把“结束关注”假报为撤回操作。
        """
        if not isinstance(id, str) or not 1 <= len(id) <= 200 or expected_status not in {'pending', 'running', 'blocked'}:
            raise ValueError('Invalid attention selection')
        if not isinstance(command_id, str) or not command_id.strip() or len(command_id) > 200:
            raise ValueError('A stable command identity is required')
        key = 'attention_end:' + command_id
        result = dict(id=id, status='ended')
        with self.store.transaction() as db:
            self.store.check_privacy(db)
            old = db.execute('SELECT value FROM proactive_meta WHERE key=?', (key,)).fetchone()
            if old:
                if json.loads(old[0]) != result: raise WorkflowBlocked('Command identity already used')
                return result
            row = db.execute('SELECT status,repeat_hours FROM attention WHERE id=?', (id,)).fetchone()
            if db.execute("SELECT 1 FROM character_goal_step WHERE attention_id=?", (id,)).fetchone():
                raise WorkflowBlocked('请在自主目标中暂停或结束。')
            if row is None or row['status'] != expected_status or (expected_status == 'running' and row['repeat_hours'] is None):
                raise WorkflowBlocked('关注状态已变化，请重新读取；正在执行的任务请使用任务控制。')
            db.execute("UPDATE attention SET status='ended' WHERE id=?", (id,))
            db.execute('INSERT INTO proactive_meta(key,value) VALUES(?,?)', (key, canonical(result)))
        return result

    def offer(self, *, key: str, method: str, goal: str, basis: str, refs: list[dict[str, Any]],
              due_at: str | None = None, expires_at: str | None = None, repeat_hours: int | None = None) -> str:
        now = self.clock()
        if (method != 'work' and method not in self.triggers) or not goal.strip() or len(goal.encode()) > 4096 or not basis.strip() or len(basis.encode()) > 4096:
            raise ValueError('Invalid attention')
        due = now if due_at is None else datetime.fromisoformat(due_at)
        end = now + timedelta(days=2) if expires_at is None else datetime.fromisoformat(expires_at)
        pursuit = method=='reflection' and isinstance(key,str) and key.startswith('pursuit:')
        window = timedelta(days=37 if pursuit else 7)
        if repeat_hours is not None:
            if method != 'review' or type(repeat_hours) is not int or not 1 <= repeat_hours <= 720:
                raise ValueError('Recurring follow-ups require chat mode and an interval of 1–720 hours')
            window = timedelta(days=31)
        if due.tzinfo is None or end.tzinfo is None or not now <= due < end <= now + window:
            raise ValueError('Attention requires a bounded aware time window')
        if not isinstance(key, str) or not 1 <= len(key) <= 200:
            raise ValueError('Invalid attention source key')
        for ref in refs:
            if (set(ref) != {'kind', 'id', 'revision'} or ref['kind'] not in {'proposal', 'memory', 'dialogue_turn', 'reflection', 'plugin_experience'}
                    or not isinstance(ref['id'], str) or not 1 <= len(ref['id']) <= 200
                    or type(ref['revision']) is not int or ref['revision'] < 1):
                raise ValueError('Invalid attention reference')
        if (not refs and not pursuit) or len(refs) > 16 or len(canonical(refs).encode()) > 8192:
            raise ValueError('Attention requires bounded real sources')
        identity = uuid4().hex
        with self.store.transaction() as db:
            self.store.check_privacy(db)
            enabled = db.execute('SELECT enabled FROM proactive_method WHERE name=?', (method,)).fetchone()[0]
            if not enabled:
                raise WorkflowBlocked('Trigger disabled')
            old = db.execute('SELECT id,refs,status,basis FROM attention WHERE source_key=?', (key,)).fetchone()
            if old:
                if method == 'event' and old['status'] == 'pending':
                    merged = {canonical(ref): ref for ref in (*json.loads(old['refs']), *refs)}
                    selected = list(merged.values())[:16]
                    reason = old['basis'] if basis in old['basis'] else old['basis'] + '\n' + basis
                    if len(reason.encode()) > 4096:
                        reason = old['basis']
                    db.execute('UPDATE attention SET refs=?,basis=? WHERE id=?', (canonical(selected), reason, old['id']))
                return str(old[0])
            if db.execute("SELECT COUNT(*) FROM attention WHERE status IN ('pending','running','blocked')").fetchone()[0] >= self.MAX_ATTENTIONS:
                raise AttentionCapacityReached('Attention capacity reached')
            db.execute('INSERT INTO attention(id,source_key,method,goal,basis,refs,due_at,expires_at,created_at,repeat_hours) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (identity, key, method, goal, basis, canonical(refs), due.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat(), now.isoformat(), repeat_hours))
        return identity

    def schedule(self, task_id: str, goal: str, reason: str, due_at: str, mode: str = 'chat', *,
                 repeat_hours: int | None = None) -> str:
        due = datetime.fromisoformat(due_at)
        now = self.clock()
        due = max(due, now + timedelta(seconds=self.MIN_INTERVAL))
        origin = self.app.journal.origin(task_id)
        if repeat_hours is not None and origin['kind'] != 'user':
            raise WorkflowBlocked('周期跟进须由用户明确委托后登记，已登记的周期会自动续跑。')
        with self.store.read_connection() as db:
            own = db.execute('SELECT refs FROM attention WHERE task_id=?', (task_id,)).fetchone()
            turn = self.app._humanization.turn(task_id)
            if own:
                refs = json.loads(own[0])
            elif turn and origin['kind'] == 'user':
                refs = [dict(kind='dialogue_turn', id=task_id + ':user', revision=turn['sequence'])]
            else:
                from .reflection import read
                if read(self.app, task_id) is None:
                    raise WorkflowBlocked('No real attention source')
                refs = [dict(kind='reflection', id=task_id, revision=1)]
            if mode == 'reflection':
                from .reflection import read
                own = dict(kind='reflection', id=task_id, revision=1)
                if read(self.app, task_id) is not None:
                    refs = [own, *(ref for ref in refs if ref != own)][:16]
        identity: list[str | int] = [task_id, goal, reason, due_at, mode]
        if repeat_hours is not None:
            identity.append(repeat_hours)
        return self.schedule_followup('task:' + sha256(canonical(identity).encode()).hexdigest(),
            goal=goal, reason=reason, due_at=due.isoformat(), mode=mode, refs=refs, repeat_hours=repeat_hours)

    def schedule_followup(self, command: str, *, goal: str, reason: str, due_at: str,
                          mode: str, refs: list[dict[str, Any]], repeat_hours: int | None = None) -> str:
        """聊天工具和反馈学习共用关注记录；内部维护不产生另一套情绪定时器。"""
        if mode not in {'internal', 'chat', 'reflection'}:
            raise ValueError('Invalid follow-up mode')
        now = self.clock()
        due = max(datetime.fromisoformat(due_at), now + timedelta(seconds=self.MIN_INTERVAL))
        clean = [dict(kind=ref['kind'], id=ref['id'], revision=ref['revision']) for ref in refs]
        key = 'followup:' + sha256(command.encode()).hexdigest()
        with self.store.read_connection() as db:
            old = db.execute('SELECT id FROM attention WHERE source_key=?', (key,)).fetchone()
            if old:
                return str(old[0])
            count = db.execute('SELECT COUNT(*) FROM attention WHERE refs=? AND created_at>=?',
                (canonical(clean), (now - timedelta(days=1)).isoformat())).fetchone()[0]
        if count >= 4:
            raise WorkflowBlocked('This source has reached the daily recheck budget')
        horizon = timedelta(days=31 if repeat_hours is not None else 7)
        return self.offer(key=key, method={'internal': 'maintenance', 'chat': 'review', 'reflection': 'reflection'}[mode],
            goal=goal, basis=reason, refs=clean, due_at=due.isoformat(),
            expires_at=min(due + timedelta(days=1), now + horizon).isoformat(), repeat_hours=repeat_hours)

    def _refresh_due_sources(self, row: dict[str, Any]) -> dict[str, Any]:
        """到期时换用最新依据；执行中仍严格校验冻结版本，避免旧结论提交。"""
        original = json.loads(row['refs'])
        refs = []
        for ref in original:
            if ref['kind'] == 'memory':
                item = self.app.learning.repository.follow_replacement(ref['id'])
                if item is not None and self.app._memory_runtime.valid(((item.id, item.revision),)):
                    refs.append({**ref, 'id': item.id, 'revision': item.revision})
            elif ref['kind'] == 'dialogue_turn':
                # 有回复出口的跟进要保留原会话依据，失效时结束，避免换到日常聊天。
                if (row['method'] != 'maintenance' or
                        self.app._humanization.reference_policy(ref['kind'], ref['id'], ref['revision']) is not None):
                    refs.append(ref)
            else:
                refs.append(ref)
        if refs != original:
            value = canonical(refs)
            basis = '原依据已有变更。请只根据当前可用来源重新判断是否继续、调整或结束此项跟进，不沿用旧结论。'
            with self.store.transaction() as db:
                updated = db.execute("UPDATE attention SET refs=?,basis=?,status=CASE WHEN ? THEN status ELSE 'invalidated' END WHERE id=? AND status='pending' AND refs=?",
                    (value, basis, int(bool(refs)), row['id'], row['refs']))
            if updated.rowcount:
                row = {**row, 'refs': value, 'basis': basis, 'status': row['status'] if refs else 'invalidated'}
        return row

    def valid(self, row: dict[str, Any]) -> bool:
        if row['status'] in {'invalidated', 'cancelled', 'expired'}:
            return False
        if (row['method'] != 'work' and row['method'] not in self.triggers) or (row['repeat_hours'] is None and self.clock() >= datetime.fromisoformat(row['expires_at'])):
            return False
        with self.store.read_connection() as db:
            if row['source_key'].startswith('pursuit:') and not pursuits.valid(self.app, db, row):
                return False
            if self.app.config.llm.is_cloud and db.execute(
                    "SELECT 1 FROM interest_topic WHERE attention_id=? AND use_policy='local_only'", (row['id'],)).fetchone():
                return False
            if not db.execute('SELECT enabled FROM proactive_method WHERE name=?', (row['method'],)).fetchone()[0]:
                return False
            if row['method'] == 'opportunity':
                key = row['source_key']
                if not key.startswith('opportunity:') or not db.execute(
                    f"SELECT 1 FROM task t WHERE t.id=? AND t.status='Completed' AND t.scrubbed=0 AND {_HAS_FOLLOWUP_RESULT}",
                    (key.removeprefix('opportunity:'), *_FOLLOWUP_ARTIFACT_TOOLS)).fetchone():
                    return False
        for ref in json.loads(row['refs']):
            if ref['kind'] == 'proposal':
                try:
                    proposal = self.app.proposals.preflight(ref['id'])
                    if proposal.use_policy == 'local_only' and self.app.config.llm.is_cloud:
                        return False
                except (ValueError, WorkflowBlocked):
                    return False
            elif ref['kind'] == 'memory':
                if not self.app._memory_runtime.valid(((ref['id'], ref['revision']),)):
                    return False
            else:
                policy = self.app._humanization.reference_policy(ref['kind'], ref['id'], ref['revision'])
                if ref['kind'] == 'reflection':
                    from .reflection import read
                    if read(self.app, ref['id']) is None:
                        return False
                if ref['kind'] == 'plugin_experience':
                    from deskpal.plugins.experiences import read as read_experience
                    if read_experience(self.app, ref['id']) is None:
                        return False
                if policy is None or (policy == 'local_only' and self.app.config.llm.is_cloud):
                    return False
        return True

    def _meta(self, key: str, value: str | None = None) -> str:
        with self.store.transaction() as db:
            if value is not None:
                db.execute('INSERT INTO proactive_meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))
            row = db.execute('SELECT value FROM proactive_meta WHERE key=?', (key,)).fetchone()
            return str(row[0]) if row else ''

    def reflection_settings(self) -> dict[str, Any]:
        return json.loads(self._meta('reflection_settings') or
                          '{"free_enabled":true,"interval_hours":4,"daily_limit":3}')

    def set_reflection_settings(self, free_enabled: bool, interval_hours: int, daily_limit: int) -> dict[str, Any]:
        if (type(free_enabled) is not bool or type(interval_hours) is not int or not 1 <= interval_hours <= 168
                or type(daily_limit) is not int or not 1 <= daily_limit <= 24):
            raise ValueError('Invalid reflection frequency settings')
        settings = dict(free_enabled=free_enabled, interval_hours=interval_hours, daily_limit=daily_limit)
        with self.store.transaction() as db:
            self.store.check_privacy(db)
            prior = self.reflection_settings()
            if prior['free_enabled'] != free_enabled or prior['interval_hours'] != interval_hours:
                next_opportunity = (self.clock() + timedelta(hours=interval_hours)).isoformat() if free_enabled else ''
                self._meta('reflection_next', next_opportunity)
                self._meta('free_reflection_run', '')
            self._meta('reflection_settings', canonical(settings))
        return settings

    def collect(self) -> None:
        # 复用既有可靠事件/截止时间接收，不把规则提议当成用户授权。
        self.app.rules.poll()
        for item in self.app.proposals.list(limit=10):
            if self.clock() >= datetime.fromisoformat(item.expires_at):
                continue
            key = 'event:' + sha256(canonical([item.goal_id, item.goal_execution_version, item.milestone_id,
                int(datetime.fromisoformat(item.due_at).timestamp()) // self.MIN_INTERVAL]).encode()).hexdigest()
            self.offer(key=key, method='event', goal=item.request, basis=item.reason,
                refs=[dict(kind='proposal', id=item.id, revision=item.revision)], expires_at=item.expires_at)

    def opportunity(self) -> None:
        earliest = (self.clock() - timedelta(minutes=10)).isoformat()
        with self.store.read_connection() as db:
            rows = db.execute(
                f"""SELECT t.id,r.sequence FROM task t JOIN turn_ref r ON r.task_id=t.id
                    LEFT JOIN task_origin o ON o.task_id=t.id
                    WHERE t.status='Completed' AND t.scrubbed=0 AND t.created_at>=?
                    AND (o.kind IS NULL OR o.kind='user')
                    AND NOT EXISTS(SELECT 1 FROM work_checkpoint w WHERE w.source_task=t.id)
                    AND NOT EXISTS(SELECT 1 FROM context_snapshot s WHERE s.task_id=t.id AND s.purpose='plugin_execution')
                    AND NOT EXISTS(SELECT 1 FROM attention f WHERE f.source_key='opportunity:' || t.id)
                    AND {_HAS_FOLLOWUP_RESULT} ORDER BY t.updated_at DESC LIMIT 8""",
                (earliest, *_FOLLOWUP_ARTIFACT_TOOLS)).fetchall()
        for row in rows:
            self.offer(key='opportunity:' + row['id'], method='opportunity',
                goal='核对本次实际结果和已发给用户的答复。只有尚未告诉用户的新结果、具体变化或确实需要跟进的未了事项才值得开口；没有则安静结束。',
                basis='用户发起的文件或截图操作有可核实的效果；这只是回访机会，不是重做原任务的要求。',
                refs=[dict(kind='dialogue_turn', id=row['id'] + ':user', revision=row['sequence'])])

    def _enqueue_review(self, identity: str) -> None:
        def run() -> None:
            # 入队之后可能开始遗忘；此时保留批次，恢复后重新核对，不能假记复查完成。
            if (self.app._closing or self.app._cleanup_pending
                    or self.app._humanization.privacy()['blocked']):
                return
            with self.store.read_connection() as db:
                enabled = db.execute("SELECT enabled FROM proactive_method WHERE name='fallback'").fetchone()[0]
            batch = self._meta('review_batch:' + identity)
            attention = json.loads(batch).get('attention_id') if batch else None
            if identity.startswith('proactive-review:') and batch and not json.loads(batch).get('refs'):
                return  # 旧“满八份”批次已撤销，不能在队列恢复时偷偷执行。
            if attention:
                with self.store.read_connection() as db:
                    row = db.execute('SELECT * FROM attention WHERE id=?', (attention,)).fetchone()
                enabled = bool(row and row['status'] == 'running' and self.valid(dict(row)))
            if enabled and not self.app._closing:
                self.app.learning.run_review(identity)
        self.app._dispatcher.enqueue_internal('learning:' + identity, run)

    def _review(self) -> None:
        now = self.clock()
        previous = self._meta('last_review')
        if not self._meta('pending_review') and previous and (now - datetime.fromisoformat(previous)).total_seconds() < self.MIN_INTERVAL:
            return
        pending = self._meta('pending_review')
        if pending:
            job = self.app.learning.store.job('review:' + pending)
            frozen = self._meta('review_batch:' + pending)
            if (frozen and not json.loads(frozen).get('refs')
                    and (not job or job['status'] not in {'completed', 'failed', 'cancelled'})):
                if job:
                    self.app.learning.store.finish(job['id'], 'cancelled', 'obsolete_material_threshold')
                with self.store.transaction() as db:
                    db.execute('DELETE FROM proactive_meta WHERE key=?', ('review_batch:' + pending,))
                    self._meta('pending_review', '')
                    self._meta('last_review', now.isoformat())
                return
            if job and job['status'] in {'completed', 'failed', 'cancelled'}:
                self._meta('pending_review', '')
                self._meta('last_review', now.isoformat())
                return
            else:
                self._enqueue_review(pending)
                return
        refs = self.app.learning.review_candidates(now)
        synthesis = False
        if self.app.learning.memory.mode == 'automatic':
            last = self._meta('last_experience_review')
            # 首次到期的复查优先。同一修订反复到期且没有变化时仍给经历回顾机会。
            if not last or now - datetime.fromisoformat(last) >= timedelta(days=1):
                attempts = json.loads(self._meta('review_attempts') or '{}')
                if all(attempts.get(r['id'], {}).get('revision') == r['revision'] for r in refs):
                    episodes = self.app.learning.experiences.select(now)
                    if episodes:
                        refs, synthesis = episodes, True
        if refs:
            materials = [] if synthesis else self.app.learning.materials.select()
            identity = 'proactive-review:' + uuid4().hex
            with self.store.transaction():
                self.freeze_review(identity, refs, materials=materials, synthesis=synthesis)
                if synthesis:
                    self._meta('last_experience_review', now.isoformat())
                self._meta('pending_review', identity)
            self._enqueue_review(identity)
        self._meta('last_review', now.isoformat())

    def freeze_review(self, identity: str, refs: list[dict[str, Any]], *, attention: dict[str, Any] | None = None,
                      materials: list[dict[str, Any]] | None = None, synthesis: bool = False) -> None:
        """触发和执行读取同一份有界标识、修订及目标，不在执行时重新选批。"""
        value = dict(refs=refs, synthesis=synthesis,
            attention_id=attention['id'] if attention else None,
            sources=json.loads(attention['refs']) if attention else [], materials=materials or [])
        with self.store.transaction() as db:
            db.execute('INSERT OR IGNORE INTO proactive_meta VALUES(?,?)', ('review_batch:' + identity, canonical(value)))

    def _maintenance(self) -> bool:
        """模型安排的内部维护也走原关注队列和唯一 Dispatcher，不受聊天免打扰影响。"""
        with self.store.read_connection() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM attention WHERE method='maintenance' AND status IN ('pending','running') AND due_at<=? ORDER BY due_at,id LIMIT 1", (self.clock().isoformat(),))]
        if not rows:
            return False
        item = self._refresh_due_sources(rows[0])
        identity = 'attention-review:' + item['id']
        job = self.app.learning.store.job('review:' + identity)
        if job and job['status'] in {'completed', 'failed', 'cancelled'}:
            with self.store.transaction() as db:
                db.execute('UPDATE attention SET status=? WHERE id=?', ('done' if job['status'] == 'completed' else 'failed', item['id']))
            return True
        if not self.valid(item):
            with self.store.transaction() as db:
                db.execute("UPDATE attention SET status='invalidated' WHERE id=? AND status IN ('pending','running') AND refs=?",
                    (item['id'], item['refs']))
            return True
        selected = [ref for ref in json.loads(item['refs']) if ref['kind'] == 'memory']
        known = {row['id'] for row in selected}
        relevant = self.app._interaction.retrieve(item['goal'])
        selected.extend(dict(kind='memory', id=identity, revision=revision)
            for identity, revision in relevant.revisions if identity not in known)
        known = {row['id'] for row in selected}
        selected.extend(ref for ref in self.app.learning.review_candidates(self.clock()) if ref['id'] not in known)
        with self.store.transaction() as db:
            # 检索期间可能已改期、改题或结束，旧内容不能抢先冻结。
            current = db.execute('SELECT * FROM attention WHERE id=?', (item['id'],)).fetchone()
            if current is None or dict(current) != item or current['status'] not in ('pending', 'running'):
                return True
            self.freeze_review(identity, selected[:16], attention=item)
            db.execute("UPDATE attention SET status='running' WHERE id=?", (item['id'],))
        self._enqueue_review(identity)
        return True

    def poll(self) -> None:
        app, now = self.app, self.clock()
        if app._closing or app._cleanup_pending:
            return
        # 显式委托不消耗主动联系名额。关闭主动行为时只处理已有的桌面委托。
        from deskpal.work.scheduler import dispatch
        with self.store.read_connection() as db:
            has_work = db.execute("""SELECT 1 FROM attention WHERE method='work'
                AND status IN ('pending','running') LIMIT 1""").fetchone()
        if not has_work and not app.config.proactive.enabled:
            return
        with self.store.transaction() as db:
            settle_runs(self, db, now, work_only=not app.config.proactive.enabled)
            db.execute("UPDATE attention SET status='expired' WHERE status='pending' AND repeat_hours IS NULL AND expires_at<=?", (now.isoformat(),))
        if (has_work and dispatch(self, now)) or not app.config.proactive.enabled:
            return
        self.policy.snapshot()
        with self.store.read_connection() as db:
            available = {row['name']: bool(row['enabled']) for row in db.execute('SELECT * FROM proactive_method')}
        for name, trigger in tuple(self.triggers.items()):
            if name != 'fallback' and available.get(name, False):
                try:
                    trigger()
                    self.trigger_errors.pop(name, None)
                except AttentionCapacityReached:
                    continue  # 新机会的容量限制不能挤掉待执行的工作。
                except Exception as error:
                    self.trigger_errors[name] = type(error).__name__
                    continue
        with self.store.transaction() as db:
            methods = {row['name']: bool(row['enabled']) for row in db.execute('SELECT * FROM proactive_method')}
        dispatcher = app._dispatcher.diagnostics()
        if dispatcher['active_task_id'] or dispatcher['pending_operations'] or dispatcher['internal_active']:
            return
        if not app.config.llm.ready:
            return
        # 轮转优先权。某类积压不能长期阻塞其它类，空队列不占轮次。
        automatic = app.config.memory.mode == 'automatic'
        order = ('maintenance', 'reflection', 'fallback', 'chat')
        cursor = int(self._meta('poll_cursor') or 0)
        for index in range(len(order)):
            position = (cursor + index) % len(order)
            name = order[position]
            if name == 'chat':
                used = self._chat(now)
            elif not methods.get(name, False):
                continue
            elif name == 'reflection':
                used = self._think()
            elif name == 'maintenance':
                used = automatic and self._maintenance()
            elif automatic and 'fallback' in self.triggers:
                self.triggers['fallback']()
                used = bool(self._meta('pending_review'))
            else:
                continue
            if used:
                self._meta('poll_cursor', str((position + 1) % len(order)))
                return

    def _chat(self, now: datetime) -> bool:
        app = self.app
        if not self.policy.allowed('chat') or not app.config.llm.ready or self.policy.is_quiet(now):
            return False
        last = self._meta('last_chat')
        if last and (now - datetime.fromisoformat(last)).total_seconds() < self.MIN_INTERVAL:
            return False
        with self.store.read_connection() as db:
            row = db.execute("""SELECT * FROM attention WHERE status='pending'
                AND method NOT IN ('maintenance','reflection','work') AND due_at<=?
                AND NOT EXISTS (SELECT 1 FROM work_checkpoint w JOIN task t ON t.id=w.source_task
                    WHERE w.attention_id=attention.id AND t.status NOT IN
                    ('Completed','Failed','Cancelled','Uncertain','NeedsReview'))
                ORDER BY due_at,id LIMIT 1""", (now.isoformat(),)).fetchone()
        if row is None:
            return False
        item = self._refresh_due_sources(dict(row))
        with self.store.read_connection() as db:
            daily = db.execute("""SELECT COUNT(*) FROM task_origin o JOIN task t ON t.id=o.task_id
                WHERE o.kind='proactive' AND t.created_at>=? AND NOT EXISTS(SELECT 1 FROM attention_run r
                JOIN attention a ON a.id=r.attention_id WHERE r.task_id=t.id AND a.method='work')""",
                ((now-timedelta(days=1)).isoformat(),)).fetchone()[0]
        if daily >= 16:
            return False
        if not self.valid(item):
            with self.store.transaction() as db:
                db.execute("UPDATE attention SET status='invalidated' WHERE id=? AND status='pending' AND refs=?",
                    (item['id'], item['refs']))
            return False
        basis, source_policy = self._source_context(item)
        # 提交、任务来源、关注关联同一事务，唯一 worker 再执行。
        with app._dispatcher.control(), self.store.transaction() as db:
            current = db.execute('SELECT * FROM attention WHERE id=?', (item['id'],)).fetchone()
            if current is None or current['status'] != 'pending' or dict(current) != item:
                return False
            if self._submit_followup(db, item, basis, source_policy, 'attention') is not None:
                self._meta('last_chat', now.isoformat())
                return True
        return False

    def _submit_followup(self, db: sqlite3.Connection, item: dict[str, Any], basis: str,
                         use_policy: str, key_prefix: str) -> str | None:
        from .continuation import ready
        if not ready(db, item['id']):
            return None
        refs = json.loads(item['refs'])
        # 优先使用直接聊天依据；仅有思考记录时，沿用该次思考关联的会话。
        task_ids = {ref['id'].rsplit(':', 1)[0] for ref in refs if ref['kind'] == 'dialogue_turn'}
        task_ids = task_ids or {ref['id'] for ref in refs if ref['kind'] == 'reflection'}
        destinations = set()
        for task_id in task_ids:
            row = db.execute("""SELECT c.id,c.context_epoch,c.archived_at,c.deleted_at,r.epoch
                FROM turn_ref r JOIN conversation c ON c.id=r.conversation_id WHERE r.task_id=?""", (task_id,)).fetchone()
            if row is None:  # 命令行的一次性任务等没有持久聊天入口。
                continue
            if row['archived_at'] or row['deleted_at'] or row['context_epoch'] != row['epoch']:
                db.execute("UPDATE attention SET status='invalidated' WHERE id=?", (item['id'],))
                return None
            destinations.add((row['id'], row['epoch']))
        conversation = next(iter(destinations)) if len(destinations) == 1 else None
        work = resources.work_for(db, item['id'])
        if work:
            root = db.execute("SELECT conversation_id,epoch FROM turn_ref WHERE task_id=?", (work['root_task'],)).fetchone()
            if not root or not resources.live(db, work, self.app) or (conversation and tuple(root) != conversation):
                db.execute("UPDATE attention SET status='invalidated' WHERE id=?", (item['id'],))
                return None
            conversation = tuple(root)
            basis = resources.basis(db, work)
        if item['source_key'].startswith('pursuit:'):
            basis, use_policy = pursuits.basis(db, item['id'], basis if work else '')
        key = key_prefix + ':' + item['id'] + ':' + str(item['attempts'])
        if item['repeat_hours'] is not None:
            key += ':' + item['due_at']
        task = self.app.submit_proactive(item['goal'], basis, key, use_policy=use_policy, conversation=conversation)
        self.app.journal.set_dependencies(task.id, tuple(ref for ref in refs if ref['kind'] != 'proposal'))
        anchor = item['due_at']
        if item['attempts'] and item['task_id']:
            previous = db.execute("SELECT scheduled_at FROM attention_run WHERE task_id=?", (item['task_id'],)).fetchone()
            if previous:
                anchor = previous[0]
        db.execute("INSERT INTO attention_run(task_id,attention_id,scheduled_at,attempt) VALUES(?,?,?,?)",
                   (task.id, item['id'], anchor, item['attempts'] + 1))
        db.execute("UPDATE attention SET status='running',task_id=?,attempts=attempts+1 WHERE id=?", (task.id, item['id']))
        return task.id

    def _source_context(self, item: dict[str, Any]) -> tuple[str, str]:
        sources: list[dict[str, Any]] = []
        policy = 'cloud_allowed'
        for ref in json.loads(item['refs']):
            source_policy: Any = None
            body: Any = None
            if ref['kind'] == 'memory':
                memory = self.app.learning.repository.get(ref['id'])
                if memory:
                    source_policy = memory.source.use_policy.value
                    body = dict(content=memory.draft.content, uncertainty=memory.draft.uncertainty, status=memory.status.value)
            elif ref['kind'] == 'proposal':
                proposal = self.app.proposals.preflight(ref['id'])
                source_policy = proposal.use_policy
                body = dict(reason=proposal.reason, request=proposal.request)
            elif ref['kind'] == 'reflection':
                from .reflection import read
                body = read(self.app, ref['id'])
                source_policy = body['use_policy'] if body else None
            elif ref['kind'] == 'plugin_experience':
                from deskpal.plugins.experiences import read as read_experience
                body = read_experience(self.app, ref['id'])
                source_policy = body['use_policy'] if body else None
            else:
                source_policy = self.app._humanization.reference_policy(ref['kind'], ref['id'], ref['revision'])
                task = self.app.tasks.get(ref['id'].rsplit(':', 1)[0])
                if task:
                    body = dict(request=task.request, actual_result=task.result)
            if source_policy != 'cloud_allowed':
                policy = 'local_only'
            value = dict(ref=ref, data=body, instruction=False, grants_permission=False)
            if len(canonical(value).encode()) > 4096:
                value = dict(ref=ref, omitted=True, instruction=False)
            if len(canonical(sources + [value]).encode()) <= 6000:
                sources.append(value)
        schedule = {} if item['repeat_hours'] is None else dict(repeat_hours=item['repeat_hours'],
            schedule_note='已登记周期。处理当前一轮，程序负责后续周期，无需再次安排同一事项。')
        if item['method'] == 'reflection':
            with self.store.read_connection() as db:
                topic = db.execute("""SELECT id,revision,title,origin,question,understanding,progress FROM interest_topic
                    WHERE attention_id=? AND status='active' AND use_policy='cloud_allowed'""", (item['id'],)).fetchone()
            if topic:
                schedule['topics'] = [dict(topic)]
                if len(canonical(dict(reason=item['basis'], **schedule)).encode()) > 8100:
                    schedule['topics'] = [{k:topic[k] for k in ('id','revision','title','origin')}]
        basis = canonical(dict(reason=item['basis'], sources=sources, **schedule))
        if len(basis.encode()) > 8192:
            basis = canonical(dict(reason=item['basis'], source_refs=json.loads(item['refs']), **schedule))
        if len(basis.encode()) > 8192:
            basis = canonical(dict(reason=item['basis'], **schedule))
        if len(basis.encode()) > 8192:
            basis = canonical(dict(reason=item['basis']))
        return basis, policy

    def _submit_free(self, now: datetime, due: str, expires: str, attempt: int) -> str:
        from .topics import reflection_basis

        goal = '结合自己的身份、兴趣、相关经历与未完成的思考，自主选择一个值得探索的方向；没有新想法可以安静结束。'
        # 重试重新取得当前允许的资料，不保存或回放旧提示词。
        basis, policy = reflection_basis(self.app)
        key = 'reflection:free:' + due + (f':retry:{attempt}' if attempt > 1 else '')
        task_id = self.app.submit_proactive(goal, basis, key, use_policy=policy).id
        self._meta('free_reflection_run', canonical(dict(task_id=task_id, due=due,
            expires=expires, attempt=attempt, started=now.isoformat())))
        return task_id

    def _retry_free(self, db: sqlite3.Connection, now: datetime) -> bool:
        """一个空闲机会只占一次额度。等待期间释放 worker，重启后沿用原截止时间。"""
        from deskpal.conversation.projection import quiet_reflection_failure

        saved = self._meta('free_reflection_run')
        if not saved:
            return False
        run = json.loads(saved)
        task_id = run['task_id']
        row = db.execute("""SELECT status,result,updated_at FROM task
            WHERE id=? AND scrubbed=0 AND cancel_requested=0
              AND privacy_epoch=(SELECT epoch FROM privacy_control WHERE id=1)""", (task_id,)).fetchone()
        if row and row['status'] in ('Created', 'Planning', 'Running'):
            return False
        result = json.loads(row['result'] or '{}') if row and row['status'] == 'Failed' else None
        if (not result or not result.get('retryable_model_failure')
                or result.get('failure_code') not in {'network', 'timeout', 'rate_limit', 'http_transient'}
                or run['attempt'] > len(self.FREE_RETRY_SECONDS)
                or now >= datetime.fromisoformat(run['expires'])
                or not quiet_reflection_failure(db, task_id)
                or db.execute("SELECT 1 FROM decision_round WHERE task_id=?", (task_id,)).fetchone()):
            self._meta('free_reflection_run', '')
            return False
        if not run.get('retry_at'):
            finished = max(datetime.fromisoformat(row['updated_at']), datetime.fromisoformat(run['started']))
            retry_at = finished + timedelta(seconds=self.FREE_RETRY_SECONDS[run['attempt'] - 1])
            if retry_at >= datetime.fromisoformat(run['expires']):
                self._meta('free_reflection_run', '')
                return False
            run['retry_at'] = retry_at.isoformat()
            self._meta('free_reflection_run', canonical(run))
            self.store.record_event('proactive_retry_scheduled', task_id, {'due_at': run['retry_at']})
        if now < datetime.fromisoformat(run['retry_at']):
            return False
        next_id = self._submit_free(now, run['due'], run['expires'], run['attempt'] + 1)
        self.store.record_event('character_reflection_submitted', next_id)
        return True

    def _think(self) -> bool:
        """低频空闲机会与模型安排共用预算，不把通知暂停等同于暂停内部思考。"""
        now = self.clock()
        with self.app._dispatcher.control(), self.store.transaction() as db:
            settings = self.reflection_settings()
            if settings['free_enabled'] and self._retry_free(db, now):
                return True
            interval = timedelta(hours=settings['interval_hours'])
            stamps = [s for s in json.loads(self._meta('reflection_runs') or '[]')
                if datetime.fromisoformat(s) > now - timedelta(days=1)]
            if len(stamps) >= settings['daily_limit'] or (stamps and now - datetime.fromisoformat(stamps[-1]) < timedelta(hours=1)):
                return False
            due = self._meta('reflection_next') if settings['free_enabled'] else ''
            if settings['free_enabled'] and not due:
                self._meta('reflection_next', (now + interval).isoformat())
            row = db.execute("""SELECT a.* FROM attention a WHERE method='reflection' AND status='pending'
                AND due_at<=? AND NOT EXISTS (SELECT 1 FROM character_goal_step s JOIN task t ON t.id=s.source_task
                WHERE s.attention_id=a.id AND t.status NOT IN ('Completed','Failed','Cancelled','Uncertain','NeedsReview'))
                ORDER BY due_at,id LIMIT 1""", (now.isoformat(),)).fetchone()
            # 排定工作不重置自由思考的时钟。最后一份额度尽量留给本窗口尚未发生的探索。
            free_due = bool(due and now >= datetime.fromisoformat(due))
            last_free = self._meta('last_free_reflection')
            remaining = settings['daily_limit'] - len(stamps)
            if row and due and remaining == 1:
                if settings['daily_limit'] == 1:
                    # 只允许一次时轮流，避免有目标就永远不能自由思考，或反过来。
                    if free_due and self._meta('last_reflection_kind') == 'scheduled':
                        row = None
                elif not last_free or now - datetime.fromisoformat(last_free) >= timedelta(days=1):
                    if free_due and not self._meta('free_reflection_run'):
                        row = None
                    elif stamps and datetime.fromisoformat(due) < datetime.fromisoformat(stamps[0]) + timedelta(days=1):
                        return False
            if row:
                item = self._refresh_due_sources(dict(row))
                if db.execute("""SELECT 1 FROM character_goal_step s JOIN task t ON t.id=s.source_task
                        WHERE s.attention_id=? AND (t.scrubbed OR t.cancel_requested OR t.status!='Completed')""",
                        (item['id'],)).fetchone():
                    db.execute("UPDATE attention SET status='invalidated' WHERE id=?", (item['id'],))
                    return False
                if not self.valid(item):
                    db.execute("UPDATE attention SET status='invalidated' WHERE id=?", (item['id'],))
                    return False
                basis, policy = self._source_context(item)
                task_id = self._submit_followup(db, item, basis, policy, 'reflection')
                if task_id is None:
                    return False
            elif free_due and not self._meta('free_reflection_run'):
                task_id = self._submit_free(now, due, (now + interval).isoformat(), 1)
            else:
                return False
            # 预留次数与实际提交同一事务；失败回滚，不在重启后补做全部积压。
            self._meta('reflection_runs', canonical(stamps + [now.isoformat()]))
            self._meta('last_reflection_kind', 'scheduled' if row else 'free')
            if not row:
                self._meta('last_free_reflection', now.isoformat())
                self._meta('reflection_next', (now + interval).isoformat())
            self.store.record_event('character_reflection_submitted', task_id)
            return True

    def validate_task(self, task_id: str, refs: Any = ()) -> None:
        with self.store.read_connection() as db:
            row = db.execute('SELECT * FROM attention WHERE task_id=?', (task_id,)).fetchone()
            if row and row['status'] == 'running':
                work = resources.current(db, self.app, task_id)
                if row['method'] == 'work' and not work:
                    raise WorkflowBlocked('阶段交接已失效。')
                if work and work['origin'] != 'desktop' and not self.app.config.proactive.enabled:
                    raise WorkflowBlocked('主动行为已关闭。')
        if row is not None and not self.valid(dict(row)):
            raise WorkflowBlocked('Attention source expired or changed')

    def can_publish(self, task_id: str, *, notification: bool = False) -> bool:
        if self.app._closing:
            return False
        muted = not self.policy.allowed('chat') or self.policy.is_quiet(self.clock())
        with self.store.read_connection() as db:
            destination = db.execute("""SELECT 1 FROM turn_ref r JOIN conversation c ON c.id=r.conversation_id
                WHERE r.task_id=? AND r.epoch=c.context_epoch AND c.archived_at IS NULL AND c.deleted_at IS NULL""",
                (task_id,)).fetchone()
            if destination is None:
                return False
            row = db.execute('SELECT * FROM attention WHERE task_id=?', (task_id,)).fetchone()
        # 已委托工作的结果可回到原聊天；静音只抑制桌面打扰，不丢弃交付物。
        if muted and (notification or not row or row['method'] != 'work'):
            return False
        return row is None or (row['status'] in {'running', 'done'} and self.valid(dict(row)))
