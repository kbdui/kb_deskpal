"""真实工作流、临时档案、脚本模型。"""

from datetime import timedelta

import pytest

from deskpal.application import create_application
from deskpal.application.desktop import DesktopFacade
from deskpal.llm.models import LLMResponse
from deskpal.proactive import pursuits
from deskpal.proactive.management import AttentionConflict
from deskpal.proactive.presentation import activity_page
from deskpal.tasks.models import TaskStatus
from tests.integration.agent.test_proactive_controls import setup as host, enable, user_turn, until
from tests.integration.agent.test_sustained_work import call, script


QUIET = LLMResponse('{"action":"quiet","reply":"","organize_memory":false}')
CREATE = call(
    'character_goal_create',
    title='短篇小说',
    motivation='尝试对话叙事',
    success_criteria='完成一份初稿',
    next_action='设计人物',
)


def new_goal(app, model):
    enable(app)
    app.notification_policy.set('chat', True, None, 'pause-chat')
    script(model, CREATE, LLMResponse('想尝试一下创作。'))
    task, _ = user_turn(app)
    result = app.journal.attempts(task.id)[0].result
    assert result.success, result
    return result.output['id']


def scheduled(app, clock, seconds):
    clock.advance(seconds)
    app.proactive.poll()
    with app.store.read_connection() as db:
        task = db.execute(
            """SELECT a.task_id FROM attention a JOIN character_goal_step s ON s.attention_id=a.id
            WHERE a.status='running'"""
        ).fetchone()
    assert task, activity_page(app, tab='pursuits')
    result = app.wait(task[0], 10)
    assert result.status == TaskStatus.COMPLETED, result
    return [a.result for a in app.journal.attempts(task[0])]


def test_free_thought_creates_goal_without_user_and_no_chat(host):
    app, model, _, clock, _ = host
    enable(app)
    app.proactive.poll()
    clock.advance(14401)
    script(model, CREATE, QUIET)
    app.proactive.poll()
    until(lambda: len(model.requests) >= 2)
    until(lambda: not app._dispatcher.diagnostics()['active_task_id'])
    (row,) = activity_page(app, tab='pursuits')['items']
    assert row['status'] == 'active' and row['due_at'] and not model.feedback
    assert not app.conversation_timeline(app.conversation_ensure_default()['id'])['items']


def test_restart_muted_checkpoint_and_self_evaluation(host):
    app, model, _, clock, config = host
    identity = new_goal(app, model)
    app.set_workspace_edit(True, 0)
    assert app.close(10)
    with create_application(config) as app:
        app.proactive.clock = clock
        enable(app)
        path = pursuits.directory(identity) + 'scene.txt'
        script(
            model,
            call('write_text', path='outside.txt', text='不应写入'),
            call('write_text', path=path, text='第一幕'),
            call('work_checkpoint', progress='已写第一幕', remaining='检查初稿'),
            QUIET,
        )
        denied, written, stage = scheduled(app, clock, 86401)
        assert not denied.success and written.success and stage.success, (denied, written, stage)
        assert not (app.core.workspace_dir / 'outside.txt').exists()
        assert (app.core.workspace_dir / path).read_text('utf8') == '第一幕'
        assert '尝试对话叙事' in str(model.requests[-1])

        def learn(data):
            row = data['catalog']['reflection']
            return dict(
                memories=[
                    dict(
                        content=row['content'],
                        quote=row['content'],
                        sources=['reflection'],
                        destination='facts',
                        claim_type='hypothesis',
                        subject=row['speaker_id'],
                        reason='从实际尝试中发现偏好',
                        review_after=(clock() + timedelta(days=1)).isoformat(),
                        archive_after=(clock() + timedelta(days=7)).isoformat(),
                    )
                ]
            )

        model.feedback_fn = learn
        script(
            model,
            call('work_history', stage=1),
            call('read_text', path=path),
            call('reflection_record', topic='小说', content='我喜欢从对话开始', reason='这次写了第一幕'),
            call(
                'character_goal_status',
                id=identity,
                revision=1,
                status='completed',
                decision_reason='已读过初稿',
                completion_kind='creation',
                progress='第一幕初稿已完成',
            ),
            LLMResponse('{"action":"quiet","reply":"","organize_memory":true}'),
        )
        results = scheduled(app, clock, 3601)
        assert len(results) == 4 and all(r.success for r in results), results
        assert model.feedback[-1]['character_goal']['status'] == 'completed'
        completed, = pursuits.page(app, status='completed')['items']
        assert completed['completion']['path'] == path and completed['completion']['tool'] == 'write_text'
        with app.store.read_connection() as db:
            followup = db.execute("SELECT task_id FROM attention_run WHERE attention_id=?",
                                  (stage.output['id'],)).fetchone()
        context = app.execution.resolve(followup[0])
        assert context.goal_id == identity and context.goal_revision == 1
        assert context.stage == 1 and context.work_origin == 'character'
        (memory,) = app.memory.list_items()
        assert (
            memory.source.origin == 'character_reflection' and memory.draft.subject == memory.source.speaker_id
        )
        assert memory.draft.content == '我喜欢从对话开始'
        (row,) = activity_page(app, tab='pursuits')['items']
        assert row['status'] == 'completed' and not row['due_at'] and row['runs'] == 2


