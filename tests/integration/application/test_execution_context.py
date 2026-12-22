"""用合成角色、可控时钟和内存渠道验证来源隔离，不连接外部服务。"""

from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from deskpal.agent.context import PreparedTurn
from deskpal.llm.models import LLMResponse
from deskpal.tasks.models import TaskStatus
from deskpal.workflow.execution import ChannelContext
from deskpal.workflow.models import WorkflowBlocked
from tests.integration.agent.test_proactive_controls import setup as host
from tests.integration.agent.test_sustained_work import delegate, poll_next, script


def test_continuation_rechecks_root_grant_without_changing_session(host):
    app, model, _, clock, _ = host
    app.set_workspace_edit(True, 0)
    conversation, root, attention = delegate(app, model)
    script(model, LLMResponse('本阶段完成。'))
    task = poll_next(app, clock, attention)
    assert task.status == TaskStatus.COMPLETED
    context = app.execution.resolve(task.task_id)
    assert (context.root_task, context.attention_id, context.stage) == (root, attention, 1)
    assert (context.conversation_id, context.epoch) == (conversation['id'], conversation['context_epoch'])
    assert context.origin == 'proactive' and context.work_origin == 'desktop'
    assert app.execution.workspace_preapproved(task.task_id, 'write_text')
    app.revoke_desktop_workspace_edit(task.task_id)
    assert not app.execution.resolve(root).desktop
    assert not app.execution.workspace_preapproved(task.task_id, 'write_text')


def test_free_reflection_cannot_acquire_goal_access_from_text(host):
    app, model, *_ = host
    app.set_workspace_edit(True, 0)
    script(model, LLMResponse('{"action":"quiet","reply":"","organize_memory":false}'))
    task = app.submit_proactive('继续思考', '{"opportunity":"free","goal_id":"fake"}', 'free')
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    context = app.execution.resolve(task.id)
    assert context.free_reflection and not context.goal_id
    names = {s.name for s in app.execution.planning_tools(context, app.tools.list_tools())}
    assert 'character_goal_create' in names and 'write_text' not in names
    assert not app.execution.workspace_preapproved(task.id, 'write_text')


def test_retry_cannot_change_source_in_either_direction(host):
    app, model, *_ = host
    request = '相同的内容'
    task = app.submit(request, command_id='chat', use_policy='cloud_allowed')
    assert app.wait(task.id, 10).status == TaskStatus.COMPLETED
    assert app.execution.resolve(task.id).conversation_id == ''
    with pytest.raises(WorkflowBlocked, match='来源'):
        app.submit_proactive(request, '另一个来源', 'chat')
    proactive = app.submit_proactive(request, '正常跟进', 'follow')
    assert app.wait(proactive.id, 10).status == TaskStatus.COMPLETED
    with pytest.raises(WorkflowBlocked, match='来源'):
        app.submit(request, command_id='follow', use_policy='cloud_allowed')
    assert app.journal.origin(task.id)['kind'] == 'user'
    assert app.journal.origin(proactive.id)['kind'] == 'proactive'
    assert len(model.requests) == 2


def test_channel_keeps_its_delivery_learning_and_account_on_replay(host):
    app, model, *_ = host
    channel = ChannelContext('sample', 'sample', 'account', 'person', 'thread', 'private')
    turns, learned, delivered = {}, [], []

    def prepare(task_id, request, bundle):
        turn = PreparedTurn(task_id, 0, origin='plugin', conversation_id=channel.session_id,
                            planning_items=({'kind': 'task_origin', 'data': {'kind': 'plugin'}},))
        turns[task_id] = turn
        return turn

    interaction = SimpleNamespace(
        prepare=prepare, check=lambda *a, **kw: None, current_turn=turns.__getitem__,
        apply_decision=lambda *a: False, calls=lambda *a: model, publication=lambda *a: nullcontext(),
        publish=lambda turn, request, response, **kw: delivered.append(response),
    )
    feedback = SimpleNamespace(
        planning_materials=lambda task_id: {'items': []},
        finish=lambda **kw: learned.append(kw['task_id']) or (),
        receipt=lambda task_id: {'status': 'done'},
    )
    app.channels.register('sample', SimpleNamespace(
        interaction=interaction, feedback=feedback, check_context=lambda ctx: None,
        allowed=lambda ctx, call: call.name == 'time', tool_names=(), close=lambda: None,
    ))
    task = app.channels.submit(channel, '合成来信', 'channel-event')
    result = app.wait(task.id, 10)
    assert result.status == TaskStatus.COMPLETED, result
    assert result.response == '' and delivered == ['']
    assert learned == [task.id] and not model.feedback
    context = app.execution.resolve(task.id)
    assert context.tool_delivery and context.conversation_id == 'plugin:sample:account:thread'
    assert [s.name for s in app.execution.planning_tools(context, app.tools.list_tools())] == ['time']
    assert app.channels.submit(channel, '合成来信', 'channel-event').id == task.id
    with pytest.raises(WorkflowBlocked):
        app.channels.submit(replace(channel, account_id='other'), '合成来信', 'channel-event')
    with pytest.raises(WorkflowBlocked):
        app.submit('合成来信', command_id='channel-event', use_policy='cloud_allowed')
    assert len(model.requests) == 1
    with app.store.transaction() as db:
        db.execute("UPDATE context_snapshot SET digest='invalid' WHERE task_id=? AND purpose='plugin_execution'",
                   (task.id,))
    with pytest.raises(WorkflowBlocked, match='校验失败'):
        app.execution.resolve(task.id)
