"""真实存储、调度与工具，模拟模型选择。限临时角色和工作区。"""
from contextlib import closing
import json

import pytest

from deskpal.application import create_application
from deskpal.conversation.extract import prepare
from deskpal.llm.models import LLMResponse
from deskpal.proactive import topics
from deskpal.proactive.presentation import activity_page
from deskpal.sandbox.errors import IsolationError
from deskpal.tasks.models import TaskStatus
from deskpal.tools.models import ToolCall
from tests.integration.agent.test_proactive_controls import setup as host, attention_task, user_turn, until


def call(name, **args):
    return LLMResponse('', (ToolCall(name, args),))


def script(model, *responses):
    it = iter(responses)
    model.fn = lambda *_: next(it)


def delegate(app, model, uploads=()):
    conv = app.conversation_create('合成分析', 'work-conv')
    script(model, call('time'), call('work_checkpoint', progress='已核对时间', remaining='分析两行数字',
                                    criteria='核对均值并给出结果'), LLMResponse('已安排后续步骤。'))
    task = app.submit('分析表格并核验', conversation_id=conv['id'], expected_context_epoch=0,
                      desktop_user=True, uploads=uploads, use_policy='cloud_allowed')
    answer = app.wait(task.id, 10)
    assert answer.status == TaskStatus.COMPLETED, answer
    attempts = app.journal.attempts(task.id)
    assert attempts[-1].result.success, attempts
    return conv, task.id, attempts[-1].result.output['id']


def poll_next(app, clock, identity):
    until(lambda: not app._dispatcher.diagnostics()['active_task_id'])
    clock.advance(75)
    app.proactive.poll()
    row = attention_task(app, identity)
    assert row['task_id'], row
    return app.wait(row['task_id'], 10)


def test_work_restart_upload_receipt_quiet_and_new_permission_check(host, monkeypatch):
    app, model, _, clock, config = host
    with monkeypatch.context() as patch:
        patch.setattr(type(app.config.llm), 'supported', property(lambda _: True))
        conv, root, identity = delegate(app, model, (prepare('series.csv', b'month,value\nJan,3\nFeb,5'),))
    item, = activity_page(app, category='work')['items']
    assert item['stage'] == 2 and item['stop_status'] == 'pending' and item['receipt_count'] == 1
    assert item['source']['conversation_id'] == conv['id']
    assert model.feedback[-1]['work']['criteria'] == '核对均值并给出结果'
    assert app.close(10)
    with create_application(config) as restarted:
        restarted.proactive.clock = clock
        restarted.notification_policy.set('chat', True, None, 'pause')
        script(model, call('work_history', stage=1),
               call('tool_result_page', stage=1, call_id='round-0-step-0'),
               call('analyze_table', upload_name='series.csv'),
               call('work_checkpoint', progress='均值为4', remaining='交付文件'), LLMResponse('均值为4。'))
        answer = poll_next(restarted, clock, identity)
        assert answer.status == TaskStatus.COMPLETED and answer.response, answer
        assert not restarted.proactive.can_publish(answer.task_id, notification=True)
        assert restarted._humanization.turn(answer.task_id)['conversation_id'] == conv['id']
        attempts = restarted.journal.attempts(answer.task_id)
        assert len(attempts) == 4 and all(a.result.success for a in attempts), attempts
        assert '分析表格并核验' in attempts[0].result.output['text']
        assert 'series.csv' in str(model.requests[-1])
        script(model, call('write_text', path='result.txt', text='4'))
        final = poll_next(restarted, clock, attempts[-1].result.output['id'])
        assert final.status == TaskStatus.WAITING
        assert not (restarted.core.workspace_dir/'result.txt').exists()
        assert restarted._table_upload(final.task_id, 'series.csv').startswith('month')
        model.fn = lambda *_: LLMResponse('普通对话。')
        unrelated, _ = user_turn(restarted, conv)
        with pytest.raises(IsolationError):
            restarted._table_upload(unrelated.id, 'series.csv')
        assert restarted.journal.attempts(root)[0].result.tool_name == 'time'


@pytest.mark.parametrize('action', ['stop', 'clear', 'workspace', 'cancel'])
def test_no_work_after_invalid_source_or_stop(host, action):
    app, model, _, clock, _ = host
    conv, root, identity = delegate(app, model)
    if action == 'stop':
        app.proactive.end_attention(identity, 'pending', 'stop-work')
    elif action == 'clear':
        app.conversation_clear(conv['id'], conv['revision'], 'clear-work')
    elif action == 'workspace':
        with app.store.transaction() as db:
            db.execute("UPDATE work_item SET workspace_key='different'")
    else:
        with app.store.transaction() as db:
            db.execute("UPDATE task SET status='Cancelled' WHERE id=?", (root,))
    clock.advance(90)
    app.proactive.poll()
    row = attention_task(app, identity)
    assert not row['task_id'] and row['status'] in ('ended','cancelled','invalidated'), row
    assert len(model.requests) == 3
    if action == 'clear':
        with app.store.read_connection() as db:
            for table in ('work_resource', 'work_stage', 'work_item'):
                assert not db.execute("SELECT 1 FROM " + table).fetchone()
        assert not row['goal'] and not row['basis']


