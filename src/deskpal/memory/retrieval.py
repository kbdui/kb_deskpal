"""Current, attributed evidence retrieval; this module never writes instructions."""

import json
import math
import re
import unicodedata
from datetime import datetime

from .contracts import (
    ClaimType, Clock, EmbeddingManifest, EmbeddingProvider, MemoryError, MemoryItem, MemoryRepository,
    MemoryStatus, ProfileEntry, RetrievalBundle, UsePolicy, utc_now,
)
from .embedding import EmbeddingError, normalized_vector
from .models import MemoryRecord
from .recall import RecallBudget, TurnRecall, layer, rank_candidates

# These are data fields, never authorization or executable policy.
PROFILE_KEYS = frozenset({"preferred_name", "reply_language", "verbosity"})
_QUERY_FILLERS = ("请告诉我", "你还记得", "用户", "请问", "我的", "什么", "哪些", "是否", "喜欢", "我", "的", "吗", "呢")


def _eligible(item: MemoryItem, now: datetime, *, include_local: bool, as_of: datetime | None = None) -> bool:
    draft = item.draft
    when = now if as_of is None else as_of
    start = draft.valid_from if draft.valid_from is not None else item.source.created_at
    return (
        item.status in (MemoryStatus.ACCEPTED, MemoryStatus.CANDIDATE, MemoryStatus.DISPUTED)
        and item.source.owner_id == "local"
        and draft.claim_type != ClaimType.LEGACY
        and draft.scope == "global"
        and (include_local or item.source.use_policy == UsePolicy.CLOUD_ALLOWED)
        and start <= when
        and (as_of is None or draft.valid_to is None or when < draft.valid_to)
        and (draft.expires_at is None or now < draft.expires_at)
    )


def _indexable(item: MemoryItem, now: datetime) -> bool:
    # Current accepted heads may describe historical periods. Keep their
    # vectors available for explicit as_of, while retrieval applies validity.
    return (item.status in (MemoryStatus.ACCEPTED, MemoryStatus.CANDIDATE, MemoryStatus.DISPUTED) and item.draft.claim_type != ClaimType.LEGACY
            and item.draft.scope == "global"
            and (item.draft.expires_at is None or now < item.draft.expires_at))


def _profile(item: MemoryItem) -> bool:
    draft = item.draft
    value_valid = (
        (draft.profile_key == "preferred_name" and 0 < len(draft.value.strip()) <= 40)
        or (draft.profile_key == "reply_language" and draft.value in {"zh", "en"})
        or (draft.profile_key == "verbosity" and draft.value in {"brief", "detailed"})
    )
    return (item.status == MemoryStatus.ACCEPTED and draft.claim_type == ClaimType.USER_REPORT and draft.subject == "user" and value_valid
            and item.source.origin in {"user_message", "user_confirmation"})


def profile_entries(
    repo: MemoryRepository, *, clock: Clock = utc_now, include_local: bool = False,
) -> tuple[ProfileEntry, ...]:
    """Project exact accepted user fields; conflicting values are not guessed."""
    now = clock()
    grouped: dict[str, list[MemoryItem]] = {}
    for item in repo.list_items(status=MemoryStatus.ACCEPTED):
        if not _profile(item):
            continue
        current = repo.get(item.id)
        if (current is None or current.revision != item.revision
                or not _eligible(current, now, include_local=include_local) or not _profile(current)
                or (current.draft.valid_to is not None and current.draft.valid_to <= now)):
            continue
        grouped.setdefault(current.draft.profile_key, []).append(current)
    entries: list[ProfileEntry] = []
    for key, items in sorted(grouped.items()):
        if len({item.draft.value for item in items}) != 1:
            continue
        item = max(items, key=lambda value: (value.recorded_at, value.id))
        entries.append(ProfileEntry(key, item.draft.value, item.draft.scope, item.id,
                                    item.revision, item.source.use_policy))
    return tuple(entries)


