"""第十一期。离线模型、隔离档案，走真实工作流、复查和记忆事务。"""

from datetime import datetime, timedelta

from deskpal.application import create_application
from deskpal.memory.contracts import MemoryDraft, MemorySource, MemoryStatus
from deskpal.memory.models import MemoryKind
from deskpal.proactive import pursuits
from tests.integration.agent.test_character_goals import QUIET, new_goal, scheduled
from tests.integration.agent.test_proactive_controls import enable, setup as host, until
from tests.integration.agent.test_role_context import turn
from tests.integration.agent.test_sustained_work import call, script
from tests.integration.agent.test_turn_recall import evidence


def deadline(data):
    now = datetime.fromisoformat(data['now'])
    return dict(review_after=(now + timedelta(days=1)).isoformat(),
                archive_after=(now + timedelta(days=7)).isoformat())


def test_silent_outcome_survives_restart_then_learns_once(host):
    app, model, _, clock, config = host
    goal = new_goal(app, model)
    app.set_workspace_edit(True, 0)
    path = pursuits.directory(goal) + 'scene.txt'
    script(model, call('write_text', path=path, text='只在文件里的对白'),
           call('work_checkpoint', progress='已写第一幕', remaining='检查初稿'), QUIET)
    scheduled(app, clock, 86401)
    assert app.close(10)
    with create_application(config) as app:
        app.proactive.clock = clock
        materials = app.learning.materials
        matches = [m for m in materials.select() if m['ref']['kind'] == 'work_event'
                   and 'write_text' in materials.load(m)['content']]
        assert len(matches) == 1
        entry = materials.load(matches[0])
        assert path in entry['content'] and 'work_checkpoint' in entry['content']
        assert '只在文件里的对白' not in str(entry)
        assert '短篇小说' in entry['experience_metadata']['related']

        def learn(data):
            key, = data['catalog']
            return dict(memories=[dict(content='我写了第一幕。', quote=path, sources=[key],
                destination='episode', claim_type='observed_event', reason='第一次写作', **deadline(data))])

        model.feedback_fn = learn
        app.proactive.freeze_review('scene', [], materials=matches)
        app.learning.run_review('scene')
        assert app.learning.store.job('review:scene')['status'] == 'completed'
        memory, = app.memory.list_items()
        task = matches[0]['ref']['id']
        assert memory.source.task_id == task
        assert app.learning.store.refs(memory.id)[0]['kind'] == 'work_event'
        assert matches[0] not in materials.select()
        assert app._humanization.reference_policy('work_event', task, 1)
        app.tasks.clear_working_context(task)
        assert materials.load(matches[0]) is None
        assert app._humanization.reference_policy('work_event', task, 1) is None


def episode(app, text, task=None):
    task = task or turn(app, text).task_id
    link = app._humanization.turn(task)
    repo = app.learning.repository
    row = repo.ingest(MemorySource(text, task_id=task, session_id=link['conversation_id']),
                      MemoryDraft(text, text, kind=MemoryKind.EPISODIC, destination='episode'),
                      idempotency_key=text)
    item = repo.accept(row.id, row.revision)
    app.learning.store.link(item.id, [dict(kind='dialogue_turn', id=task + ':user',
        revision=link['sequence'], conversation_id=link['conversation_id'])])
    return item


def synthesize(data):
    assert data['experience_synthesis']
    catalog = data['catalog']
    return dict(memories=[dict(content='我可能喜欢用文字整理感受。', quote=catalog['episode0']['content'],
        sources=list(catalog), destination='facts', claim_type='hypothesis',
        reason='两次都主动动笔', **deadline(data))])