def test_revision_reschedule_desktop_pause_and_stop(host):
    app, model, _, clock, _ = host
    identity = new_goal(app, model)
    due = (clock() + timedelta(hours=2)).isoformat()
    script(
        model,
        call(
            'character_goal_update',
            id=identity,
            revision=1,
            next_action='重写开头',
            due_at=due,
            decision_reason='换个角度',
        ),
        LLMResponse('换个角度。'),
    )
    task, _ = user_turn(app)
    assert app.journal.attempts(task.id)[0].result.success
    desktop = DesktopFacade(app)

    def change(status, version):
        return desktop.execute(
            'character_goal_control',
            dict(id=identity, revision=version, status=status, command_id='cmd-' + str(version)),
        )

    with app.store.read_connection() as db:
        assert db.execute("SELECT count(*) FROM attention WHERE status='pending'").fetchone()[0] == 1
    assert change('paused', 2) == change('paused', 2)
    with pytest.raises(AttentionConflict):
        pursuits.execute(
            app,
            task.id,
            'character_goal_status',
            id=identity,
            revision=3,
            status='active',
            decision_reason='试试',
        )
    change('active', 3)
    change('abandoned', 4)
    clock.advance(7400)
    app.proactive.poll()
    assert len(model.requests) == 4
    (row,) = activity_page(app, tab='pursuits')['items']
    assert row['status'] == 'abandoned' and not row['due_at']


def test_pause_while_planning_invalidates_write(host):
    from threading import Event

    app, model, _, clock, _ = host
    identity = new_goal(app, model)
    app.set_workspace_edit(True, 0)
    entered, release = Event(), Event()
    path = pursuits.directory(identity) + 'late.txt'

    def delayed(*args):
        entered.set()
        assert release.wait(10)
        return call('write_text', path=path, text='迟到的结果')

    model.fn = delayed
    clock.advance(86401)
    app.proactive.poll()
    try:
        assert entered.wait(5)
        (row,) = activity_page(app, tab='pursuits')['items']
        assert row['running']
        pursuits.control(app, id=identity, revision=1, status='paused', command_id='stop-live')
    finally:
        release.set()
    until(lambda: not app._dispatcher.diagnostics()['active_task_id'])
    assert not (app.core.workspace_dir / path).exists()
    assert not pursuits.page(app)['items']