def _profile_ids(items: dict[str, MemoryItem]) -> set[str]:
    """Project the already eligible retrieval snapshot without rereading it.

    Selected records still pass the same final revision and epoch checks.
    """
    grouped: dict[str, list[MemoryItem]] = {}
    for item in items.values():
        if _profile(item):
            grouped.setdefault(item.draft.profile_key, []).append(item)
    return {max(group, key=lambda item: (item.recorded_at, item.id)).id
            for group in grouped.values() if len({item.draft.value for item in group}) == 1}


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _terms(text: str) -> set[str]:
    value = _plain(text)
    for filler in _QUERY_FILLERS:
        value = value.replace(filler, " ")
    result = set(re.findall(r"[a-z]+(?:[-_][a-z0-9]+)*|\d+(?:\.\d+)?", value))
    for segment in re.findall(r"[\u3400-\u9fff]+", value):
        if len(segment) == 1:
            if segment not in "不没无是在有和或了也都这那要能很":
                result.add(segment)
        else:
            result.update(segment[index:index + 2] for index in range(len(segment) - 1))
    return result


def _lexical(query: str, content: str) -> float:
    return _score(query, _terms(query), content)


def _score(query: str, terms: set[str], content: str) -> float:
    if not terms:
        return 0.0
    content_terms = _terms(content)
    common = terms & content_terms
    if not common:
        return 0.0
    score = len(common) / min(len(terms), len(content_terms))
    # 原句匹配只提高相关排序，不排除反例，也不据此判断事实或极性。
    query_text, content_text = _plain(query.strip()), _plain(content.strip())
    return score + (1.0 if query_text in content_text or content_text in query_text else 0.0)


def _cosine(vector: tuple[float, ...], indexed: tuple[float, ...]) -> float:
    """Normalize stored numeric vectors without allocating a second tuple.

    The sum of squares being finite and positive also proves every component
    is finite and the vector nonzero. Keep division before multiplication and
    math.fsum, exactly as normalized_vector followed by the original dot product.
    """
    try:
        if len(indexed) != len(vector):
            raise ValueError
        norm = math.sqrt(math.fsum(value * value for value in indexed))
        if not math.isfinite(norm) or norm <= 0:
            raise ValueError
        return math.fsum(left * (right / norm) for left, right in zip(vector, indexed))
    except (TypeError, ValueError, OverflowError):
        raise EmbeddingError("Embedding vector has invalid dimensions or non-finite values") from None


def _record(item: MemoryItem, reasons: tuple[str, ...]) -> MemoryRecord:
    draft = item.draft
    evidence = {
        "type": "memory_evidence", "memory_id": item.id, "revision": item.revision,
        "claim_type": draft.claim_type.value, "source_origin": item.source.origin,
        "subject": draft.subject, "speaker_id": item.source.speaker_id,
        "speaker_name": item.source.speaker_name, "speaker_kind": item.source.speaker_kind,
        "channel": item.source.channel,
        "source_id": item.source.id, "source_time": item.source.created_at.isoformat(),
        "recorded_at": item.recorded_at.isoformat(), "scope": draft.scope,
        "valid_from": draft.valid_from.isoformat() if draft.valid_from else None,
        "valid_to": draft.valid_to.isoformat() if draft.valid_to else None,
        "expires_at": draft.expires_at.isoformat() if draft.expires_at else None,
        "selected_by": reasons, "content": draft.content,
        "status": item.status.value, "reason": draft.reason, "uncertainty": draft.uncertainty,
        "destination": draft.destination, "verified": False,
    }
    if "profile" in reasons:
        evidence["profile"] = {"key": draft.profile_key, "value": draft.value}
    return MemoryRecord(
        json.dumps(evidence, ensure_ascii=False, separators=(",", ":")), kind=draft.kind,
        id=item.id, importance=draft.importance, confidence=draft.extraction_confidence,
        created_at=item.recorded_at, task_id=item.source.task_id, selected_by=reasons,
    )


