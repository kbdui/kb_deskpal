"""任务快照仅保存入选顺序、版本和召回原因。正文始终按已登记的有效来源读取。"""

from collections.abc import Mapping, Sequence
from typing import Any

from deskpal.memory.contracts import MemoryRuntime, RetrievalBundle
from deskpal.memory.retrieval import _record
from deskpal.workflow.models import WorkflowBlocked


def combine(first: RetrievalBundle, *more: RetrievalBundle, removed: set[str] | None = None) -> RetrievalBundle:
    """首轮、补查和整理后撤下旧证据都保持正文与版本一一对应。"""
    records, revisions, warnings = [], [], []
    seen: dict[str, int] = {}
    size = 0
    bundles = (first, *more)
    for bundle in bundles:
        warnings.extend(bundle.warnings)
        versions = dict(bundle.revisions)
        for record in bundle.records:
            if removed and record.id in removed:
                continue
            revision = versions.get(record.id)
            if revision is None or seen.get(record.id, revision) != revision:
                raise WorkflowBlocked('同一记忆的召回依据缺失或版本冲突。')
            if record.id in seen:
                continue
            length = len(record.content.encode('utf-8'))
            if len(records) >= 20 or size + length > 65536:
                warnings.append('memory_context_limit')
                continue
            seen[record.id] = revision
            size += length
            records.append(record)
            revisions.append((record.id, revision))
    return RetrievalBundle(tuple(records), tuple(revisions), bundles[-1].epoch, tuple(dict.fromkeys(warnings)), size)


def selection(bundle: RetrievalBundle) -> list[list[Any]]:
    versions = dict(bundle.revisions)
    return [[row.id, versions[row.id], list(row.selected_by)] for row in bundle.records]


def update_selection(items: Sequence[Mapping[str, Any]], *, bundle: RetrievalBundle | None = None,
                     removed: set[str] | None = None) -> tuple[Mapping[str, Any], ...]:
    """清单位于角色上下文外层，角色变更、续办和模型投影均不会把它当作人格数据。"""
    result = []
    for item in items:
        if item.get('kind') == 'role_context':
            if bundle is not None:
                item = {**item, 'recall_v1': selection(bundle)}
            elif removed and 'recall_v1' in item:
                item = {**item, 'recall_v1': [row for row in item['recall_v1'] if row[0] not in removed]}
        result.append(item)
    return tuple(result)


def restore(memory: MemoryRuntime, saved: Mapping[str, Any]) -> RetrievalBundle:
    """依赖还包含摘要和工具读取的来源，它们不应自动变成新增的检索结果。"""
    refs = [(name, revision) for kind, name, revision in saved['refs'] if kind == 'memory']
    if not memory.valid(tuple(refs)):
        raise WorkflowBlocked('任务引用的记忆已变化，不能恢复旧正文。')
    header = next((entry for entry in saved['items'] if entry.get('kind') == 'role_context'), {})
    legacy = 'recall_v1' not in header
    rows = [[key, rev, ['task_context']] for key, rev in refs] if legacy else header['recall_v1']
    if not isinstance(rows, list) or (not legacy and len(rows) > 20):
        raise WorkflowBlocked('记忆快照格式异常。')
    repository = getattr(memory, 'repository', None)
    records, revisions = [], []
    seen: set[str] = set()
    size = 0
    for row in rows:
        if not (isinstance(row, list) and len(row) == 3 and isinstance(row[0], str)
                and type(row[1]) is int and (row[0], row[1]) in refs and row[0] not in seen
                and isinstance(row[2], list) and all(isinstance(reason, str) for reason in row[2])):
            raise WorkflowBlocked('记忆快照与任务来源不一致。')
        key, revision, reasons = row
        seen.add(key)
        item = repository.get(key) if repository is not None else None
        if item is None or item.revision != revision:
            raise WorkflowBlocked('无法恢复任务的记忆依据。')
        record = _record(item, tuple(reasons))
        length = len(record.content.encode('utf-8'))
        if len(records) >= 20 or size + length > 65536:
            if legacy:
                continue
            raise WorkflowBlocked('恢复的记忆超过原快照容量。')
        records.append(record)
        revisions.append((key, revision))
        size += length
    return RetrievalBundle(tuple(records), tuple(revisions), memory.epoch, bytes_used=size)
