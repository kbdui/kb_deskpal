import sqlite3

from deskpal.application import create_application
from deskpal.companion.runtime import CompanionRuntime
from tests.integration.agent.test_proactive_controls import setup as host
from tests.integration.agent.test_role_context import turn


def event(text, **kw):
    return dict(description_intensity=text, reason_sources='刚刚的交流', time_scope='今天',
                uncertainty='仍有保留', sources=['user'], **kw)


def test_independent_events_after_restart_and_resolution(host):
    app, model, _, clock, config = host
    model.feedback_fn = lambda data: dict(emotion=event('担忧'))
    turn(app, '进度不太顺利。')
    model.feedback_fn = lambda data: dict(emotion=event('欣慰'))
    turn(app, '不过完成了一幅画。')
    before = app.interaction_snapshot()['emotion_events']
    assert len(before) == 2
    app.close(10)
    with create_application(config) as app:
        model.feedback_fn = lambda data: dict(emotion=event('释然', id='e2', resolved=True))
        turn(app, '之前担心的事已解决。')
        entries = model.feedback[-1]['role']['emotion_events']
        assert [e['id'] for e in entries] == ['e1', 'e2']
        kept, = app.interaction_snapshot()['emotion_events']
        assert kept['id'] == before[0]['id'] and kept['source'] == before[0]['source']


def test_role_v4_migrates_and_event_capacity_preserves_local_scope(tmp_path):
    path = tmp_path / 'role.sqlite3'
    CompanionRuntime(path).close()
    with sqlite3.connect(path) as db:
        db.execute('DROP TABLE current_emotion')
        db.execute('CREATE TABLE current_emotion(slot INTEGER PRIMARY KEY,description_intensity,reason_sources,time_scope,uncertainty,source,expires_at,use_policy)')
        db.execute("""INSERT INTO current_emotion VALUES(1,'担心','旧原因','短期','不确定','{}',NULL,'local_only')""")
        db.execute('PRAGMA user_version=4')
    runtime = CompanionRuntime(path)
    try:
        assert runtime.context('', 0, '')['emotion_events'] == []
        for i in range(1, 6):
            runtime.apply_learning(str(i), expected_revision=i, source=dict(task_id=str(i)),
                habits=[], use_policy='cloud_allowed', emotion=event(str(i), host_refs=[], expires_at=None))
        assert len(runtime.interaction_snapshot()['emotion_events']) == 4
        assert [e['description_intensity'] for e in runtime.context('', 0, '')['emotion_events']] == ['5','4','3']
        assert runtime.context('', 0, '', allow_restricted=True)['emotion_events'][-1]['reason_sources'] == '旧原因'
    finally:
        runtime.close()