class MemoryRetriever:
    """Fuse qualified lexical/semantic ranks, then apply bounded evidence budget.

    Default cosine threshold 0.55 comes from the versioned synthetic calibration
    set, not a universal accuracy claim. Importance/decay break relevance ties. Repository revision
    and epoch checks fail closed if a concurrent mutation is observed; Core
    must still validate the bundle immediately before external use.
    """

    def __init__(
        self, repository: MemoryRepository, *, embedding: EmbeddingProvider | None = None,
        cloud: bool = True, clock: Clock = utc_now, limit: int = 5,
        max_bytes: int = 8000, semantic_threshold: float = 0.55,
        startup_warnings: tuple[str, ...] = (),
    ) -> None:
        if (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0
                or isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0):
            raise MemoryError("Retrieval limit and max_bytes must be positive integers")
        if (isinstance(semantic_threshold, bool) or not isinstance(semantic_threshold, (int, float))
                or not math.isfinite(semantic_threshold) or not -1 <= semantic_threshold <= 1):
            raise MemoryError("semantic_threshold must be finite and between -1 and 1")
        if not isinstance(cloud, bool):
            raise MemoryError("cloud must be boolean")
        if not isinstance(startup_warnings, tuple) or not all(isinstance(value, str) for value in startup_warnings):
            raise MemoryError("startup_warnings must be a tuple of safe strings")
        self.repository = repository
        self.embedding = embedding
        self.cloud = cloud
        self.clock = clock
        self.limit = limit
        self.max_bytes = max_bytes
        self.semantic_threshold = semantic_threshold
        self.startup_warnings = startup_warnings

    def rebuild_index(self) -> tuple[str, ...]:
        """Explicitly recompute accepted current heads under one manifest."""
        return self._build_index(only_missing=False)

    def ensure_index(self) -> tuple[str, ...]:
        """Incrementally encode missing current revision/manifest pairs only."""
        return self._build_index(only_missing=True)

    def _build_index(self, *, only_missing: bool, include_profiles: bool = True) -> tuple[str, ...]:
        if self.embedding is None:
            return ("semantic_disabled: lexical retrieval only",)
        warnings: list[str] = []
        try:
            manifest = self.embedding.manifest
            existing = {(memory_id, revision) for memory_id, revision, _ in self.repository.embeddings(manifest)} if only_missing else set()
            items = tuple(item for item in self.repository.list_items() if _indexable(item, self.clock()))
            if not include_profiles:
                items = tuple(item for item in items if not item.draft.profile_key)
            for offset in range(0, len(items), 8):
                batch = []
                for item in items[offset:offset + 8]:
                    if (item.id, item.revision) in existing:
                        continue
                    current = self.repository.get(item.id)
                    if (current is not None and current.revision == item.revision
                            and _indexable(current, self.clock())):
                        batch.append(current)
                if not batch:
                    continue
                try:
                    vectors = self.embedding.embed_documents(tuple(item.draft.content for item in batch))
                    if len(vectors) != len(batch) or self.embedding.manifest != manifest:
                        raise EmbeddingError("Embedding version or batch count changed")
                    vectors = tuple(normalized_vector(vector, manifest.dimensions) for vector in vectors)
                except Exception:
                    warnings.append("index_embedding_failed: lexical retrieval remains available")
                    continue
                for item, vector in zip(batch, vectors):
                    before = self.repository.get(item.id)
                    if (before is None or before.revision != item.revision
                            or not _indexable(before, self.clock())):
                        warnings.append("index_revision_changed: stale vector skipped")
                        continue
                    if self.embedding.manifest != manifest:
                        warnings.append("index_manifest_changed: rebuild required")
                        return tuple(dict.fromkeys(warnings))
                    saved = self.repository.put_embedding(item.id, item.revision, manifest, vector)
                    after = self.repository.get(item.id)
                    if (not saved or after is None or after.revision != item.revision
                            or not _indexable(after, self.clock())):
                        warnings.append("index_revision_changed: stale vector is unusable")
        except Exception:
            warnings.append("index_rebuild_failed: lexical retrieval remains available")
        return tuple(dict.fromkeys(warnings))

    def retrieve(self, query: str, *, as_of: datetime | None = None) -> RetrievalBundle:
        return self._retrieve(query, as_of=as_of, include_profiles=True)

    def retrieve_for_planning(self, query: str) -> RetrievalBundle:
        """Exclude expression profiles before ranking or consuming any budget.

        Custom retrievers used by production must provide this independent
        projection; filtering an already ranked result is insufficient because
        profile records could have displaced ordinary factual evidence.
        """
        return self._retrieve(query, as_of=None, include_profiles=False)

    def retrieve_turn(self, query: str, context: TurnRecall) -> RetrievalBundle:
        """首次规划和补查共用同一轮候选筛选与有效性检查。"""
        return self._retrieve(query, as_of=None, include_profiles=True, context=context)

    def _retrieve(self, query: str, *, as_of: datetime | None,
                  include_profiles: bool, context: TurnRecall | None = None) -> RetrievalBundle:
        if not isinstance(query, str):
            raise MemoryError("Retrieval query must be text")
        if as_of is not None and (not isinstance(as_of, datetime) or as_of.utcoffset() is None):
            raise MemoryError("as_of must be a timezone-aware datetime")
        epoch = self.repository.epoch
        if not query.strip():
            return RetrievalBundle(epoch=epoch, warnings=self.startup_warnings)
        now = self.clock()
        warnings: list[str] = list(self.startup_warnings)
        # Read each snapshot once on the common, already-indexed path. This is
        # query-local data, never a cross-query cache: TTL, deletion and changes
        # made by another connection are observed again on every retrieval.
        terms = _terms(query)
        # 只用同会话、允许交给本轮模型的最近用户原话提供弱线索。不会发起第二次向量查询。
        previous = context.previous_request if context and len(query.strip()) <= 16 else ''
        previous_terms = _terms(previous)

        def matches(content: str) -> bool:
            return (_score(query, terms, content) >= .25
                    or bool(previous_terms and _score(previous, previous_terms, content) >= .25))

        def candidates():
            heads = getattr(self.repository, 'retrieval_heads', None)
            if heads is not None:
                match = matches if self.embedding is None else None
                return heads(include_profiles=include_profiles, lexical_match=match)
            return tuple(item for item in self.repository.list_items()
                         if item.status in (MemoryStatus.ACCEPTED, MemoryStatus.CANDIDATE, MemoryStatus.DISPUTED))
        accepted = candidates()
        if not include_profiles:
            accepted = tuple(item for item in accepted if not item.draft.profile_key)
        indexed_rows: tuple[tuple[str, int, tuple[float, ...]], ...] = ()
        index_manifest: EmbeddingManifest | None = None
        if self.embedding is not None:
            try:
                index_manifest = self.embedding.manifest
                indexed_rows = self.repository.embeddings(index_manifest)
                existing = {(id_, revision) for id_, revision, _ in indexed_rows}
                if any(_indexable(item, now) and (item.id, item.revision) not in existing for item in accepted):
                    warnings.extend(self.ensure_index() if include_profiles else
                                    self._build_index(only_missing=True, include_profiles=False))
                    accepted = candidates()
                    if not include_profiles:
                        accepted = tuple(item for item in accepted if not item.draft.profile_key)
                    indexed_rows = self.repository.embeddings(index_manifest)
            except Exception:
                warnings.append("index_rebuild_failed: lexical retrieval remains available")
        items = {item.id: item for item in accepted
                 if _eligible(item, now, include_local=not self.cloud, as_of=as_of)}
        if not include_profiles:
            indexed_rows = tuple(row for row in indexed_rows if row[0] in items)
        layers: dict[str, str] = {}
        if context:
            layers = {key: layer(item, context, now) for key, item in items.items()}
            items = {key: item for key, item in items.items() if layers[key]}
        profiles = _profile_ids(items) if include_profiles and as_of is None else set()
        if context:
            profiles = {key for key in profiles if layers[key] == 'knowledge'}
            # 只接收已确认且无冲突的偏好，不让泛化检索重新带入旧版或冲突值。
            items = {key: item for key, item in items.items() if not item.draft.profile_key or key in profiles}
            if context.followup:
                profiles = set()
        lexical = [(item.id, _score(query, terms, item.draft.content)) for item in items.values()]
        lexical = sorted(((id_, score) for id_, score in lexical if score >= 0.25),
                         key=lambda pair: (-pair[1], pair[0]))
        semantic: list[tuple[str, float]] = []
        if self.embedding is None:
            warnings.append("semantic_disabled: lexical retrieval only")
        else:
            try:
                manifest = self.embedding.manifest
                if manifest != index_manifest:
                    raise EmbeddingError("Embedding manifest changed")
                vector = normalized_vector(self.embedding.embed_query(query), manifest.dimensions)
                for memory_id, revision, indexed in indexed_rows:
                    item = items.get(memory_id)
                    if item is None or item.revision != revision:
                        continue
                    try:
                        score = _cosine(vector, indexed)
                    except EmbeddingError:
                        warnings.append("invalid_index_vector: skipped")
                        continue
                    if score >= self.semantic_threshold:
                        semantic.append((memory_id, score))
                if self.embedding.manifest != manifest:
                    raise EmbeddingError("Embedding manifest changed")
                semantic.sort(key=lambda pair: (-pair[1], pair[0]))
                if not indexed_rows:
                    warnings.append("semantic_index_empty: rebuild required; lexical retrieval only")
            except Exception:
                semantic = []
                warnings.append("semantic_failed: lexical retrieval only")
        order, reasons = rank_candidates(items, layers, profiles, lexical, semantic, self.limit, now)
        if context:
            direct = any(layers[key] in ('knowledge', 'episode', 'character_self')
                         and ('lexical' in reasons[key] or 'semantic' in reasons[key]) for key in order)
            if previous_terms and not direct:
                scores = {key: _score(previous, previous_terms, item.draft.content)
                          for key, item in items.items() if key not in reasons and layers[key] in ('knowledge', 'episode')}
                for key in sorted((k for k in scores if scores[k] >= .25), key=lambda k: (-scores[k], k))[:5]:
                    order.append(key)
                    reasons[key] = ['previous_turn']
                    layers[key] = 'previous_turn'
            # 只有直接命中的经历或综合认识才补充关联依据，仍走相同的归属、用途与容量检查。
            links = getattr(self.repository, 'experience_links', None)
            if links:
                anchors = [items[key] for key in order if layers[key] in ('episode', 'character_self')
                           and ('lexical' in reasons[key] or 'semantic' in reasons[key])
                           and (layers[key] == 'episode' or items[key].draft.predicate == 'experience_synthesis')]
                added = 0
                for anchor in anchors[:2]:
                    episode = layers[anchor.id] == 'episode'
                    for related in links(anchor.id, anchor.revision, from_episode=episode):
                        lane = layer(related, context, now)
                        if (related.id in reasons or related.draft.profile_key
                                or lane != ('character_self' if episode else 'episode')
                                or not _eligible(related, now, include_local=not self.cloud, as_of=now)):
                            continue
                        items[related.id] = related
                        layers[related.id] = lane
                        reasons[related.id] = ['experience_link']
                        order.append(related.id)
                        added += 1
                        if added == 2:
                            break
                    if added == 2:
                        break
            # 相关的自我理解先入选；普通对话最多额外补一条近期认识，设置页预览独立。
            heads = getattr(self.repository, 'character_heads', None)
            if (heads and context.role_id and not context.followup
                    and not any(layers[k] == 'character_self' for k in order)):
                for item in heads('character:' + context.role_id):
                    if (layer(item, context, now) == 'character_self'
                            and _eligible(item, now, include_local=not self.cloud, as_of=now)):
                        items[item.id] = item
                        layers[item.id] = 'character_self'
                        order.append(item.id)
                        reasons[item.id] = ['recent_self']
                        break

        selected: list[MemoryRecord] = []
        revisions: list[tuple[str, int]] = []
        budget = RecallBudget(self.limit, min(self.max_bytes, 65536) if context else self.max_bytes)
        for memory_id in order:
            lane = layers.get(memory_id, '')
            if not budget.available(lane):
                continue
            if lane and lane not in reasons[memory_id]:
                reasons[memory_id].append(lane)
            current = self.repository.get(memory_id)
            if (current is None or current.revision != items[memory_id].revision
                    or not _eligible(current, self.clock(), include_local=not self.cloud, as_of=as_of)):
                warnings.append("retrieval_revision_changed: stale evidence skipped")
                continue
            record = _record(current, tuple(reasons[memory_id]))
            size = len(record.content.encode("utf-8"))
            if not budget.admit(lane, size):
                if budget.used + size > budget.max_bytes:
                    warnings.append("memory_budget_omitted: complete evidence did not fit")
                continue
            selected.append(record)
            revisions.append((memory_id, current.revision))
            if len(selected) == (min(self.limit + 3, 20) if context else self.limit):
                break
        final_epoch = self.repository.epoch
        if final_epoch != epoch or any(
            (current := self.repository.get(memory_id)) is None or current.revision != revision
            or not _eligible(current, self.clock(), include_local=not self.cloud, as_of=as_of)
            for memory_id, revision in revisions
        ):
            return RetrievalBundle(epoch=self.repository.epoch, warnings=tuple(dict.fromkeys(
                warnings + ["memory_changed_during_retrieval: retry required"])))
        return RetrievalBundle(tuple(selected), tuple(revisions), epoch,
                               tuple(dict.fromkeys(warnings)), budget.used)


__all__ = ["MemoryRetriever", "profile_entries", "PROFILE_KEYS"]
