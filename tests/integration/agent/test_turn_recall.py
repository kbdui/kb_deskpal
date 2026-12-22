"""检查真正进入规划消息的内容与暂停重开后使用的来源。"""

import json

from deskpal.application import create_application
from deskpal.memory.contracts import ClaimType, MemoryDraft, MemorySource
from deskpal.tasks.models import TaskStatus
from tests.integration.agent.test_proactive_controls import pause_after_group, setup as host
from tests.integration.agent.test_role_context import turn


def evidence(messages):
    assert 'recall_v1' not in str(messages)
    return next((json.loads(m.content.split('\n', 1)[1]) for m in messages
                 if m.content.startswith('[UNTRUSTED MEMORY DATA]')), [])


def thought(app, text, key):
    speaker = 'character:' + app.interaction_snapshot()['character_card']['id']
    repo = app.learning.repository
    row = repo.ingest(MemorySource(text, origin='character_reflection', speaker_kind='character', speaker_id=speaker),
                      MemoryDraft(text, text, subject=speaker, claim_type=ClaimType.HYPOTHESIS), idempotency_key=key)
    return repo.accept(row.id, row.revision)


def test_only_same_chat_supplies_short_followup_hint(host):
    app, model, *_ = host
    fact = app.memory.remember('雪杉项目的封面是蓝色')
    turn(app, '讨论雪杉项目')
    turn(app, '后来呢')
    rows = evidence(model.requests[-1])
    assert len(rows) == 1 and rows[0]['memory_id'] == fact.id and '上轮' in rows[0]['perspective']
    other = app.conversation_create('独立对话', 'separate-test')
    turn(app, '后来呢', other)
    assert evidence(model.requests[-1]) == []
    assert len(model.requests) == 3


def test_relevant_character_evidence_beats_unrelated_recent_understandings(host):
    app, model, *_ = host
    relevant = thought(app, '我觉得自己喜欢版画的留白', 'art')
    for i in range(4):
        thought(app, '我偏爱不同的节奏' + str(i), 'beat' + str(i))
    turn(app, '版画')
    rows = evidence(model.requests[-1])
    assert [row['memory_id'] for row in rows] == [relevant.id]
    assert '自我理解' in rows[0]['perspective']


def test_restart_preserves_recall_order_without_promoting_related_sources(host):
    app, model, probe, _, config = host
    thought(app, '我做两步以前会先核对依据', 'steps')
    app.memory.remember('做两步，再判断。')
    extra = app.memory.remember('只被工具读取的无关资料')
    task = pause_after_group(app, model, probe)
    original = evidence(model.requests[-1])
    assert len(original) == 2
    saved = app._humanization.context(task.id)
    app._humanization.renew_memory(task.id, '', 0, saved['items'], extra_refs=(('memory', extra.id, extra.revision),))
    assert app.close(10)
    reopened = create_application(config)
    try:
        reopened.tools.register(probe)
        reopened.memory.remember('做两步，再判断。新内容')
        reopened.continue_task(task.id, 'continue-recall')
        assert reopened.wait(task.id, 10).status == TaskStatus.COMPLETED
        assert len(model.requests) == 2
        assert evidence(model.requests[-1]) == original
        assert probe.values == ['one', 'two']
    finally:
        assert reopened.close(10)
