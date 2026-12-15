"""P5：合成档案、实际工厂和账本；无真实模型、通知或用户数据库。"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from threading import Event
import time

import pytest

from deskpal.application import create_application, factory
from deskpal.application.desktop import DesktopFacade
from deskpal.config import load_config
from deskpal.llm.models import LLMResponse
from deskpal.tasks.models import TaskStatus
from deskpal.tools.models import ToolCall, ToolResult, ToolSpec, PermissionLevel
from deskpal.workflow.models import WorkflowBlocked
from deskpal.workflow.store import WorkflowStore


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class Model:
    def __init__(self):
        self.requests = []
        self.feedback = []
        self.feedback_fn = lambda data: dict(memories=[], reviews=[], habits=[], emotion=None, summary=None)
        self.fn = lambda messages, tools: LLMResponse('这是实际回复。')

    def chat(self, messages, *, tools=()):
        if messages[0].content.startswith('[CONTEXT_UNDERSTANDING]'):
            return LLMResponse('{"entries":[]}')
        if messages[0].content.startswith('[EXPRESSION]'):
            return LLMResponse('{"reply_text":"这是组织后的实际回复。"}')
        if messages[0].content.startswith('[MEMORY_FEEDBACK]'):
            payload = json.loads(messages[-1].content)
            self.feedback.append(payload)
            return LLMResponse(json.dumps(self.feedback_fn(payload), ensure_ascii=False))
        self.requests.append(messages)
        result = self.fn(messages, tools)
        if not result.tool_calls:
            decision = json.loads(result.content) if result.content.lstrip().startswith('{') else dict(action='answer', reply=result.content)
            decision.setdefault('organize_memory', decision['action'] == 'answer')
            return LLMResponse(json.dumps(decision, ensure_ascii=False))
        return result

    def generate(self, prompt):
        raise AssertionError('Unexpected model entry')


class Probe:
    spec = ToolSpec('probe', '仅测试的合成工具', {'type':'object','properties':{'value':{'type':'string'}},'required':['value'],'additionalProperties':False}, PermissionLevel.AUTOMATIC)

    def __init__(self):
        self.values = []
        self.entered, self.release = Event(), Event()
        self.block = False

    def execute(self, arguments, context):
        self.entered.set()
        if self.block:
            assert self.release.wait(10)
        self.values.append(arguments['value'])
        return ToolResult(True, 'actual-' + arguments['value'])


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path = tmp_path / 'config.toml'
    path.write_text('[llm]\nprovider="offline"\n[storage]\ndata_dir="data"\n[sandbox]\nworkspace_dir="workspace"\n[proactive]\nenabled=false\n', encoding='utf-8')
    model = Model()
    monkeypatch.setattr(factory, 'OfflineLLMProvider', lambda: model)
    config = load_config(path, environ={})
    app = create_application(config)
    probe = Probe()
    app.tools.register(probe)
    clock = Clock()
    app.proactive.clock = clock
    app.notification_policy.clock = clock
    try:
        yield app, model, probe, clock, config
    finally:
        probe.release.set()
        assert app.close(timeout=10)


def until(fn):
    deadline = time.monotonic() + 10
    while not fn():
        assert time.monotonic() < deadline
        time.sleep(.01)


def user_turn(app, conversation=None):
    conversation = conversation or app.conversation_ensure_default()
    task = app.submit('今天准备面试。', conversation_id=conversation['id'], expected_context_epoch=conversation['context_epoch'])
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    return task, conversation


def enable(app):
    app.config = replace(app.config, proactive=replace(app.config.proactive, enabled=True))
    app.rules.config = app.config.proactive
    app.notification_policy.set_quiet(0, 0, False, "test-disable-quiet")
    for method in ('event', 'opportunity', 'fallback'):
        app.proactive.method(method, False)


def offer(app, task, key='topic'):
    link = app._humanization.turn(task.id)
    return app.proactive.offer(key=key, method='review', goal='看看面试准备是否仍需关心，必要时安静。',
        basis='用户先前提到面试，结合最新消息再判断。', refs=[dict(kind='dialogue_turn', id=task.id+':user', revision=link['sequence'])])


def attention_task(app, identity):
    with app.store.read_connection() as db:
        row = db.execute('SELECT * FROM attention WHERE id=?', (identity,)).fetchone()
        return dict(row)


def pause_after_group(app, model, probe):
    count = [0]
    def decide(messages, tools):
        count[0] += 1
        if count[0] == 1:
            return LLMResponse('', (ToolCall('probe', {'value':'one'}), ToolCall('probe', {'value':'two'})))
        return LLMResponse('依据实际结果完成。')
    model.fn = decide
    probe.block = True
    task = app.submit('做两步，再判断。')
    assert probe.entered.wait(5)
    assert app.pause_task(task.id, 'pause').status == TaskStatus.RUNNING
    assert app.task_control.snapshot(task.id)['requested']
    probe.release.set()
    result = app.wait(task.id, 10)
    assert result.status == TaskStatus.PAUSED, result
    assert probe.values == ['one','two']
    assert count[0] == 1
    return task


def test_pause_group_continue_same_task_and_amendment(setup):
    app, model, probe, _, _ = setup
    task = pause_after_group(app, model, probe)
    app.append_requirement(task.id, '最终简短说明即可。', 'amend')
    assert app.tasks.get(task.id).status == TaskStatus.PAUSED
    app.continue_task(task.id, 'continue')
    result = app.wait(task.id, 10)
    assert result.status == TaskStatus.COMPLETED, result
    assert result.task_id == task.id
    assert probe.values == ['one','two']
    assert '最终简短说明' in '\n'.join(m.content for m in model.requests[-1])


def test_paused_worker_available_and_repeat_commands_no_duplicate(setup):
    app, model, probe, _, _ = setup
    task = pause_after_group(app, model, probe)
    assert app.pause_task(task.id, 'pause').status == TaskStatus.PAUSED
    assert app.run('另一项普通聊天').status == TaskStatus.COMPLETED
    assert app.tasks.get(task.id).status == TaskStatus.PAUSED
    assert app.command_status('pause')['accepted']
    app.continue_task(task.id, 'continue')
    app.continue_task(task.id, 'continue')
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    assert probe.values == ['one','two']


def test_pause_restart_retained_then_explicit_continue(setup):
    app, model, probe, _, config = setup
    task = pause_after_group(app, model, probe)
    assert app.close(10)
    other = create_application(config)
    other.tools.register(probe)
    try:
        assert other.tasks.get(task.id).status == TaskStatus.PAUSED
        assert probe.values == ['one','two']
        other.continue_task(task.id, 'continue-after-open')
        result = other.wait(task.id, 10)
        assert result.status == TaskStatus.COMPLETED, result
        assert probe.values == ['one','two']
    finally:
        assert other.close(10)


def test_paused_can_cancel_cannot_resume(setup):
    app, model, probe, _, _ = setup
    task = pause_after_group(app, model, probe)
    assert app.cancel_task(task.id).status == TaskStatus.CANCELLED
    with pytest.raises(WorkflowBlocked):
        app.continue_task(task.id, 'late-continue')
    assert probe.values == ['one','two']


def test_pause_terminal_honest_and_command_conflict(setup):
    app, _, _, _, _ = setup
    task, _ = user_turn(app)
    assert app.pause_task(task.id, 'late-pause').status == TaskStatus.COMPLETED
    with pytest.raises(ValueError):
        app.continue_task(task.id, 'late-pause')


def test_paused_budget_not_reset(setup):
    app, model, probe, _, _ = setup
    task = pause_after_group(app, model, probe)
    with app.store.transaction() as db:
        db.execute('UPDATE task_control SET elapsed=181 WHERE task_id=?', (task.id,))
    app.continue_task(task.id, 'continue-budget')
    assert app.wait(task.id, 10).status == TaskStatus.NEEDS_REVIEW
    assert len(model.requests) == 1


def test_pause_waiting_resume_does_not_authorize(setup):
    app, model, _, _, _ = setup
    model.fn = lambda messages, tools: LLMResponse('', (ToolCall('write_text', {'path':'draft.txt','text':'test'}),))
    task = app.submit('写文件')
    assert app.wait(task.id, 10).status == TaskStatus.WAITING
    assert app.pause_task(task.id, 'pause-wait').status == TaskStatus.PAUSED
    assert app.continue_task(task.id, 'continue-wait').status == TaskStatus.CREATED
    assert app.wait(task.id, 10).status == TaskStatus.WAITING
    assert not app.journal.attempts(task.id)
    assert 'confirm' in app.task_review(task.id)['available_actions']


def test_pause_persistence_failure_rolls_back(setup, monkeypatch):
    app, model, _, _, _ = setup
    model.fn = lambda messages, tools: LLMResponse('', (ToolCall('write_text', {'path':'draft.txt','text':'test'}),))
    task = app.submit('写文件')
    assert app.wait(task.id, 10).status == TaskStatus.WAITING
    original = app.tasks.update_status
    monkeypatch.setattr(app.task_control.tasks, 'update_status', lambda *a, **kw: (_ for _ in ()).throw(sqlite3.OperationalError('synthetic')))
    with pytest.raises(sqlite3.OperationalError):
        app.pause_task(task.id, 'fail-pause')
    assert app.tasks.get(task.id).status == TaskStatus.WAITING
    assert not app.task_control.snapshot(task.id)['requested']


def test_proactive_quiet_uses_core_no_fake_user_no_empty_message(setup):
    app, model, _, _, _ = setup
    task, conversation = user_turn(app)
    feedback_count = len(model.feedback)
    enable(app)
    identity = offer(app, task)
    model.fn = lambda messages, tools: LLMResponse('{"action":"quiet","reply":""}')
    app.proactive.poll()
    active = attention_task(app, identity)['task_id']
    result = app.wait(active, 10)
    assert result.status == TaskStatus.COMPLETED, result
    assert result.response == ''
    assert app.journal.origin(active)['kind'] == 'proactive'
    assert 'task_origin' in '\n'.join(m.content for m in model.requests[-1])
    assert len(model.feedback) == feedback_count  # quiet 不再创建一份反馈输入；此前用户轮次仍正常学习。
    assert app.learning.receipt(active)['reason'] == 'model_deferred'
    timeline = app.conversation_timeline(conversation['id'])['items']
    assert not [item for item in timeline if item['task_id'] == active]


def test_proactive_answer_published_once_and_never_user_instruction(setup):
    app, model, _, _, _ = setup
    task, conversation = user_turn(app)
    enable(app)
    identity = offer(app, task)
    app.proactive.poll()
    active = attention_task(app, identity)['task_id']
    assert app.wait(active, 10).status == TaskStatus.COMPLETED
    app.proactive.poll()
    app.proactive.poll()
    items = [item for item in app.conversation_timeline(conversation['id'])['items'] if item['task_id'] == active]
    assert [i['body'] for i in items if i['kind'] == 'assistant_message' and i['body']] == ['这是实际回复。']
    assert not [i for i in items if i['kind']=='user_message']
    assert attention_task(app, identity)['attempts'] == 1


@pytest.mark.parametrize('mode', ['chat', 'reflection'])
def test_scheduled_followup_uses_project_context_and_timeline(setup, mode):
    app, model, _, clock, _ = setup
    default = app.conversation_ensure_default()
    project = app.conversation_create('专项面试准备', 'new-project')
    source, _ = user_turn(app, project)
    recent = app.submit('我已经准备好模拟题了。', conversation_id=project['id'],
        expected_context_epoch=project['context_epoch'])
    assert app.wait(recent.id, 10).status == TaskStatus.COMPLETED
    enable(app)
    due = clock() + timedelta(minutes=20)
    identity = app.proactive.schedule(source.id, '再问面试准备进度', '上一轮安排了跟进', due.isoformat(), mode)
    clock.advance(20 * 60)
    model.fn = lambda messages, tools: LLMResponse('来跟进一下之前的面试准备。')
    app.proactive.poll()
    task_id = attention_task(app, identity)['task_id']
    assert task_id and app.wait(task_id, 10).status == TaskStatus.COMPLETED
    assert '我已经准备好模拟题了。' in '\n'.join(message.content for message in model.requests[-1])
    project_items = [item for item in app.conversation_timeline(project['id'])['items'] if item['task_id'] == task_id]
    assert [(item['kind'], item['body']) for item in project_items if item['body']] == [
        ('assistant_message', '来跟进一下之前的面试准备。')]
    assert not any(item['task_id'] == task_id for item in app.conversation_timeline(default['id'])['items'])


@pytest.mark.parametrize('change', ['archive', 'clear', 'delete'])
def test_followup_does_not_leave_original_conversation_after_it_becomes_unavailable(setup, change):
    app, model, _, _, _ = setup
    default = app.conversation_ensure_default()
    project = app.conversation_create('专项面试准备', 'new-project')
    source, _ = user_turn(app, project)
    memory = app.memory.remember('仍然可用的面试背景。')
    enable(app)
    identity = app.proactive.offer(key='project-review', method='review', goal='检查面试计划', basis='上次安排', refs=[
        dict(kind='dialogue_turn', id=source.id + ':user', revision=app._humanization.turn(source.id)['sequence']),
        dict(kind='memory', id=memory.id, revision=memory.revision),
    ])
    if change == 'archive':
        app.conversation_update(project['id'], project['revision'], 'archive-project', archived=True)
    elif change == 'clear':
        app.conversation_clear(project['id'], project['revision'], 'clear-project')
    else:
        app.conversation_delete(project['id'], project['revision'], 'delete-project')
    before = len(model.requests)
    app.proactive.poll()
    assert attention_task(app, identity)['status'] == 'invalidated'
    assert attention_task(app, identity)['task_id'] is None
    assert len(model.requests) == before
    assert not app.conversation_timeline(default['id'])['items']


def test_archive_during_followup_suppresses_late_reply(setup):
    app, model, _, _, _ = setup
    project = app.conversation_create('专项面试准备', 'new-project')
    source, _ = user_turn(app, project)
    enable(app)
    identity = offer(app, source)
    entered, release = Event(), Event()

    def blocked(messages, tools):
        entered.set()
        assert release.wait(10)
        return LLMResponse('在途的主动回复')

    model.fn = blocked
    app.proactive.poll()
    task_id = attention_task(app, identity)['task_id']
    try:
        assert entered.wait(5)
        app.conversation_update(project['id'], project['revision'], 'archive-project', archived=True)
    finally:
        release.set()
    assert app.wait(task_id, 10).response == ''
    assert not any(item['task_id'] == task_id and item['body'] for item in app.conversation_timeline(project['id'])['items'])


def test_automatic_work_followup_requires_a_concrete_effect_and_rechecks_old_queue(setup):
    app, model, _, _, _ = setup
    conversation = app.conversation_ensure_default()

    def run_tool(name, arguments, grants=()):
        decisions = iter((LLMResponse('', (ToolCall(name, arguments),)),
                          LLMResponse('{"action":"answer","reply":"已核对本轮结果。","organize_memory":false}')))
        model.fn = lambda messages, tools: next(decisions)
        task = app.submit('合成操作：' + name, conversation_id=conversation['id'],
                          expected_context_epoch=conversation['context_epoch'], authorized_tools=grants)
        result = app.wait(task.id, 10)
        assert result.status == TaskStatus.COMPLETED
        assert result.tool_results[0].success
        return task

    echo = run_tool('echo', {'text': 'test'})
    run_tool('document_search', {'query': '不会命中的文件'})
    written = run_tool('write_text', {'path': 'note.txt', 'text': '一份草稿', 'overwrite': True}, ('write_text',))
    app.proactive.opportunity()
    app.proactive.opportunity()
    items = app.proactive.page()['items']
    assert len(items) == 1
    automatic = attention_task(app, items[0]['id'])
    assert automatic['source_key'] == 'opportunity:' + written.id and app.proactive.valid(automatic)

    origin = app._humanization.turn(echo.id)
    legacy = app.proactive.offer(key='opportunity:' + echo.id, method='opportunity', goal='旧版回访',
        basis='旧版工具记录', refs=[dict(kind='dialogue_turn', id=echo.id+':user', revision=origin['sequence'])])
    assert not app.proactive.valid(attention_task(app, legacy))
    explicit = offer(app, echo, key='explicit-review')
    assert app.proactive.valid(attention_task(app, explicit))


def test_new_pause_during_model_suppresses_late_publish(setup):
    app, model, _, _, _ = setup
    task, conversation = user_turn(app)
    enable(app)
    identity = offer(app, task)
    entered, release = Event(), Event()
    def blocked(messages, tools):
        entered.set()
        assert release.wait(10)
        return LLMResponse('想主动说的话')
    model.fn = blocked
    app.proactive.poll()
    active = attention_task(app, identity)['task_id']
    try:
        assert entered.wait(5)
        app.notification_control('chat', True, 'mute-late')
    finally:
        release.set()
    assert app.wait(active, 10).response == ''
    assert not [i for i in app.conversation_timeline(conversation['id'])['items'] if i['task_id']==active]


def test_policy_scopes_deadline_and_restart(setup):
    app, _, _, clock, config = setup
    end = (clock() + timedelta(hours=2)).isoformat()
    app.notification_control('chat', True, 'mute-chat', end)
    assert not app.notification_policy.allowed('chat')
    assert app.notification_policy.allowed('reminder')
    app.notification_control('reminder', True, 'mute-reminder')
    assert app.close(10)
    other = create_application(config)
    try:
        other.notification_policy.clock = clock
        assert not other.notification_policy.allowed('chat')
        clock.advance(7201)
        assert other.notification_policy.allowed('chat')
        assert not other.notification_policy.allowed('reminder')
    finally:
        assert other.close(10)


def test_quiet_settings_can_be_saved_with_the_current_reminder_switch(setup):
    app, _, _, _, _ = setup
    facade = DesktopFacade(app)
    quiet = facade.execute('notification_policy', {})['quiet']
    assert quiet['reminder_bypass'] is False

    # 模拟设置页关掉安静时段，继续使用读取到的提醒开关。
    off = facade.execute('notification_quiet', dict(command_id='quiet-off', quiet_start=quiet['quiet_end'],
        quiet_end=quiet['quiet_end'], reminder_bypass=quiet['reminder_bypass']))['quiet']
    assert off['quiet_start'] == off['quiet_end']
    allowed = facade.execute('notification_quiet', dict(command_id='quiet-bypass', quiet_start=off['quiet_start'],
        quiet_end=off['quiet_end'], reminder_bypass=True))['quiet']
    assert allowed['reminder_bypass'] is True

    saved = facade.execute('notification_quiet', dict(command_id='quiet-time', quiet_start=21 * 60 + 30,
        quiet_end=allowed['quiet_end'], reminder_bypass=allowed['reminder_bypass']))['quiet']
    assert saved['quiet_start'] == 21 * 60 + 30
    assert saved['quiet_end'] == quiet['quiet_end']
    assert saved['reminder_bypass'] is True
    assert facade.execute('notification_policy', {})['quiet'] == saved


def test_policy_invalid_and_deduplicated(setup):
    app, _, _, _, _ = setup
    first = app.notification_control('chat', True, 'mute')
    assert app.notification_control('chat', True, 'mute')['chat']['revision'] == first['chat']['revision']
    with pytest.raises(ValueError):
        app.notification_control('reminder', True, 'mute')
    with pytest.raises(ValueError):
        app.notification_control('chat', True, 'naive', '2026-11-01T08:00:00')


def test_attention_dedup_trigger_removal_and_sources(setup):
    app, _, _, _, _ = setup
    task, _ = user_turn(app)
    enable(app)
    first = offer(app, task)
    assert offer(app, task) == first
    app.proactive.method('review', False)
    assert attention_task(app, first)['status'] == 'cancelled'
    assert app.tasks.get(task.id).status == TaskStatus.COMPLETED
    assert app.notification_policy.allowed('chat')


def test_expired_and_revoked_attention_not_executed(setup):
    app, model, _, clock, _ = setup
    task, _ = user_turn(app)
    enable(app)
    identity = offer(app, task)
    with app.store.transaction() as db:
        db.execute("UPDATE dependency_version SET active=0 WHERE kind='dialogue_turn' AND object_id=?", (task.id+':user',))
    app.proactive.poll()
    assert attention_task(app, identity)['status'] == 'invalidated'
    assert len(model.requests) == 1
    clock.advance(3*86400)
    app.proactive.poll()
    assert not attention_task(app, identity)['task_id']


def test_model_review_clamped_and_no_silence_based_wakeup(setup):
    app, _, _, clock, _ = setup
    task, _ = user_turn(app)
    identity = app.proactive.schedule(task.id, '有依据的复查', '用户提到面试，之后检查是否仍适用', (clock()+timedelta(seconds=1)).isoformat())
    row = attention_task(app, identity)
    assert datetime.fromisoformat(row['due_at']) >= clock()+timedelta(seconds=900)
    enable(app)
    app.proactive.poll()
    assert not attention_task(app, identity)['task_id']


def test_proactive_cannot_mutate_persona_as_user(setup):
    app, model, _, _, _ = setup
    task, _ = user_turn(app)
    enable(app)
    identity = offer(app, task)
    model.fn = lambda messages, tools: LLMResponse('', (ToolCall('memory_remember', {'content':'凭空认为用户喜欢这个'}),))
    app.proactive.poll()
    active = attention_task(app, identity)['task_id']
    assert app.wait(active, 10).status == TaskStatus.NEEDS_REVIEW
    assert not app.journal.attempts(active)


def test_desktop_control_receipts_and_actual_status(setup):
    app, model, probe, _, _ = setup
    task = pause_after_group(app, model, probe)
    facade = DesktopFacade(app)
    review = facade.execute('task_review', {'task_id':task.id})
    assert 'task_continue' in review['available_actions']
    assert review['pause_control']['checkpoint'] == 'continue'
    facade.execute('task_continue', {'task_id':task.id, 'command_id':'desktop-continue'})
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    assert facade.execute('command_status', {'command_id':'desktop-continue'})['accepted']


def test_workflow_v4_upgrade_and_missing_current_schema_rejected(tmp_path):
    from deskpal.workflow.migrations import SCHEMA_VERSION, migrate_schema_1, migrate_schema_2
    from deskpal.workflow.schema_v4 import migrate_schema_3
    from deskpal.workflow.store import _SCHEMA

    path = tmp_path/'workflow.sqlite3'
    db = sqlite3.connect(path)
    with db:
        for statement in _SCHEMA:
            db.execute(statement)
        migrate_schema_1(db)
        migrate_schema_2(db)
        migrate_schema_3(db)
    db.close()
    store = WorkflowStore(path)
    with store.read_connection() as db:
        assert db.execute('SELECT version FROM schema_version').fetchone()[0] == SCHEMA_VERSION
    store.close()
    db = sqlite3.connect(path)
    db.execute('DROP TABLE attention'); db.commit(); db.close()
    with pytest.raises(ValueError):
        WorkflowStore(path)


def test_proactive_answer_is_assistant_only_history(setup):
    app, model, _, _, _ = setup
    task, conversation = user_turn(app)
    enable(app)
    identity = offer(app, task)
    app.proactive.poll()
    active = attention_task(app, identity)['task_id']
    assert app.wait(active, 10).status == TaskStatus.COMPLETED
    user_turn(app)
    historical = '\n'.join(m.content for m in model.requests[-1])
    assert active + ':assistant' in historical
    assert active + ':user' not in historical


def test_proactive_external_action_still_waits_for_permission(setup):
    app, model, _, _, _ = setup
    task, _ = user_turn(app)
    enable(app)
    identity = offer(app, task)
    model.fn = lambda messages, tools: LLMResponse('', (ToolCall('write_text', {'path':'plan.txt','text':'test'}),))
    app.proactive.poll()
    active = attention_task(app, identity)['task_id']
    assert app.wait(active, 10).status == TaskStatus.WAITING
    assert not app.journal.attempts(active)
    assert 'confirm' in app.task_review(active)['available_actions']
    assert not (app.config.sandbox.workspace_dir/'plan.txt').exists()


def test_active_user_task_defers_proactive_check(setup):
    app, model, probe, _, _ = setup
    previous, _ = user_turn(app)
    enable(app)
    identity = offer(app, previous)
    model.fn = lambda messages, tools: LLMResponse('', (ToolCall('probe', {'value':'work'}),))
    probe.block = True
    task = app.submit('正在工作')
    try:
        assert probe.entered.wait(5)
        app.proactive.poll()
        assert not attention_task(app, identity)['task_id']
        assert app.tasks.get(task.id).status == TaskStatus.RUNNING
    finally:
        model.fn = lambda messages, tools: LLMResponse('完成')
        probe.release.set()
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED


def test_source_clear_during_pause_does_not_repopulate_chat(setup):
    app, model, probe, _, _ = setup
    conversation = app.conversation_ensure_default()
    count = [0]
    def model_fn(messages, tools):
        count[0] += 1
        return LLMResponse('', (ToolCall('probe', {'value':'work'}),)) if count[0]==1 else LLMResponse('完成')
    model.fn = model_fn
    probe.block = True
    task = app.submit('处理这个事项', conversation_id=conversation['id'], expected_context_epoch=conversation['context_epoch'])
    assert probe.entered.wait(5)
    app.pause_task(task.id, 'pause-clear')
    probe.release.set()
    assert app.wait(task.id, 10).status == TaskStatus.PAUSED
    current = app.conversation_ensure_default()
    app.conversation_clear(current['id'], current['revision'], 'clear')
    with pytest.raises(WorkflowBlocked):
        app.continue_task(task.id, 'resume-clear')
    assert not [i for i in app.conversation_timeline(current['id'])['items'] if i['body']]


def test_chat_manages_existing_attention_and_rejects_stale_or_missing_target(setup):
    app, model, _, clock, _ = setup
    source, conversation = user_turn(app)
    identity = offer(app, source)
    due = (clock() + timedelta(hours=3)).isoformat()
    def decide(messages, tools):
        assert {'attention_list', 'attention_update', 'attention_end'} <= {tool.name for tool in tools}
        references = json.loads(messages[-2].content.split('\n', 1)[1])
        receipts = next((row['results'] for row in references if row.get('kind') == 'execution_observations'), [])
        if not receipts:
            return LLMResponse('', (ToolCall('attention_list', {}),))
        item = receipts[0]['output']['items'][0]
        target = dict(id=item['id'], revision=item['revision'])
        if len(receipts) == 1:
            return LLMResponse('', (ToolCall('attention_update', dict(**target, due_at=due,
                goal='跟进面试结果', reason='面试已经结束')),))
        if len(receipts) == 2:
            return LLMResponse('', (ToolCall('attention_end', target), ToolCall('attention_end', {})))
        return LLMResponse('已改期。')

    model.fn = decide
    task = app.submit('面试结束，改为三小时后跟进结果', conversation_id=conversation['id'],
                      expected_context_epoch=conversation['context_epoch'])
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    results = [step.result for step in app.journal.attempts(task.id)]
    assert [r.success for r in results] == [True, True, False, False]
    assert '版本' in results[2].error and 'attention_list' in results[3].error
    row = attention_task(app, identity)
    assert row['due_at'] == due and row['goal'] == '跟进面试结果' and row['basis'] == '面试已经结束'
    decisions = iter([LLMResponse('', (ToolCall('attention_end',
        dict(id=identity, revision=results[1].output['revision'])),)), LLMResponse('已停止。')])
    model.fn = lambda messages, tools: next(decisions)
    user_turn(app, conversation)
    assert attention_task(app, identity)['status'] == 'ended'


def test_attention_learning_ends_or_reschedules_only_matching_one_offs(setup):
    app, model, _, clock, _ = setup
    source, conversation = user_turn(app)
    first, second = offer(app, source, 'a'), offer(app, source, 'b')
    due = (clock() + timedelta(hours=2)).isoformat()
    period = app.proactive.schedule(source.id, '研究主题', '每周跟进', due, repeat_hours=168)
    other, _ = user_turn(app, app.conversation_create('另一会话', 'other'))
    unrelated = offer(app, other, 'unrelated')
    before = len(model.feedback)
    model.feedback_fn = lambda data: dict(attention_changes=[
        dict(id=first, action='end', sources=['user']),
        dict(id=second, action='reschedule', due_at=due, sources=['user'])])
    task = app.submit('第一件已经解决，第二件两小时后再说。', conversation_id=conversation['id'],
                      expected_context_epoch=conversation['context_epoch'])
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    assert len(model.feedback) == before + 1
    assert {row['id'] for row in model.feedback[-1]['pending_attention']} == {first, second}
    assert attention_task(app, first)['status'] == 'ended'
    assert attention_task(app, second)['due_at'] == due
    assert attention_task(app, period)['repeat_hours'] == 168
    assert attention_task(app, unrelated)['status'] == 'pending'


def test_periodic_change_needs_current_user_words_and_keeps_source(setup):
    from deskpal.proactive import management
    app, model, _, clock, _ = setup
    source, project = user_turn(app)
    due = (clock() + timedelta(days=1)).isoformat()
    identity = app.proactive.schedule(source.id, 'AI Research', '每周跟进', due, repeat_hours=168)
    offer(app, source, 'unrelated')
    original = attention_task(app, identity)
    item, = management.active(app.proactive, query='research')['items']
    request = '把研究跟进改为每天一次'
    target = dict(id=identity, revision=item['revision'])
    decisions = iter([LLMResponse('', (ToolCall('attention_end', dict(**target, user_quote='停止研究')),
                                       ToolCall('attention_update', dict(**target, repeat_hours=24, user_quote=request)))),
                      LLMResponse('已调整。')])
    model.fn = lambda messages, tools: next(decisions)
    task = app.submit(request, conversation_id=project['id'], expected_context_epoch=project['context_epoch'])
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    rejected, updated = app.journal.attempts(task.id)
    assert not rejected.result.success and 'user_quote' in rejected.result.error
    assert updated.result.success and updated.result.output['repeat_hours'] == 24
    assert attention_task(app, identity) == {**original, 'repeat_hours': 24}


def test_proactive_end_current_protects_recurring_and_free_opportunity(setup):
    app, model, _, clock, _ = setup
    source, _ = user_turn(app)
    enable(app)
    app.proactive.method('reflection', False)
    once = offer(app, source)
    period = app.proactive.schedule(source.id, '研究主题', '每周跟进',
                                    (clock() + timedelta(hours=1)).isoformat(), repeat_hours=168)
    def attempt_end():
        decisions = iter([LLMResponse('', (ToolCall('attention_end', {}),)),
                          LLMResponse('{"action":"quiet","reply":""}')])
        model.fn = lambda messages, tools: next(decisions)
    for identity, expected in [(once, True), (period, False)]:
        attempt_end()
        app.proactive.poll()
        current = attention_task(app, identity)['task_id']
        assert app.wait(current, 10).status == TaskStatus.COMPLETED
        assert app.journal.attempts(current)[0].result.success is expected
        app.proactive.poll()
        clock.advance(3600)
    assert attention_task(app, once)['status'] == 'ended'
    assert attention_task(app, period)['status'] == 'pending'
    attempt_end()
    free = app.submit_proactive('自由思考', '没有绑定的关注', 'test-free-end')
    assert app.wait(free.id, 10).status == TaskStatus.COMPLETED
    assert not app.journal.attempts(free.id)[0].result.success


def test_background_review_can_close_attention_while_adopting_its_source(setup):
    from deskpal.memory.contracts import MemorySource, MemoryDraft, MemoryStatus
    app, model, _, clock, _ = setup
    item = app.learning.repository.ingest(MemorySource('面试已经结束'), MemoryDraft('面试结束', '面试已经结束'),
                                          idempotency_key='review-end')
    clock.advance(1)
    refs = [dict(kind='memory', id=item.id, revision=item.revision)]
    identity = app.proactive.offer(key='review-end', method='review', goal='问问面试', basis='之前在准备', refs=refs)
    model.feedback_fn = lambda data: dict(
        reviews=[dict(id=item.id, decision='adopt', reason='用户已明确说明')],
        attention_changes=[dict(id=identity, action='end', sources=[data['understandings'][0]['original_source_key']])])
    app.proactive.freeze_review('review-and-end', refs)
    app.learning.run_review('review-and-end')
    assert len(model.feedback) == 1 and not model.requests
    assert app.learning.repository.get(item.id).status == MemoryStatus.ACCEPTED
    assert attention_task(app, identity)['status'] == 'ended'


def test_user_edit_wins_over_old_learning_snapshot(setup):
    from deskpal.proactive import management
    app, model, _, clock, _ = setup
    source, conversation = user_turn(app)
    identity = offer(app, source)
    due = (clock() + timedelta(days=1)).isoformat()

    def review(data):
        active = management.active(app.proactive)['items'][0]
        management.change(app.proactive, source.id, user=True, end=False, id=identity,
                          revision=active['revision'], due_at=due)
        return dict(attention_changes=[dict(id=identity, action='end', sources=['user'])])

    model.feedback_fn = review
    task, _ = user_turn(app, conversation)
    assert app.learning.store.job('turn:' + task.id)['status'] == 'completed'
    assert attention_task(app, identity)['status'] == 'pending'
    assert attention_task(app, identity)['due_at'] == due
    with app.store.read_connection() as db:
        assert db.execute("SELECT 1 FROM audit_outbox WHERE event='attention_change_skipped' AND task_id=?",
                          (task.id,)).fetchone()


def test_recurring_followup_survives_downtime_quiet_and_explicit_stop(setup):
    app, model, _, clock, config = setup
    project = app.conversation_create('研究专栏', 'research-project')
    enable(app)
    app.proactive.method('reflection', False)
    due = clock() + timedelta(hours=24)
    decisions = iter([LLMResponse('', (ToolCall('attention_schedule', dict(goal='核对新研究', reason='每隔一天检查',
        due_at=due.isoformat(), mode='chat', repeat_hours=24)),)), LLMResponse('已安排周期跟进。')])
    model.fn = lambda messages, tools: next(decisions)
    source, _ = user_turn(app, project)
    receipt = app.journal.attempts(source.id)[0].result
    assert receipt.success and receipt.output['repeat_hours'] == 24
    identity = receipt.output['id']
    assert app.close(timeout=10)
    clock.advance(4 * 86400)
    with create_application(config) as reopened:
        enable(reopened)
        reopened.proactive.clock = clock
        model.fn = lambda messages, tools: LLMResponse('{"action":"quiet","reply":""}')
        before = len(model.requests)
        reopened.proactive.poll()
        first = attention_task(reopened, identity)['task_id']
        assert first and reopened.wait(first, 10).status == TaskStatus.COMPLETED
        assert reopened._humanization.turn(first)['conversation_id'] == project['id']
        reopened.proactive.poll()
        next_run = attention_task(reopened, identity)
        assert next_run['status'] == 'pending' and next_run['attempts'] == 0
        assert datetime.fromisoformat(next_run['due_at']) == clock() + timedelta(days=1)
        assert len(model.requests) == before + 1  # 重启后补一次，跳过重复的积压轮次。
        clock.advance(86400)
        reopened.proactive.poll()
        second = attention_task(reopened, identity)['task_id']
        assert second != first and reopened.wait(second, 10).status == TaskStatus.COMPLETED
        reopened.proactive.poll()
        reopened.proactive.end_attention(identity, 'pending', 'end-research')
        clock.advance(86400)
        reopened.proactive.poll()
        assert attention_task(reopened, identity)['status'] == 'ended'
        assert len(model.requests) == before + 2


def test_followup_interrupted_by_shutdown_retries_on_reopen(setup):
    app, model, _, clock, config = setup
    source, _ = user_turn(app)
    enable(app)
    identity = offer(app, source)
    entered, release = Event(), Event()

    def blocked(messages, tools):
        entered.set()
        assert release.wait(10)
        return LLMResponse('即将关闭的回复')

    model.fn = blocked
    app.proactive.poll()
    first = attention_task(app, identity)['task_id']
    try:
        assert entered.wait(5)
        app.begin_shutdown()
    finally:
        release.set()
    assert app.close(timeout=10)
    model.fn = lambda messages, tools: LLMResponse('重启后完成复查。')
    with create_application(config) as reopened:
        enable(reopened)
        reopened.proactive.clock = clock
        reopened.proactive.poll()
        assert attention_task(reopened, identity)['status'] == 'pending'
        clock.advance(901)
        reopened.proactive.poll()
        retried = attention_task(reopened, identity)['task_id']
        assert retried != first and reopened.wait(retried, 10).status == TaskStatus.COMPLETED


@pytest.mark.parametrize('writes_file', [False, True])
def test_planning_format_failure_retries_read_only_work_but_does_not_replay_write(setup, writes_file):
    app, model, _, clock, _ = setup
    source, _ = user_turn(app)
    enable(app)
    app.proactive.method('reflection', False)
    app.set_workspace_edit(True, 0)
    due = clock() + timedelta(minutes=15)
    identity = app.proactive.schedule(source.id, '检查研究文件', '重复跟进', due.isoformat(), repeat_hours=24)
    original = model.chat
    call = ToolCall('write_text', {'path': 'index.txt', 'text': 'saved', 'overwrite': True}) if writes_file else ToolCall('time', {})
    planning_count = 0

    def malformed(messages, *, tools=()):
        nonlocal planning_count
        if messages[0].content.startswith('[PLANNING]'):
            planning_count += 1
            return LLMResponse('', (call,)) if planning_count == 1 else LLMResponse('{')
        return original(messages, tools=tools)

    model.chat = malformed
    clock.advance(900)
    app.proactive.poll()
    first = attention_task(app, identity)['task_id']
    assert first and app.wait(first, 10).status == TaskStatus.FAILED
    assert app.tasks.get(first).result['failure_code'] == 'planning_output_invalid'
    assert app.journal.attempts(first)[0].result.success
    app.proactive.poll()
    next_run = attention_task(app, identity)
    assert next_run['status'] == 'pending'
    delay = timedelta(days=1) if writes_file else timedelta(minutes=15)
    assert datetime.fromisoformat(next_run['due_at']) == clock() + delay
    assert next_run['attempts'] == (0 if writes_file else 1)
    if writes_file:
        assert (app.core.workspace_dir / 'index.txt').read_text(encoding='utf-8') == 'saved'
        recent = DesktopFacade(app).execute('proactive_activity', {'tab': 'recent', 'category': 'chat'})
        failed = next(item for item in recent['items'] if item['task_id'] == first)
        assert failed['status'] == 'failed' and '格式' in failed['failure_reason']
    else:
        model.chat = original
        clock.advance(900)
        app.proactive.poll()
        retried = attention_task(app, identity)['task_id']
        assert retried != first and app.wait(retried, 10).status == TaskStatus.COMPLETED


def test_transient_proactive_failure_retries_but_configuration_failure_does_not(setup):
    from deskpal.llm.errors import RetryableLLMError, LLMError
    app, model, _, clock, _ = setup
    task, _ = user_turn(app)
    enable(app)
    identity = offer(app, task)
    def failed(messages, tools):
        raise RetryableLLMError('temporary synthetic')
    model.fn = failed
    for index in range(3):
        app.proactive.poll()
        active = attention_task(app, identity)['task_id']
        assert app.wait(active, 10).status == TaskStatus.FAILED
        app.proactive.poll()
        clock.advance(901)
    assert attention_task(app, identity)['attempts']==3
    assert attention_task(app, identity)['status']=='done'
    second = offer(app, task, 'config-fail')
    def bad_config(messages, tools):
        raise LLMError('configuration synthetic')
    model.fn = bad_config
    app.proactive.poll()
    active = attention_task(app, second)['task_id']
    assert app.wait(active, 10).status == TaskStatus.FAILED
    app.proactive.poll()
    assert attention_task(app, second)['attempts']==1
    assert attention_task(app, second)['status']=='done'


def test_reminders_still_fulfil_without_model_and_pause_does_not_replay(tmp_path):
    from deskpal.application.reminders import ReminderInbox
    from deskpal.proactive.policy import NotificationPolicy
    from deskpal.scheduling import SchedulingService
    class ScheduleClock:
        def __init__(self):
            self.wall = datetime.now(timezone.utc)
            self.elapsed = 0.0
        def now(self): return self.wall
        def monotonic(self): return self.elapsed
        def advance(self, seconds):
            self.wall += timedelta(seconds=seconds)
            self.elapsed += seconds
    clock = ScheduleClock()
    store = WorkflowStore(tmp_path/'workflow.sqlite3')
    scheduling = SchedulingService(tmp_path/'scheduling.sqlite3', clock=clock)
    policy = NotificationPolicy(store, clock=clock.now, quiet_start='00:00', quiet_end='00:00')
    inbox = ReminderInbox(store, scheduling, now=clock.now, policy=policy)
    try:
        policy.set('chat', True, None, 'mute-chat')
        timer = scheduling.create_timer(1, label='真实的合成提醒')
        clock.advance(1); scheduling.poll_due(); inbox.poll()
        first = inbox.feed()['items'][0]
        assert inbox.notification(first['id']) is not None
        policy.set('reminder', True, None, 'mute-reminder')
        second = scheduling.create_timer(1, label='暂停期间提醒')
        clock.advance(1); scheduling.poll_due(); inbox.poll()
        assert json.loads(scheduling.source_snapshot('timer', second.id).payload_json)['status'] == 'fired'
        assert all(inbox.notification(item['id']) is None for item in inbox.feed()['items'])
        policy.set('reminder', False, None, 'unmute')
        assert all(inbox.notification(item['id']) is None for item in inbox.feed()['items'])
        assert len(inbox.feed()['items'])==2
    finally:
        scheduling.close(); store.close()


def test_fallback_review_reuses_feedback_and_no_repeat_without_new_revision(setup):
    from deskpal.memory.contracts import MemorySource, MemoryDraft, ClaimType, MemoryStatus
    app, model, _, clock, _ = setup
    repo = app.learning.repository
    item = repo.ingest(MemorySource('用户说今天疲惫', id='source-review'),
        MemoryDraft('可能更想先被倾听', '用户说今天疲惫', claim_type=ClaimType.HYPOTHESIS,
            reason='只是暂时理解', uncertainty='不推广到所有时候',
            archive_after=clock()+timedelta(days=7)), idempotency_key='seed-review')
    def feedback(data):
        result = dict(memories=[], reviews=[], habits=[], emotion=None, summary=None)
        if data['understandings']:
            current = data['understandings'][0]
            key = current['original_source_key']
            result['reviews'] = [dict(id=current['id'], revision=current['revision'], decision='retain',
                target=None, temporal=False, content=current['content'], quote=data['catalog'][key]['content'],
                destination='facts', claim_type='hypothesis', reason='复查后仍不确定，继续保留原理解',
                uncertainty='需要后续交流才能判断', sources=[key], review_after=(app.proactive.clock() + timedelta(days=1)).isoformat(), valid_from=None, valid_to=None)]
        return result
    model.feedback_fn = feedback
    enable(app)
    app.proactive.method('fallback', True)
    app.proactive.poll()
    until(lambda: bool(app.learning.store.records(20)))
    assert repo.get(item.id).status == MemoryStatus.CANDIDATE
    assert repo.get(item.id).revision == item.revision + 1
    assert any('复查后仍不确定' in row['reason'] for row in app.learning.store.records(20))
    assert not app.conversation_timeline(app.conversation_ensure_default()['id'])['items']
    previous = len(model.feedback)
    app.proactive.poll()
    app.proactive.poll()
    assert len(model.feedback)==previous


def test_real_event_source_reuses_proposal_reception_and_deduplicates(setup):
    app, model, _, clock, _ = setup
    # 显式目标就是原有事件来源，无须旧人工审核才能走到Core。
    goal = app.goals.create('准备面试', '核对准备进展', use_policy='cloud_allowed')
    proposal = app.proposals.create(goal.id, rule_id='synthetic-rule', root_source_key='event-source',
        kind='deadline', due_at=clock().isoformat(), reason='目标截止前核对准备进展')
    enable(app)
    app.proactive.method('event', True)
    app.rules._clock = clock
    model.fn = lambda messages, tools: LLMResponse('{"action":"quiet","reply":""}')
    app.proactive.poll()
    with app.store.read_connection() as db:
        row = db.execute("SELECT * FROM attention WHERE method='event'", ()).fetchone()
    assert row is not None
    assert app.wait(row['task_id'], 10).status == TaskStatus.COMPLETED
    app.proactive.poll()
    with app.store.read_connection() as db:
        assert db.execute("SELECT COUNT(*) FROM attention WHERE method='event'").fetchone()[0]==1


def test_chat_notification_control_is_real_management_tool(setup):
    app, model, _, _, _ = setup
    count = [0]
    def decide(messages, tools):
        count[0]+=1
        return LLMResponse('', (ToolCall('notification_control', {'kind':'chat','paused':True}),)) if count[0]==1 else LLMResponse('已暂停主动聊天，提醒照常。')
    model.fn = decide
    result = app.run('今天先别主动找我')
    assert result.status == TaskStatus.COMPLETED
    assert not app.notification_policy.allowed('chat')
    assert app.notification_policy.allowed('reminder')
    assert app.journal.attempts(result.task_id)[0].result.success


def test_pause_queued_task_before_first_model(setup):
    app, model, probe, _, _ = setup
    count = [0]
    def decide(messages, tools):
        count[0]+=1
        return LLMResponse('', (ToolCall('probe', {'value':'first'}),)) if count[0]==1 else LLMResponse('完成')
    model.fn=decide
    probe.block=True
    first=app.submit('先处理前一项')
    try:
        assert probe.entered.wait(5)
        queued=app.submit('排队项')
        app.pause_task(queued.id, 'pause-before-model')
    finally:
        probe.release.set()
    assert app.wait(first.id, 10).status==TaskStatus.COMPLETED
    assert app.wait(queued.id, 10).status==TaskStatus.PAUSED
    assert count[0]==2
    app.continue_task(queued.id, 'continue-first-model')
    assert app.wait(queued.id, 10).status==TaskStatus.COMPLETED
    assert count[0]==3


def test_pause_during_final_answer_does_not_claim_already_paused(setup):
    app, model, _, _, _=setup
    entered, release=Event(), Event()
    def decide(messages, tools):
        entered.set()
        assert release.wait(10)
        return LLMResponse('直接完成的回复')
    model.fn=decide
    task=app.submit('普通聊天')
    try:
        assert entered.wait(5)
        assert app.pause_task(task.id, 'pause-no-next-round').status==TaskStatus.PLANNING
    finally:
        release.set()
    assert app.wait(task.id, 10).status==TaskStatus.COMPLETED
    assert app.tasks.get(task.id).status!=TaskStatus.PAUSED


def test_attention_page_readable_and_manual_approval_retired(setup):
    app, _, _, _, _=setup
    source,_=user_turn(app)
    enable(app)
    identity=offer(app, source)
    page=DesktopFacade(app).execute('attentions', {'limit':20})
    assert page['items'][0]['id']==identity
    assert page['items'][0]['title']
    assert 'refs' not in page['items'][0]
    assert app.proposal_summary()==()


def test_pause_clarification_preserves_question(setup):
    app, model, _, _, _=setup
    model.fn=lambda messages, tools: LLMResponse('{"action":"clarify","reply":"我想先确认一下：要处理哪一项？"}')
    task=app.submit('处理这个')
    first = app.wait(task.id, 10)
    assert first.status==TaskStatus.AWAITING_INPUT
    assert first.response == '我想先确认一下：要处理哪一项？'
    app.pause_task(task.id, 'pause-question')
    assert app.continue_task(task.id, 'continue-question').status==TaskStatus.AWAITING_INPUT
    assert app.wait(task.id, 10).response==first.response
    assert len(model.requests)==1


def test_internal_trigger_register_and_remove_only_its_pending_attention(setup):
    app, _, _, _, _=setup
    task,_=user_turn(app)
    enable(app)
    calls=[]
    app.proactive.register_trigger('synthetic_event', lambda: calls.append('checked'))
    source=app._humanization.turn(task.id)
    identity=app.proactive.offer(key='registered-event',method='synthetic_event',goal='检查真实事项',basis='真实来源，回应后停止关注',
        refs=[dict(kind='dialogue_turn',id=task.id+':user',revision=source['sequence'])])
    app.proactive.unregister_trigger('synthetic_event')
    app.proactive.poll()
    assert calls==[]
    assert attention_task(app,identity)['status']=='cancelled'
    assert app.tasks.get(task.id).status==TaskStatus.COMPLETED


def test_related_event_opportunities_merge_before_model_check(setup):
    app, _, _, clock, _=setup
    goal=app.goals.create('面试准备','核对准备进展',use_policy='cloud_allowed')
    for index in range(2):
        app.proposals.create(goal.id,rule_id='event-'+str(index),root_source_key='source-'+str(index),
            kind='deadline',due_at=clock().isoformat(),reason='准备事项'+str(index))
    enable(app)
    app.proactive.method('event',True)
    app.proactive.collect()
    app.proactive.collect()
    with app.store.read_connection() as db:
        rows=db.execute("SELECT * FROM attention WHERE method='event'").fetchall()
    assert len(rows)==1
    assert len(json.loads(rows[0]['refs']))==2
    assert rows[0]['task_id'] is None


def test_paused_authorization_reconsiders_amendment_before_any_write(setup):
    app, model, _, _, _=setup
    count=[0]
    def decide(messages,tools):
        count[0]+=1
        if count[0]==1:
            return LLMResponse('',(ToolCall('write_text',{'path':'old.txt','text':'old'}),))
        if count[0]==2:
            assert '改写到new.txt' in '\n'.join(m.content for m in messages)
            return LLMResponse('',(ToolCall('write_text',{'path':'new.txt','text':'new'}),))
        return LLMResponse('已写入新文件')
    model.fn=decide
    task=app.submit('写文件')
    assert app.wait(task.id,10).status==TaskStatus.WAITING
    original=app.journal.get_plan(task.id).canonical_json
    app.pause_task(task.id,'pause-old-plan')
    app.append_requirement(task.id,'改写到new.txt，不要写旧文件','change-destination')
    app.continue_task(task.id,'continue-new-plan')
    assert app.wait(task.id,10).status==TaskStatus.WAITING
    review=app.task_review(task.id)
    assert review['steps'][0]['arguments']['path']=='new.txt'
    assert not app.journal.attempts(task.id)
    with app.store.read_connection() as db:
        assert db.execute('SELECT canonical_json FROM immutableplan WHERE task_id=?',(task.id,)).fetchone()[0]==original
    app.enqueue_confirmation(task.id,authorized_tools=['write_text'],plan_hash=review['plan_hash'],expected_revision=review['task_revision'],command_id='approve-new')
    assert app.wait(task.id,10).status==TaskStatus.COMPLETED
    assert not (app.config.sandbox.workspace_dir/'old.txt').exists()
    assert (app.config.sandbox.workspace_dir/'new.txt').read_text(encoding='utf-8')=='new'
    assert len(app.journal.attempts(task.id))==1
    assert app.learning.store.job('turn:'+task.id)['status']=='completed'
    assert app.learning.store.job('turn:'+task.id)['conversation_id']=='single:'+task.id


def test_user_submission_waits_for_active_internal_review_without_preemption(setup):
    from deskpal.memory.contracts import MemorySource,MemoryDraft
    app,model,_,_,_=setup
    app.learning.repository.ingest(MemorySource('真实的整理依据'),MemoryDraft('待整理理解','真实的整理依据'),idempotency_key='review-source')
    enable(app);app.proactive.method('fallback',True)
    entered,release=Event(),Event()
    def review(data):
        if 'user' not in data['catalog']:
            entered.set()
            assert release.wait(10)
        return dict(memories=[],reviews=[],habits=[],emotion=None,summary=None)
    model.feedback_fn=review
    app.proactive.poll()
    try:
        assert entered.wait(5)
        task=app.submit('整理期间的新聊天')
        assert app.tasks.get(task.id).status==TaskStatus.CREATED
        assert app._dispatcher.diagnostics()['internal_active']
        assert not model.requests
    finally:
        release.set()
    assert app.wait(task.id,10).status==TaskStatus.COMPLETED


def test_reflection_quiet_defers_learning_until_explicit_silent_review(setup):
    from deskpal.proactive.reflection import read
    app, model, _, clock, _ = setup
    app.notification_policy.set('chat', True, None, 'pause-chat-for-thinking')
    decisions = iter([
        LLMResponse('', (ToolCall('reflection_record', dict(topic='自己的形象', content='我喜欢简洁而有辨识度的形象。', reason='来自自己的审美探索'), 'thought'),)),
        LLMResponse('{"action":"quiet","reply":""}'),
    ])
    model.fn = lambda messages, tools: next(decisions)
    def learn(data):
        key, row = next((key, row) for key, row in data['catalog'].items() if row['origin'] == 'character_reflection')
        assert row['speaker_kind'] == 'character' and 'user' not in data['catalog']
        assert not any(x['origin'] == 'tool_result' for x in data['catalog'].values())
        return dict(memories=[dict(content=row['content'], quote=row['content'], sources=[key],
            destination='facts', claim_type='hypothesis', reason='角色自身的兴趣', subject=row['speaker_id'],
            review_after=(clock() + timedelta(days=1)).isoformat(), archive_after=(clock() + timedelta(days=7)).isoformat())],
            followups=[dict(goal='继续探索形象', reason='还有可探索的方向', mode='reflection',
                due_at=(clock() + timedelta(hours=2)).isoformat(), sources=[key])])
    model.feedback_fn = learn
    task = app.submit_proactive('探索自己的形象', '合成自主思考机会', 'think-quiet')
    result = app.wait(task.id, 10)
    assert result.status == TaskStatus.COMPLETED and not result.response
    assert read(app, task.id)['content'] == '我喜欢简洁而有辨识度的形象。'
    assert not model.feedback and not app.memory.list_items()
    assert app.learning.store.job('turn:' + task.id) is None
    app.proactive.freeze_review('organize-own-thought', [], materials=app.learning.materials.select())
    app.learning.run_review('organize-own-thought')
    item, = app.memory.list_items()
    assert item.source.origin == 'character_reflection' and item.draft.subject.startswith('character:')
    assert item.draft.subject == item.source.speaker_id
    assert app.learning.store.job('review:organize-own-thought')['status'] == 'completed'
    assert not app.conversation_timeline(app.conversation_ensure_default()['id'])['items']
    followup, = app.proactive.page()['items']
    assert followup['method'] == 'reflection'
    model.feedback_fn = lambda data: dict(reviews=[dict(id=item.id, decision='adopt', reason='这是角色自己的兴趣，不是外部事实')])
    app.proactive.freeze_review('adopt-own-thought', [dict(kind='memory', id=item.id, revision=item.revision)])
    app.learning.run_review('adopt-own-thought')
    from deskpal.memory.contracts import MemoryStatus
    assert app.memory.repository.get(item.id).status == MemoryStatus.ACCEPTED
    with app.store.transaction() as db:
        db.execute("DELETE FROM context_snapshot WHERE task_id=? AND purpose='reflection'", (task.id,))
    with pytest.raises(WorkflowBlocked):
        app.learning._source_valid([dict(kind='reflection', id=task.id, revision=1)])
    with app.store.read_connection() as db:
        pending = dict(db.execute('SELECT * FROM attention WHERE id=?', (followup['id'],)).fetchone())
    assert not app.proactive.valid(pending)


def test_reflection_opportunity_persistent_budget_pause_and_no_catchup(setup):
    app, model, _, clock, _ = setup
    enable(app)
    app.notification_policy.set('chat', True, None, 'silent-thinking')
    model.fn = lambda messages, tools: LLMResponse('{"action":"quiet","reply":""}')
    app.proactive.poll()
    assert not model.requests
    for index in range(3):
        clock.advance(4 * 3600)
        app.proactive.poll()
        until(lambda: len(model.requests) == index + 1)
        until(lambda: not app._dispatcher.diagnostics()['active_task_id'])
    clock.advance(4 * 3600)
    app.proactive.poll()
    assert len(model.requests) == 3 and not app.memory.list_items()
    saved = app.proactive._meta('reflection_next')
    app.proactive.method('reflection', False)
    clock.advance(48 * 3600)
    app.proactive.poll()
    assert len(model.requests) == 3 and app.proactive._meta('reflection_next') == saved
    app.proactive.method('reflection', True)
    app.proactive.poll()
    until(lambda: len(model.requests) == 4)
    app.proactive.poll()
    assert len(model.requests) == 4  # 只做当前一次，不补做关闭期间的全部机会。


def test_reflection_followup_reenters_core_under_chat_pause(setup):
    app, model, _, clock, _ = setup
    enable(app)
    app.notification_policy.set('chat', True, None, 'no-chat')
    decisions = iter([
        LLMResponse('', (ToolCall('reflection_record', dict(topic='主题', content='还想继续研究自己的审美。', reason='尚未想清楚')),)),
        LLMResponse('{"action":"quiet","reply":""}'),
    ])
    model.fn = lambda messages, tools: next(decisions)
    task = app.submit_proactive('合成思考', '合成依据', 'reflection-parent')
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    identity = app.proactive.schedule(task.id, '继续探索审美', '需要进一步考虑',
        (clock() + timedelta(hours=2)).isoformat(), 'reflection')
    model.fn = lambda messages, tools: LLMResponse('{"action":"quiet","reply":""}')
    before = len(model.requests)
    clock.advance(2 * 3600)
    app.proactive.poll()
    until(lambda: len(model.requests) == before + 1)
    assert attention_task(app, identity)['task_id'] != task.id
    assert not app.notification_policy.allowed('chat')


def test_reflection_budget_survives_restart(setup):
    app, model, _, clock, config = setup
    enable(app)
    app.proactive._meta('reflection_runs', json.dumps([clock().isoformat()] * 3))
    app.proactive._meta('reflection_next', (clock() - timedelta(hours=1)).isoformat())
    assert app.close(timeout=10)
    with create_application(config) as reopened:
        reopened.proactive.clock = clock
        assert not reopened.proactive._think()
        assert not model.requests


def test_custom_reflection_frequency_and_scheduled_work_when_free_is_disabled(setup):
    app, model, _, clock, config = setup
    enable(app)
    facade = DesktopFacade(app)
    settings = dict(free_enabled=True, interval_hours=2, daily_limit=1)
    saved = facade.execute('reflection_settings_save', settings)
    assert {key: saved[key] for key in settings} == settings
    model.fn = lambda messages, tools: LLMResponse('{"action":"quiet","reply":""}')
    clock.advance(3600)
    assert not app.proactive._think()
    clock.advance(3600)
    assert app.proactive._think()
    until(lambda: len(model.requests) == 1 and not app._dispatcher.diagnostics()['active_task_id'])
    clock.advance(3 * 3600)
    assert not app.proactive._think()  # 频率满足，滚动次数仍不足。

    model.fn = lambda messages, tools: LLMResponse('这是实际回复。')
    source, _ = user_turn(app)
    due = clock() + timedelta(hours=2)
    identity = app.proactive.schedule(source.id, '继续思考原主题', '有待深入的理由', due.isoformat(), 'reflection')
    model.fn = lambda messages, tools: LLMResponse('{"action":"quiet","reply":""}')
    settings.update(free_enabled=False, daily_limit=2)
    facade.execute('reflection_settings_save', settings)
    assert app.close(timeout=10)
    with create_application(config) as reopened:
        reopened.proactive.clock = clock
        saved = DesktopFacade(reopened).execute('reflection_settings', {})
        assert {key: saved[key] for key in settings} == settings
        clock.advance(2 * 3600)
        assert reopened.proactive._think()
        assert attention_task(reopened, identity)['task_id'] != source.id
        clock.advance(25 * 3600)
        assert not reopened.proactive._think()


def test_reflection_cannot_be_submitted_by_user_or_on_finished_task(setup):
    from deskpal.proactive.reflection import record
    app, _, _, _, _ = setup
    task, _ = user_turn(app)
    with pytest.raises(WorkflowBlocked):
        record(app, task.id, '主题', '正文', '依据')
    task = app.submit_proactive('思考', '合成依据', 'done-thought')
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    with pytest.raises(WorkflowBlocked):
        record(app, task.id, '主题', '正文', '依据')


def test_reflection_alone_cannot_adopt_external_guess(setup):
    from deskpal.memory.contracts import MemorySource, MemoryDraft, ClaimType, MemoryError
    app, _, _, _, _ = setup
    source = MemorySource('他一定不喜欢复杂形象', origin='character_reflection',
        speaker_id='character:test', speaker_kind='character')
    draft = MemoryDraft(source.content, source.content, claim_type=ClaimType.HYPOTHESIS, subject='user')
    with pytest.raises(MemoryError):
        app.memory.repository.ingest(source, draft, accepted=True)
    with pytest.raises(MemoryError):
        app.memory.repository.ingest(source, replace(draft, claim_type=ClaimType.USER_REPORT))


def test_cycle_waits_for_verification_then_uses_original_slot(setup):
    app, model, _, clock, _ = setup
    user, _ = user_turn(app)
    enable(app)
    model.fn = lambda *_: LLMResponse('{"action":"quiet","reply":""}')
    identity = app.proactive.schedule(user.id, '每小时跟进', '用户委托', clock().isoformat(), repeat_hours=1)
    due = datetime.fromisoformat(attention_task(app, identity)['due_at'])
    clock.advance(4000)
    assert app.proactive._chat(clock())
    task = attention_task(app, identity)['task_id']
    assert app.wait(task, 10).status == TaskStatus.COMPLETED
    from deskpal.proactive.scheduler import settle_runs
    with app.store.transaction() as db:
        db.execute("UPDATE task SET status='Uncertain' WHERE id=?", (task,))
        settle_runs(app.proactive, db, clock())
        assert attention_task(app, identity)['status'] == 'blocked'
        app.store.record_event('uncertain_reviewed', task, {'verdict':'occurred'})
        clock.advance(7200)
        settle_runs(app.proactive, db, clock())
        row = attention_task(app, identity)
        assert row['status']=='pending' and not row['task_id']
        assert datetime.fromisoformat(row['due_at']) == due + (1 + (clock()-due)//timedelta(hours=1))*timedelta(hours=1)
        assert db.execute('SELECT outcome FROM attention_run WHERE task_id=?',(task,)).fetchone()[0]=='Uncertain'


def test_checkpoint_topic_and_original_conversation(setup):
    app, model, _, clock, config = setup
    enable(app)
    conv = app.conversation_ensure_default()
    decisions = iter([LLMResponse('',(ToolCall('topic_save',dict(title='读论文', origin='user', motivation='跟踪',
        user_quote='持续阅读', progress='第一篇', next_action='读第二篇', due_at=(clock()+timedelta(hours=4)).isoformat())),)),
        LLMResponse('',(ToolCall('work_checkpoint',dict(progress='已登记主题',remaining='整理第二篇')),)),
        LLMResponse('第一阶段已完成。')])
    model.fn = lambda *_: next(decisions)
    task = app.submit('持续阅读', conversation_id=conv['id'], expected_context_epoch=0)
    result = app.wait(task.id,10)
    assert result.status == TaskStatus.COMPLETED, result
    steps = app.journal.attempts(task.id)
    assert len(steps)==2 and all(a.result.success for a in steps), steps
    from deskpal.proactive import topics
    topic = topics.page(app)['items'][0]
    assert topic['next_review'] and topic['progress']=='第一篇'
    with pytest.raises(ValueError):
        topics.save(app,task.id,id=topic['id'],revision=9,progress='过时')
    topics.save(app,task.id,id=topic['id'],revision=1,status='paused',user_quote='持续阅读')
    assert topics.page(app, 'paused')['items'][0]['next_review'] is None
    identity = steps[1].result.output['id']
    clock.advance(3600)
    model.fn = lambda *_: LLMResponse('第二阶段完成。')
    assert app.proactive._chat(clock())
    followup = attention_task(app,identity)['task_id']
    assert app.wait(followup,10).status==TaskStatus.COMPLETED
    assert app._humanization.turn(followup)['conversation_id']==conv['id']
    assert '已登记主题' in str(model.requests[-1])
    assert app.close(10)
    with create_application(config) as restarted:
        assert topics.page(restarted, 'paused')['items'][0]['revision']==2


def test_proactive_yield_does_not_replay_read(setup):
    app, model, _, clock, _ = setup
    user, conv = user_turn(app)
    enable(app)
    identity = offer(app, user)
    entered, release = Event(), Event()
    order = []
    def decide(messages, tools):
        if not order:
            order.append('first')
            entered.set()
            assert release.wait(8)
            return LLMResponse('', (ToolCall('time', {}),))
        if '先回答' in messages[-1].content:
            order.append('user')
            return LLMResponse('回答用户。')
        order.append('continued')
        return LLMResponse('{"action":"quiet","reply":""}')
    model.fn = decide
    assert app.proactive._chat(clock())
    background = attention_task(app,identity)['task_id']
    try:
        assert entered.wait(6)
        foreground = app.submit('先回答', conversation_id=conv['id'], expected_context_epoch=0)
    finally:
        release.set()
    assert app.wait(foreground.id,10).status==TaskStatus.COMPLETED
    outcome = app.wait(background,10)
    assert outcome.status==TaskStatus.COMPLETED, outcome
    assert order==['first','user','continued']
    assert len(app.journal.attempts(background))==1


def test_files_page_search_and_receipt_in_same_task(setup):
    app, model, *_ = setup
    root = app.core.workspace_dir
    (root/'a.txt').write_text('甲'*9000+'目标',encoding='utf8')
    (root/'b.txt').write_text('乙',encoding='utf8')
    calls = iter([LLMResponse('',(ToolCall('read_text',dict(path='a.txt',additional_paths=['b.txt'])),)),
        LLMResponse('',(ToolCall('read_text',dict(path='a.txt',query='目标',offset=4000)),)),
        LLMResponse('',(ToolCall('tool_result_page',dict(call_id='round-0-step-0',limit=50)),)),
        LLMResponse('已找到。')])
    model.fn=lambda *_:next(calls)
    user,_ = user_turn(app)
    results=[s.result for s in app.journal.attempts(user.id)]
    assert len(results)==3 and all(item.success for item in results), results
    files=results[0].output['items']
    assert files[0]['output']['next_offset']==2000 and files[1]['output']['text']=='乙'
    assert results[1].output['match_offset']==9000 and results[2].output['next_offset']==50


def test_invalid_running_maintenance_cannot_starve_chat(setup):
    app, model, _, clock, _ = setup
    task, _ = user_turn(app)
    enable(app)
    key = app.proactive.offer(key='stale', method='maintenance', goal='核对', basis='旧来源',
        refs=[dict(kind='memory',id='missing', revision=1)])
    with app.store.transaction() as db:
        db.execute("UPDATE attention SET status='running' WHERE id=?", (key,))
    active=offer(app,task)
    app.proactive.poll()
    assert attention_task(app,key)['status']=='invalidated'
    app.proactive.poll()
    assert app.wait(attention_task(app,active)['task_id'],10).status == TaskStatus.COMPLETED


def test_free_reflection_only_receives_active_topics_and_stays_quiet(setup):
    from deskpal.proactive import topics
    app, model, _, clock, _ = setup
    user, conv = user_turn(app)
    enable(app)
    topics.save(app,user.id,title='星云变色',origin='character',motivation='好奇',question='颜色随什么变化')
    topics.save(app,user.id,title='暂停的音乐主题',origin='character',motivation='好奇',status='paused')
    before=len(app.conversation_timeline(conv['id'])['items'])
    app.proactive.poll()
    clock.advance(4*3600)
    model.fn=lambda *_: LLMResponse('{"action":"quiet","reply":""}')
    app.proactive.poll()
    until(lambda: len(model.requests)>=2)
    until(lambda: not app._dispatcher.diagnostics()['active_task_id'])
    assert '星云变色' in str(model.requests[-1])
    assert '暂停的音乐主题' not in str(model.requests[-1])
    assert len(app.conversation_timeline(conv['id'])['items'])==before


def test_cancelled_stage_never_dispatches_checkpoint(setup):
    app, model, _, clock, _ = setup
    user, _ = user_turn(app)
    enable(app)
    from deskpal.proactive.continuation import checkpoint
    identity=checkpoint(app,user.id,'已整理','继续查资料')['id']
    with app.store.transaction() as db:
        db.execute("UPDATE task SET status='Cancelled' WHERE id=?", (user.id,))
    clock.advance(1000)
    assert not app.proactive._chat(clock())
    assert attention_task(app,identity)['status']=='invalidated'
    assert len(model.requests)==1


def test_review_retry_yields_to_user_and_keeps_attempt_count(setup):
    from deskpal.memory.contracts import MemorySource, MemoryDraft
    app,model,_,_,_=setup
    app.learning.repository.ingest(MemorySource('依据'),MemoryDraft('待核对','依据'),idempotency_key='defer')
    enable(app)
    app.proactive.method('fallback',True)
    entered,release=Event(),Event()
    order=[]
    def feedback(data):
        if 'user' not in data['catalog']:
            order.append('review')
            if len(order)==1:
                entered.set()
                assert release.wait(8)
                return dict(memories='invalid')
        return {}
    def answer(messages,tools):
        order.append('user')
        return LLMResponse('{"action":"answer","reply":"收到。","organize_memory":false}')
    model.fn=answer
    model.feedback_fn=feedback
    app.proactive.poll()
    try:
        assert entered.wait(5)
        job='review:'+app.proactive._meta('pending_review')
        task=app.submit('复查时的用户消息')
    finally:
        release.set()
    assert app.wait(task.id,10).status==TaskStatus.COMPLETED
    until(lambda: app.learning.store.job(job)['status']=='completed')
    assert app.learning.store.job(job)['attempts']==2
    assert order==['review','user','review']