def test_topic_rotation_and_chat_selection(host):
    app, model, _, clock, _ = host
    user, conv = user_turn(app)
    for name in ('海棠','星系','微积分','光谱','音乐','建筑'):
        topics.save(app, user.id, title=name, origin='character', motivation='想再研究', question='可以如何继续')
    first = json.loads(topics.reflection_basis(app)[0])['topics']
    clock.advance(100)
    other = json.loads(topics.reflection_basis(app)[0])['topics']
    assert len({t['id'] for t in first + other}) == 6
    assert len(activity_page(app, tab='topics')['items']) == 6
    result = app.submit('谈谈微积分吧', conversation_id=conv['id'], expected_context_epoch=0)
    assert app.wait(result.id, 10).status == TaskStatus.COMPLETED
    assert 'related_topics' in str(model.requests[-1]) and '建筑' not in str(model.requests[-1])


def test_self_understanding_is_bounded_and_uses_real_role(host):
    from deskpal.memory.contracts import MemorySource, MemoryDraft, ClaimType
    app, model, _, clock, _ = host
    subject = 'character:' + app.interaction_snapshot()['character_card']['id']
    for i in range(6):
        text = f'我倾向先比较再给建议{i}'
        speaker = subject if i < 5 else 'character:other'
        item = app.learning.repository.ingest(MemorySource(text, origin='character_reflection',
            speaker_kind='character', speaker_id=speaker), MemoryDraft(text, text, subject=speaker,
            claim_type=ClaimType.HYPOTHESIS), idempotency_key='self-' + str(i))
        if i != 4:
            app.learning.repository.accept(item.id, item.revision)
    user_turn(app)
    request = str(model.requests[-1])
    assert '我倾向先比较再给建议3' in request and '我倾向先比较再给建议4' not in request
    assert '我倾向先比较再给建议5' not in request and '我倾向先比较再给建议0' not in request
    from deskpal.application.desktop import DesktopFacade
    preview = DesktopFacade(app).execute('interaction_snapshot', {})['self_understanding']
    assert len(preview) == 3 and preview[0]['content'].endswith('3')


def test_stage_cannot_repeat_successful_write(host):
    app, model, _, clock, _ = host
    app.set_workspace_edit(True, 0)
    conv = app.conversation_ensure_default()
    write = call('write_text', path='already.txt', text='first', overwrite=True)
    script(model, write, call('work_checkpoint', progress='文件已写入', remaining='核对文件'), LLMResponse('稍后核对。'))
    task = app.submit('创建并核对文件', conversation_id=conv['id'], expected_context_epoch=0, desktop_user=True)
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    identity = app.journal.attempts(task.id)[-1].result.output['id']
    target = app.core.workspace_dir / 'already.txt'
    assert target.read_text('utf-8') == 'first'
    target.write_text('new version', encoding='utf-8')
    script(model, write)
    result = poll_next(app, clock, identity)
    assert result.status == TaskStatus.FAILED
    assert not app.journal.attempts(result.task_id)
    assert target.read_text('utf-8') == 'new version'


def test_desktop_stage_limit_and_no_requeue_loop(host):
    app, model, _, clock, _ = host
    _, _, identity = delegate(app, model)
    for stage in range(2, 10):
        script(model, call('work_checkpoint', progress=f'核对过第{stage}项', remaining=f'处理第{stage+1}项'),
               LLMResponse('本阶段已结束。'))
        result = poll_next(app, clock, identity)
        assert result.status == TaskStatus.COMPLETED, result
        outcome = app.journal.attempts(result.task_id)[0].result
        if stage < 9:
            assert outcome.success and outcome.output['stage'] == stage
            identity = outcome.output['id']
        else:
            assert not outcome.success
    app.proactive.poll()
    assert not activity_page(app, category='work')['items']
    with app.store.read_connection() as db:
        assert db.execute('SELECT count(*) FROM work_item').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM work_stage').fetchone()[0] == 8


def test_upgrade_v12_retains_existing_records(tmp_path):
    from deskpal.workflow.store import WorkflowStore
    path = tmp_path / 'old.sqlite3'
    with closing(WorkflowStore(path)) as old:
        with old.transaction() as db:
            for table in ('work_resource', 'work_stage', 'work_item', 'topic_visit'):
                db.execute('DROP TABLE ' + table)
            db.execute("INSERT INTO proactive_meta VALUES('upgrade_marker','kept')")
            db.execute('UPDATE schema_version SET version=12')
    with closing(WorkflowStore(path)) as upgraded:
        with upgraded.read_connection() as db:
            assert db.execute("SELECT value FROM proactive_meta WHERE key='upgrade_marker'").fetchone()[0] == 'kept'
            assert not db.execute('SELECT 1 FROM work_item').fetchone()
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
    assert len(list(tmp_path.glob('*.schema-12-*.backup'))) == 1
