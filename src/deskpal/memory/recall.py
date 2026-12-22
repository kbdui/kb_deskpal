"""一次规划的记忆选择。仅根据已登记的状态与来源分配位置，不判断内容真伪。"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from .contracts import ClaimType, MemoryItem, MemoryStatus
from .models import MemoryKind


@dataclass(frozen=True)
class TurnRecall:
    role_id: str
    previous_request: str = ""
    # 模型提出的补查只取新的相关证据，不再重复常驻背景。
    excluded: frozenset[str] = frozenset()
    followup: bool = False


def character_self(item: MemoryItem, role_id: str) -> bool:
    draft = item.draft
    return bool(role_id and item.status == MemoryStatus.ACCEPTED
                and draft.subject == item.source.speaker_id == "character:" + role_id
                and item.source.origin in ("assistant_output", "character_reflection", "plugin_experience")
                and draft.destination == "facts" and draft.claim_type == ClaimType.HYPOTHESIS
                and not draft.profile_key)


def layer(item: MemoryItem, context: TurnRecall, now: datetime) -> str:
    """历史有效期、待确认状态与已采用的自我理解分开处理。"""
    draft = item.draft
    if item.id in context.excluded or draft.destination == 'habit':
        return ''
    if any(identity.startswith('character:') and identity != 'character:' + context.role_id
           for identity in (draft.subject, item.source.speaker_id)):
        return ''
    if item.status != MemoryStatus.ACCEPTED:
        return 'tentative'
    if draft.valid_to is not None and draft.valid_to <= now:
        return 'historical'
    if character_self(item, context.role_id):
        return 'character_self'
    if draft.destination == 'episode' or draft.kind == MemoryKind.EPISODIC:
        return 'episode'
    return 'knowledge'


def prioritize(ranked: list[str], layers: dict[str, str]) -> list[str]:
    """先保留各类直接命中的首条，再让剩余位置按相关性共享。"""
    first = {}
    for key in ranked:
        first.setdefault(layers[key], key)
    direct = ('knowledge', 'episode', 'character_self')
    result = [key for key in ranked if layers[key] in direct and first[layers[key]] == key]
    result.extend(key for key in ranked if layers[key] in direct and first[layers[key]] != key)
    result.extend(key for key in ranked if layers[key] not in direct)
    return result


def rank_candidates(items: dict[str, MemoryItem], layers: dict[str, str], profiles: set[str],
                    lexical: list[tuple[str, float]], semantic: list[tuple[str, float]],
                    limit: int, now: datetime) -> tuple[list[str], dict[str, list[str]]]:
    """融合关键词与语义排序。普通搜索不分层，规划在各层保留入选机会。"""
    ranks: dict[str, float] = {}
    reasons: dict[str, list[str]] = {}
    for channel, ranked in (("lexical", lexical), ("semantic", semantic)):
        # 各层独立保留候选，避免大量待确认理解在融合前就挤掉已采用的记忆。
        counts: dict[str, int] = {}
        for rank, (memory_id, _) in enumerate(ranked, 1):
            group = layers.get(memory_id, '')
            if counts.get(group, 0) >= max(20, limit * 4):
                continue
            counts[group] = counts.get(group, 0) + 1
            ranks[memory_id] = ranks.get(memory_id, 0) + 1 / (60 + rank)
            reasons.setdefault(memory_id, []).append(channel)
    for memory_id in profiles & items.keys():
        reasons.setdefault(memory_id, []).append("profile")
        ranks.setdefault(memory_id, 0)

    def priority(memory_id: str) -> tuple[float, ...]:
        item = items[memory_id]
        age_days = max(0.0, (now - item.recorded_at).total_seconds() / 86400)
        activation = item.draft.importance * 2 ** (-age_days / max(item.draft.half_life_days, 0.001))
        return (float(memory_id in profiles), ranks[memory_id], activation, item.recorded_at.timestamp())

    order = sorted(ranks, key=lambda key: tuple(-value for value in priority(key)) + (key,))
    if layers:
        order = prioritize(order, layers)
    return order, reasons


@dataclass
class RecallBudget:
    """整条证据计费。超限时继续寻找放得下的证据。"""

    limit: int
    max_bytes: int
    counts: Counter[str] = field(default_factory=Counter)
    self_bytes: int = 0
    used: int = 0

    def available(self, lane: str) -> bool:
        if lane == 'character_self':
            return self.counts[lane] < 3
        if lane in ('tentative', 'historical', 'previous_turn') and self.counts[lane]:
            return False
        return self.counts['ordinary'] < self.limit

    def admit(self, lane: str, cost: int) -> bool:
        if self.used + cost > self.max_bytes or not self.available(lane):
            return False
        if lane == 'character_self':
            if self.self_bytes + cost > 4096:
                return False
            self.self_bytes += cost
        else:
            self.counts['ordinary'] += 1
        self.counts[lane] += 1
        self.used += cost
        return True