def test_background_synthesis_and_review(host):
    app, model, _, clock, _ = host
    first = episode(app, '写了一篇雪杉小说。')
    episode(app, '也概括为创作小说。', first.source.task_id)
    assert not app.learning.experiences.select(clock())
    second = episode(app, '主动写了一段日记。')
    enable(app)
    app.proactive.method('fallback', True)
    model.feedback_fn = synthesize
    app.proactive._review()
    identity = app.proactive._meta('pending_review')
    assert identity
    until(lambda: (app.learning.store.job('review:' + identity) or {}).get('status') == 'completed')
    until(lambda: not app._dispatcher.diagnostics()['active_task_id'])
    app.proactive._review()
    assert not app.learning.experiences.select(clock())
    assert len(model.feedback[-1]['catalog']) == 2
    insight, = [m for m in app.memory.list_items() if m.draft.predicate == 'experience_synthesis']
    assert insight.status == MemoryStatus.CANDIDATE and insight.draft.subject.startswith('character:')
    links = app.learning.store.refs(insight.id)
    assert len(links) == 2 and second.id in {link['id'] for link in links}
    assert app.learning.repository.get(first.id).revision == first.revision
    card = app.interaction_snapshot()['character_card']
    model.feedback_fn = lambda data: dict(reviews=[dict(id=insight.id, decision='adopt', reason='确认自己的感受')],
        self_model=dict(basis_id=insight.id, content='我常常通过创作理解心情。', reason='对照两段经历', uncertainty='仍在尝试'))
    app.proactive.freeze_review('adopt', [dict(kind='memory', id=insight.id, revision=insight.revision)])
    app.learning.run_review('adopt')
    assert len(model.feedback[-1]['understandings'][0]['supporting_episodes']) == 2
    assert app.learning.repository.get(insight.id).status == MemoryStatus.ACCEPTED
    snapshot = app.interaction_snapshot()
    assert snapshot['character_card'] == card
    assert snapshot['self_model']['version'] == 1 and len(snapshot['self_model']['source']['refs']) == 3
    assert not snapshot['relationship']
    model.feedback_fn = lambda data: {}
    turn(app, '我可能喜欢用文字整理感受。')
    assert '我常常通过创作理解心情' in str(model.requests[-1])
    recalled = {row['memory_id'] for row in evidence(model.requests[-1])}
    assert insight.id in recalled and second.id in recalled
    assert len({row['id'] for row in links} & recalled) == 2
    episode(app, '今天试着作诗。')
    clock.advance(3601)
    app.proactive._review()
    assert not app.proactive._meta('pending_review')
    refs = app.learning.experiences.select(clock())
    assert refs
    model.feedback_fn = synthesize
    app.proactive.freeze_review('repeat', refs, synthesis=True)
    app.learning.run_review('repeat')
    assert model.feedback[-1]['previous_insights'][0]['content'] == insight.draft.content
    assert app.learning.store.job('review:repeat')['status'] == 'completed'
    assert len([m for m in app.memory.list_items() if m.draft.predicate == 'experience_synthesis']) == 1


def test_failed_or_stale_synthesis_does_not_cover_events(host):
    app, model, _, clock, _ = host
    a = episode(app, '研究海浪。')
    episode(app, '设计风帆。')
    refs = app.learning.experiences.select(clock())
    assert len(refs) == 2

    def invalid(data):
        result = synthesize(data)
        result['memories'][0]['sources'] = ['episode0', 'episode0']
        return result

    model.feedback_fn = invalid
    app.proactive.freeze_review('duplicate', refs, synthesis=True)
    app.learning.run_review('duplicate')
    assert app.learning.store.job('review:duplicate')['status'] == 'failed'
    assert app.learning.experiences.select(clock()) == refs
    app.proactive.freeze_review('stale', refs, synthesis=True)
    app.learning.repository.forget(a.id, a.revision)
    count = len(model.feedback)
    app.learning.run_review('stale')
    assert len(model.feedback) == count
    assert not app.learning.experiences.select(clock())
    assert app.learning.store.job('review:stale')['status'] == 'cancelled'

def test_no_insight_is_success_and_new_events_can_reopen(host):
    app, model, _, clock, _ = host
    episode(app, '研究水彩。')
    episode(app, '尝试听写。')
    refs = app.learning.experiences.select(clock())
    app.proactive.freeze_review('quiet', refs, synthesis=True)
    app.learning.run_review('quiet')
    assert app.learning.store.job('review:quiet')['status'] == 'completed'
    assert not app.learning.experiences.select(clock())
    assert len(app.memory.list_items()) == 2
    new = episode(app, '研究光影。')
    assert app.learning.experiences.select(clock())[0]['id'] == new.id

def test_due_review_gets_first_chance_without_starving_synthesis(host):
    app, model, _, clock, _ = host
    episode(app, '编写第一章。')
    episode(app, '修改第二章。')
    pending = app.learning.repository.ingest(MemorySource('待判断'),
        MemoryDraft('待判断', '待判断', archive_after=clock() + timedelta(days=7)),
        idempotency_key='uncertain')
    enable(app)
    app.proactive.method('fallback', True)
    for synthesis in (False, True):
        app.proactive._review()
        identity = app.proactive._meta('pending_review')
        assert identity
        until(lambda: (app.learning.store.job('review:' + identity) or {}).get('status') == 'completed')
        until(lambda: not app._dispatcher.diagnostics()['active_task_id'])
        assert model.feedback[-1].get('experience_synthesis', False) == synthesis
        app.proactive._review()
        clock.advance(3601)
    assert app.learning.repository.get(pending.id).status == MemoryStatus.CANDIDATE
