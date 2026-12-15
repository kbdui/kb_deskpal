"""P6 用户结束未执行关注，使用真实 Facade/数据库，禁止伪装取消运行任务。"""
from datetime import datetime, timedelta, timezone
from dataclasses import replace
import pytest

from deskpal.application import create_application
from deskpal.application.desktop import DesktopFacade
from deskpal.config import load_config
from deskpal.proactive import reflection
from deskpal.tasks.models import TaskStatus
from deskpal.workflow.models import WorkflowBlocked


def test_activity_projects_attention_reflection_and_actual_review_results(tmp_path, monkeypatch):
    config = load_config(environ={'DESKPAL_LLM_PROVIDER': 'offline', 'DESKPAL_PROACTIVE_ENABLED': 'false',
        'DESKPAL_WORKSPACE_DIR': str(tmp_path / 'workspace'), 'DESKPAL_DATA_DIR': str(tmp_path / 'data'),
        'DESKPAL_MEMORY_EMBEDDING_PROVIDER': 'disabled'})
    with create_application(config) as app:
        monkeypatch.setattr(app.proactive, 'poll', lambda: None)
        app.config = replace(app.config, proactive=replace(app.config.proactive, enabled=True))
        app.notification_control('chat', True, 'activity-test-pause-chat')
        conversation = app.conversation_ensure_default()

        def start(title, *, proactive=True):
            task = app.tasks.create(title)
            if proactive:
                app.journal.set_origin(task.id, 'proactive', '合成测试来源')
            app._conversation_repository.bind(task.id, conversation['id'], conversation['context_epoch'],
                command_id='activity-test:' + task.id, proactive=proactive)
            app.tasks.update_status(task.id, TaskStatus.PLANNING)
            app.tasks.update_status(task.id, TaskStatus.RUNNING)
            return task.id

        source = start('报告周五交。', proactive=False)
        app.tasks.update_status(source, TaskStatus.COMPLETED, result={'response': '了解了。'})
        refs = [dict(kind='dialogue_turn', id=source + ':user', revision=1)]
        due = app.proactive.clock() + timedelta(hours=1)
        scheduled = app.proactive.offer(key='activity-test-scheduled', method='review', goal='跟进报告进展',
            basis='用户提到报告周五要交。', refs=refs, due_at=due.isoformat())

        sent = start('报告有新进展')
        app.tasks.update_status(sent, TaskStatus.COMPLETED, result={'response': '我想问问报告怎么样了。', 'final_action': 'answer'})
        sent_attention = app.proactive.offer(key='activity-test-sent', method='review', goal='主动跟进', basis='报告期限临近。', refs=refs)
        failed = start('未完成的后台回访')
        app.tasks.update_status(failed, TaskStatus.FAILED, error='内部诊断文本不用于摘要')
        failed_attention = app.proactive.offer(key='activity-test-failed', method='review', goal='核对交付状态', basis='检查进展。', refs=refs)
        with app.store.transaction() as db:
            db.executemany("UPDATE attention SET task_id=?,status='done' WHERE id=?",
                           [(sent, sent_attention), (failed, failed_attention)])

        thought = start('内部思考原始提示')
        app.store.record_event('character_reflection_submitted', thought)
        reflection.record(app, thought, '如何相处', '需要给人留一点时间。', '合成测试依据。')
        app.tasks.update_status(thought, TaskStatus.COMPLETED, result={'response': '', 'final_action': 'quiet'})

        review_task = app.tasks.create('内部维护复查').id
        app.tasks.update_status(review_task, TaskStatus.PLANNING)
        app.tasks.update_status(review_task, TaskStatus.RUNNING)
        app.tasks.update_status(review_task, TaskStatus.COMPLETED, result={'internal_learning': True})
        review = 'review:proactive-review:activity-test'
        app.learning.store.register(review, kind='review', task_id=review_task, conversation_id='single:' + review_task,
            conversation_epoch=0, privacy_epoch=0, role_revision=1, refs=[])
        app.learning.store.record(review, 'synthetic-memory', 'update', '仅在学习账本内的正文', '', '')
        app.learning.store.finish(review, 'completed')

        facade = DesktopFacade(app)
        pending = facade.execute('proactive_activity', {'category': 'chat'})
        assert pending['conditions'] == {'chat': 'paused', 'reflection': 'ready', 'review': 'ready'}
        assert len(pending['items']) == 1
        row = pending['items'][0]
        assert row['id'] == 'attention:' + scheduled and row['due_at'] == due.isoformat() and row['adjustable']
        assert row['source'] == {'conversation_id': conversation['id'], 'task_id': source}

        recent = facade.execute('proactive_activity', {'tab': 'recent'})
        by_id = {item['id']: item for item in recent['items']}
        assert by_id['attention:' + sent_attention]['message']['text'] == '我想问问报告怎么样了。'
        assert by_id['attention:' + sent_attention]['status'] == 'message'
        assert by_id['attention:' + failed_attention]['status'] == 'failed'
        assert by_id['task:' + thought]['status'] == 'quiet'
        assert by_id['task:' + thought]['reflection'] == '需要给人留一点时间。'
        assert by_id[review]['memory_updated'] is True
        assert '仅在学习账本内的正文' not in str(recent)

        first = facade.execute('proactive_activity', {'tab': 'recent', 'limit': 1})
        second = facade.execute('proactive_activity', {'tab': 'recent', 'limit': 1, 'offset': 1})
        assert first['has_more'] and first['items'][0]['id'] != second['items'][0]['id']
        only_thoughts = facade.execute('proactive_activity', {'tab': 'recent', 'category': 'reflection'})
        assert [item['id'] for item in only_thoughts['items']] == ['task:' + thought]