def test_goal_failure_retry_only_before_effects(host):
    from tests.integration.agent.test_reflection_failures import fail

    app, model, _, clock, _ = host
    identity = new_goal(app, model)
    model.fn = fail
    clock.advance(86401)
    app.proactive.poll()
    with app.store.read_connection() as db:
        row = db.execute("SELECT task_id FROM attention WHERE status='running'").fetchone()
    assert app.wait(row[0], 10).status == TaskStatus.FAILED
    app.proactive.poll()
    (step,) = pursuits.page(app)['items']
    assert step['due_at']
    script(
        model,
        call(
            'character_goal_status',
            id=identity,
            revision=1,
            status='abandoned',
            decision_reason='已无继续创作的兴趣',
        ),
        QUIET,
    )
    (result,) = scheduled(app, clock, 3601)
    assert result.success
    assert not pursuits.page(app)['items']


def test_topic_ownership_single_schedule_and_stale_revision(host):
    from deskpal.proactive import topics

    app, model, _, clock, _ = host
    user, _ = user_turn(app)
    enable(app)
    data = dict(title='探索写作', motivation='兴趣', next_action='设计人物', success_criteria='完成大纲')
    theirs = topics.save(
        app, user.id, origin='user', title='准备面试', motivation='练习', user_quote='准备面试'
    )
    with pytest.raises(AttentionConflict):
        pursuits.execute(app, user.id, 'character_goal_create', topic_id=theirs['id'], **data)
    own = topics.save(
        app,
        user.id,
        origin='character',
        title='写作',
        motivation='好奇',
        next_action='构思',
        due_at=(clock() + timedelta(hours=4)).isoformat(),
    )
    result = pursuits.execute(app, user.id, 'character_goal_create', topic_id=own['id'], **data)
    with pytest.raises(AttentionConflict):
        pursuits.execute(
            app, user.id, 'character_goal_create', topic_id=own['id'], **{**data, 'title': '第二个'}
        )
    with pytest.raises(AttentionConflict):
        pursuits.execute(
            app, user.id, 'character_goal_update', id=result['id'], revision=2, decision_reason='旧版'
        )
    with app.store.read_connection() as db:
        assert (
            db.execute("SELECT status FROM attention WHERE id=?", (own['attention_id'],)).fetchone()[0]
            == 'ended'
        )
        assert db.execute("SELECT count(*) FROM attention WHERE status='pending'").fetchone()[0] == 1


def test_rescheduled_goal_sees_actual_receipt_without_replaying_it(host):
    app, model, _, clock, _ = host
    identity = new_goal(app, model)
    app.set_workspace_edit(True, 0)
    path = pursuits.directory(identity) + 'first.txt'
    script(
        model,
        call('write_text', path=path, text='草稿'),
        call(
            'character_goal_update',
            id=identity,
            revision=1,
            progress='已有草稿',
            next_action='再读一遍',
            decision_reason='需要隔日重读',
        ),
        QUIET,
    )
    results = scheduled(app, clock, 86401)
    assert all(r.success for r in results), results
    script(
        model,
        call('character_goal_status', id=identity, revision=2, status='paused', decision_reason='暂时搁置'),
        QUIET,
    )
    (result,) = scheduled(app, clock, 86401)
    assert result.success
    assert 'previous_receipts' in str(model.requests[-2]) and path in str(model.requests[-2])
    assert pursuits.page(app, status='paused')['items'][0]['user_paused'] == 0


def test_v13_upgrade_retains_user_data(tmp_path):
    from contextlib import closing
    from deskpal.workflow.store import WorkflowStore

    path = tmp_path / 'old.sqlite3'
    from tests.support.database import workflow_at
    with workflow_at(path, 13) as db:
        db.execute("INSERT INTO proactive_meta VALUES('marker','old')")
    with closing(WorkflowStore(path)) as upgraded:
        with upgraded.read_connection() as db:
            assert db.execute("SELECT value FROM proactive_meta WHERE key='marker'").fetchone()[0] == 'old'
            assert not db.execute('SELECT 1 FROM character_goal').fetchone()
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
    assert len(list(tmp_path.glob('*.schema-13-*.backup'))) == 1
