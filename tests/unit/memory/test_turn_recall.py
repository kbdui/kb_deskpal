"""面向规划的证据分层和快照，不依赖网络和真实模型。"""

from dataclasses import replace

import pytest

from deskpal.application.recall import combine, restore, selection, update_selection
from deskpal.llm.context import memory_view
from deskpal.memory.contracts import ClaimType, MemoryStatus, UsePolicy
from deskpal.memory.coordinator import MemoryCoordinator
from deskpal.memory.recall import TurnRecall
from deskpal.memory.retrieval import MemoryRetriever
from deskpal.workflow.models import WorkflowBlocked
from tests.unit.memory.test_retrieval import NOW, Repo, item


def retrieve(*rows, query='咖啡', previous='', **limits):
    engine = MemoryRetriever(Repo(*rows), clock=lambda: NOW, **limits)
    return engine.retrieve_turn(query, TurnRecall('fish', previous))


def test_buffers_do_not_crowd_out_adopted_evidence():
    pending = [item(str(i), '咖啡', status=MemoryStatus.CANDIDATE) for i in range(32)]
    bundle = retrieve(*pending, item('important'), item('episode', destination='episode'),
                      item('past', valid_to=NOW), item('habit', destination='habit'),
                      item('restricted', use_policy=UsePolicy.LOCAL_ONLY),
                      item('expired', expires_at=NOW), item('deleted', status=MemoryStatus.DELETED))
    rows = {row.id: memory_view(row.content) for row in bundle.records}
    assert set(rows) == {'0', 'important', 'episode', 'past'}
    assert rows['0']['status'] == 'candidate' and '待确认' in rows['0']['perspective']
    assert '以往经历' == rows['episode']['perspective']
    assert '已结束' in rows['past']['perspective']
    assert set(row.id for row in retrieve(*pending, item('z'), item('y', destination='episode'),
                                          limit=2).records) == {'y', 'z'}


def test_self_match_requires_current_role_source_and_adoption():
    def thought(key, role='fish', status=MemoryStatus.ACCEPTED):
        row = item(key, subject='character:' + role, claim_type=ClaimType.HYPOTHESIS, status=status)
        return replace(row, source=replace(row.source, speaker_id=row.draft.subject, origin='character_reflection'))

    rows = [thought(str(i)) for i in range(6)]
    bundle = retrieve(*rows, thought('other', 'fox'), thought('pending', status=MemoryStatus.DISPUTED),
                      item('user', subject='character:fish', claim_type=ClaimType.HYPOTHESIS))
    by_id = {r.id: memory_view(r.content).get('perspective', '') for r in bundle.records}
    assert 'other' not in by_id and '自我' not in by_id['user'] and '待确认' in by_id['pending']
    assert sum('自我' in label for label in by_id.values()) == 3
    assert bundle.bytes_used == sum(len(r.content.encode()) for r in bundle.records)
    assert not retrieve(*rows, max_bytes=100).records


def test_prior_user_evidence_only_fills_a_short_unmatched_question():
    previous = '咖啡'
    rows = [item('a'), item('b'), item('c', '滑雪'), item('d', '咖啡', status=MemoryStatus.DISPUTED)]
    bundle = retrieve(*rows, query='然后呢', previous=previous)
    assert len(bundle.records) == 1 and bundle.records[0].selected_by == ('previous_turn',)
    assert [r.id for r in retrieve(*rows, query='滑雪', previous=previous).records] == ['c']
    assert not retrieve(*rows, query='然后呢').records
    assert not retrieve(*rows, query='请帮忙核对一份完全无关的项目进展报告', previous=previous).records


def test_restore_separates_dependencies_from_ordered_recall_and_rejects_tampering():
    repo = Repo(item('a'), item('b', '滑雪'), item('c', '无关工具读取'))
    runtime = MemoryCoordinator(repo, clock=lambda: NOW)
    first = runtime.retrieve_turn('滑雪', TurnRecall('fish'))
    more = runtime.retrieve_turn('咖啡', TurnRecall('fish', followup=True, excluded=frozenset({'b'})))
    combined = combine(first, more, first)
    saved = dict(items=[dict(kind='role_context', recall_v1=selection(combined))],
                 refs=[('memory', name, 1) for name in ('a', 'b', 'c')])
    assert combined.revisions == (('b', 1), ('a', 1))
    assert restore(runtime, saved).records == combined.records
    assert restore(runtime, saved).bytes_used == combined.bytes_used
    assert len(restore(runtime, dict(saved, items=[])).records) == 3  # 旧快照仍走原路径
    assert restore(runtime, dict(saved, items=update_selection(saved['items'], removed={'a'}))).records == first.records
    with pytest.raises(WorkflowBlocked):
        restore(runtime, dict(saved, refs=[('memory', 'a', 1)]))
    repo.items['b'] = replace(repo.items['b'], revision=2)
    with pytest.raises(WorkflowBlocked):
        restore(runtime, saved)