def test_end_attention_is_idempotent_conflict_checked_and_preserves_other_data(tmp_path):
    config = load_config(environ={'DESKPAL_LLM_PROVIDER': 'offline',
        'DESKPAL_WORKSPACE_DIR': str(tmp_path / 'workspace'), 'DESKPAL_DATA_DIR': str(tmp_path / 'data'),
        'DESKPAL_MEMORY_EMBEDDING_PROVIDER': 'disabled'})
    app = create_application(config)
    try:
        due = datetime.now(timezone.utc) + timedelta(hours=1)
        def offer(key):
            return app.proactive.offer(key=key, method='review', goal='后续看看阅读计划', basis='用户刚提起',
                refs=[dict(kind='memory', id='synthetic-source', revision=1)], due_at=due.isoformat())
        first, other = offer('first'), offer('other')
        facade = DesktopFacade(app)
        params = dict(id=first, expected_status='pending', command_id='end-once')
        assert facade.execute('attention_end', params)['status'] == 'ended'
        assert facade.execute('attention_end', params)['status'] == 'ended'
        with pytest.raises(WorkflowBlocked): facade.execute('attention_end', {**params, 'id': other})
        with app.store.transaction() as db:
            db.execute("UPDATE attention SET status='running' WHERE id=?", (other,))
        with pytest.raises(WorkflowBlocked):
            facade.execute('attention_end', dict(id=other, expected_status='pending', command_id='stale'))
        items = {row['id']: row for row in facade.execute('attentions', {})['items']}
        assert items[first]['status'] == 'ended' and items[other]['status'] == 'running'
    finally:
        app.close()


def test_upcoming_schedules_filter_before_paging_and_keep_history_available(tmp_path):
    config = load_config(environ={'DESKPAL_LLM_PROVIDER': 'offline',
        'DESKPAL_WORKSPACE_DIR': str(tmp_path / 'workspace'), 'DESKPAL_DATA_DIR': str(tmp_path / 'data'),
        'DESKPAL_MEMORY_EMBEDDING_PROVIDER': 'disabled'})
    app = create_application(config)
    try:
        now = datetime.now(timezone.utc)
        for index in range(55):
            app.scheduling.create_calendar(f'旧日程{index}', (now - timedelta(days=2, minutes=index)).isoformat(), 'UTC')
        upcoming = app.scheduling.create_calendar('接下来的阅读', (now + timedelta(days=1)).isoformat(), 'UTC')
        facade = DesktopFacade(app)
        page = facade.execute('schedule_items', {'status': 'upcoming', 'limit': 50})
        assert [item['title'] for item in page['items']] == ['接下来的阅读']
        assert not page['has_more']
        history = facade.execute('schedule_items', {'status': 'all', 'limit': 50})
        assert history['has_more'] and len(history['items']) == 50
    finally:
        app.close()


def test_ending_attention_during_lookup_does_not_reactivate_internal_review(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    config = load_config(environ={'DESKPAL_LLM_PROVIDER': 'offline',
        'DESKPAL_WORKSPACE_DIR': str(tmp_path / 'workspace'), 'DESKPAL_DATA_DIR': str(tmp_path / 'data'),
        'DESKPAL_MEMORY_EMBEDDING_PROVIDER': 'disabled'})
    config = replace(config, proactive=replace(config.proactive, enabled=False))
    app = create_application(config)
    try:
        now = datetime.now(timezone.utc)
        source = app.memory.remember('合成复查依据')
        identity = app.proactive.offer(key='race', method='maintenance', goal='复核一个未决理解', basis='合成依据',
            refs=[dict(kind='memory', id=source.id, revision=source.revision)], due_at=(now + timedelta(seconds=10)).isoformat())
        app.proactive.clock = lambda: now + timedelta(seconds=20)
        enqueued = []
        monkeypatch.setattr(app.proactive, 'valid', lambda item: True)
        monkeypatch.setattr(app.learning, 'review_candidates', lambda now: [])
        def lookup(request):
            app.proactive.end_attention(identity, 'pending', 'end-during-lookup')
            return SimpleNamespace(revisions=())
        monkeypatch.setattr(app._interaction, 'retrieve', lookup)
        monkeypatch.setattr(app.proactive, '_enqueue_review', enqueued.append)
        assert app.proactive._maintenance()
        assert not enqueued
        assert app.proactive.page()['items'][0]['status'] == 'ended'
    finally:
        app.close()
