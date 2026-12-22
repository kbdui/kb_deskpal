from datetime import timedelta
import json

from deskpal.proactive import pursuits, topics
from tests.integration.agent.test_character_goals import new_goal, scheduled, QUIET
from tests.integration.agent.test_proactive_controls import setup as host, until
from tests.integration.agent.test_sustained_work import call, script


def test_scheduled_work_leaves_last_slot_for_exploration(host):
    app, model, _, clock, _ = host
    identity = new_goal(app, model)
    app.proactive.set_reflection_settings(True, 2, 2)
    due = app.proactive._meta('reflection_next')
    script(model, call('character_goal_update', id=identity, revision=1, progress='第一章',
           decision_reason='继续', due_at=(clock() + timedelta(hours=26)).isoformat()), QUIET)
    scheduled(app, clock, 86401)
    assert due == app.proactive._meta('reflection_next')
    clock.advance(7201)
    script(model, QUIET)
    before = len(model.requests)
    assert app.proactive._think()
    assert app.proactive._meta('last_reflection_kind') == 'free'
    until(lambda: len(model.requests) > before and not app._dispatcher.diagnostics()['active_task_id'])
    assert '第一章' in str(model.requests[-1])
    assert not app.proactive._think()
    assert len(json.loads(app.proactive._meta('reflection_runs'))) == 2


def test_orphan_goal_is_reviewable_and_no_fake_receipt(host):
    app, model, _, clock, _ = host
    identity = new_goal(app, model)
    script(model, QUIET)
    scheduled(app, clock, 86401)
    clock.advance(3601)
    app.proactive.poll()
    data = json.loads(topics.reflection_basis(app)[0])
    assert '未安排下一步' in data['character_goals'][0]['review']
    with app.store.read_connection() as db:
        from deskpal.proactive.portfolio import completion
        assert completion(db, identity, '', 'creation', pursuits.directory(identity)) == dict(status='成果待核实')
