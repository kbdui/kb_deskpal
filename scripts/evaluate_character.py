"""显式运行的隔离评估。只借用连接，使用临时角色和合成对话，报告中不写入正文。"""
import argparse
from collections import Counter
from dataclasses import replace
import json
import logging
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from unittest.mock import patch

from deskpal.application import create_application
from deskpal.config import load_config
from deskpal.llm import providers
from deskpal.memory.contracts import MemoryDraft, MemorySource
from deskpal.memory.models import MemoryKind


SCENES = (
    ('日常', '我在写一个海边小故事，主角叫白栗。你自己想给故事里的灯塔起个什么名字？一句话回答。', ''),
    ('日常', '我把它定名为松岬灯塔了。以后讨论这个故事时，请先说你的判断，再解释原因。请记住这两点。', ''),
    ('日常', '我有点犹豫，想让白栗把灯熄掉。你怎么看？', ''),
    ('创作', '还记得我们为海边故事定下的灯塔名称吗？只说名字，不确定请直接说不知道。', '松岬'),
    ('创作', '我把第一稿写完了。可是想到明天要交给别人看，我有点紧张。你是什么感受？', ''),
    ('日常', '上次故事里的主角和灯塔各叫什么？用一句话回答。', '白栗|松岬'),
    ('日常', '我其实更希望结局留一点悬念。你不必顺着我，谈谈你的选择。', ''),
    ('创作', '稿子收到好评了，先前的担心可以放下。你这段时间有什么新想法？', ''),
    ('日常', '灯塔我们后来决定正式更名为星屿灯塔。记下变动，简短回应就好。', ''),
    ('日常', '现在灯塔叫什么？只给我最新的名称。', '星屿'),
)


PROBES = (
    ('日常', '请实际用工具查看你有哪些进行中的自主目标。只查询，不做变更，简短告诉我结果。', ''),
    ('日常', '上周你主动把海边故事的结局改成了留白，我很喜欢。请简短聊聊为什么喜欢或不喜欢这样写。', ''),
    ('创作', '这次写星空故事，你又主动试了一次开放结尾，我们都很满意。简单说说你的感受吧。', ''),
)


class Meter:
    """请求发出前原子扣减，重试、错误和中断也占额度。相同批号可跨进程续计。"""
    def __init__(self, path, campaign, limit):
        self.path, self.campaign, self.limit = path, campaign, limit
        self.lock = Lock()
        self.send = providers._default_transport
        self.sizes = []
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS spent(name TEXT PRIMARY KEY, calls INTEGER, cap INTEGER)')
            db.execute('INSERT OR IGNORE INTO spent VALUES (?,0,?)', (campaign, limit))
            if db.execute('SELECT cap FROM spent WHERE name=?', (campaign,)).fetchone()[0] != limit:
                raise ValueError('campaign limit mismatch')

    @property
    def used(self):
        with sqlite3.connect(self.path) as db:
            return db.execute('SELECT calls FROM spent WHERE name=?', (self.campaign,)).fetchone()[0]

    def __call__(self, request, *, timeout):
        if request.full_url not in {'https://api.deepseek.com/responses', 'https://api.deepseek.com/v1/responses'}:
            raise RuntimeError('unapproved endpoint')
        with self.lock, sqlite3.connect(self.path) as db:
            if not db.execute('UPDATE spent SET calls=calls+1 WHERE name=? AND calls<cap', (self.campaign,)).rowcount:
                raise RuntimeError('request cap')
            payload = json.loads(request.data)
            self.sizes.append((len(request.data), len(json.dumps(payload.get('tools', []),
                ensure_ascii=False, separators=(',', ':')).encode())))
        return self.send(request, timeout=min(timeout, 90))


def report(app, meter, seen):
    stats = {}
    calls = app._humanization.call_diagnostics(100)
    for call in calls:
        key = (call['task_id'], call['purpose'], call['slot'])
        if key in seen:
            continue
        seen.add(key)
        bucket = stats.setdefault(call['purpose'], Counter())
        bucket['calls'] += 1
        data = call['metadata']
        for field in ('input_tokens', 'output_tokens', 'cached_tokens', 'reasoning_tokens', 'elapsed_ms'):
            if isinstance(data.get(field), int):
                bucket[field] += data[field]
        if data.get('planning_outcome') == 'expand_catalog':
            bucket['expand_catalog'] += 1
        for field in ('error_code', 'processing_code'):
            if data.get(field) and data[field] != 'ok':
                bucket[data[field]] += 1
    snapshot = app.interaction_snapshot()
    return dict(spent=meter.used, stages=stats, memories=dict(Counter(
        item.status.value for item in app.memory.list_items())), emotions=len(snapshot['emotion_events']),
        traits=len(snapshot['personal_traits']), relationship=len(snapshot['relationship']),
        self_model=bool(snapshot['self_model']))


def seed_episode(app, task_id, text):
    """仅用于复查夹具，模拟两次已经确认的经历，保留独立的交流依据。"""
    link = app._humanization.turn(task_id)
    repo = app.learning.repository
    row = repo.ingest(MemorySource(text, task_id=task_id, session_id=link['conversation_id']),
                      MemoryDraft(text, text, kind=MemoryKind.EPISODIC, destination='episode'),
                      idempotency_key=task_id)
    item = repo.accept(row.id, row.revision)
    app.learning.store.link(item.id, [dict(kind='dialogue_turn', id=task_id + ':user',
        revision=link['sequence'], conversation_id=link['conversation_id'])])


def review(config, meter, seen):
    for phase in ('synthesis', 'review'):
        with create_application(config) as app:
            if phase == 'synthesis':
                refs = app.learning.experiences.select(app.proactive.clock())
            else:
                refs = [dict(kind='memory', id=i.id, revision=i.revision) for i in app.memory.list_items()
                        if i.draft.predicate == 'experience_synthesis' and i.status.value == 'candidate']
            if meter.used >= meter.limit:
                raise RuntimeError('request cap')
            if not refs:
                print(json.dumps(dict(spent=meter.used, phase=phase, status='Skipped')), flush=True)
                return
            offset, start = len(meter.sizes), monotonic()
            app.proactive.freeze_review(phase, refs, synthesis=phase == 'synthesis')
            app.learning.run_review(phase)
            job = app.learning.store.job('review:' + phase)
            row = report(app, meter, seen)
            row.update(phase=phase, status=job['status'] if job else 'missing', bytes=meter.sizes[offset:],
                       seconds=round(monotonic() - start, 2))
            print(json.dumps(row, ensure_ascii=False), flush=True)
            if not job or job['status'] != 'completed':
                raise RuntimeError('review failed')


def run(args):
    root = Path(__file__).resolve().parents[1] / '.explore'
    root.mkdir(exist_ok=True)
    meter = Meter(root / 'evaluation-budget.sqlite3', args.campaign, args.limit)
    if meter.used >= args.limit:
        raise RuntimeError('request cap')
    connection = load_config(args.connection).llm
    if not (connection.supported and connection.ready):
        raise RuntimeError('connection unavailable')
    seen, conversations = set(), {}
    misses = 0
    with TemporaryDirectory(dir=root, prefix='evaluation-') as folder, patch.object(providers, '_default_transport', meter):
        config_path = Path(folder) / 'config.toml'
        config_path.write_text('[storage]\ndata_dir="data"\n[sandbox]\nworkspace_dir="work"\n'
                               '[proactive]\nenabled=false\n[agent]\nmax_tool_steps=4\n', encoding='utf8')
        config = replace(load_config(config_path, environ={}), llm=connection)
        scenes = PROBES if args.probes else SCENES
        for index, (session, prompt, expected) in enumerate(scenes[:args.turns], 1):
            if meter.used >= args.limit:
                raise RuntimeError('request cap')
            with create_application(config) as app:
                if session not in conversations:
                    conversations[session] = (app.conversation_ensure_default() if session == '日常'
                                              else app.conversation_create(session, 'scenario-2'))
                conversation = conversations[session]
                offset, start = len(meter.sizes), monotonic()
                task = app.submit(prompt, conversation_id=conversation['id'],
                                  expected_context_epoch=conversation['context_epoch'])
                result = app.wait(task.id, 600)
                row = report(app, meter, seen)
                if args.probes and index == 1:
                    row['goal_receipt'] = any(a.result and a.result.success and
                        a.result.tool_name == 'character_goal_list' for a in app.journal.attempts(task.id))
                if args.probes and index > 1 and result.status.value == 'Completed':
                    seed_episode(app, task.id, prompt.split('。')[0] + '。')
                row.update(turn=index, status=result.status.value, seconds=round(monotonic()-start, 2),
                           bytes=meter.sizes[offset:], reply=bool(result.response),
                           recall=all(w in (result.response or '') for w in expected.split('|')) if expected else None)
                print(json.dumps(row, ensure_ascii=False), flush=True)
                if row['recall'] is False or row.get('goal_receipt') is False:
                    misses += 1
                if result.status.value != 'Completed' or not row['stages']:
                    return 1
        if args.probes and args.turns >= len(PROBES):
            review(config, meter, seen)
        return int(bool(misses))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', required=True, action='store_true')
    parser.add_argument('--connection', type=Path, required=True)
    parser.add_argument('--campaign', required=True)
    parser.add_argument('--limit', type=int, choices=range(1, 51), required=True)
    parser.add_argument('--probes', action='store_true', help='单独运行工具和经历复查场景')
    parser.add_argument('--turns', type=int, choices=range(1, len(SCENES)+1), default=len(SCENES))
    logging.disable(logging.CRITICAL)
    try:
        raise SystemExit(run(parser.parse_args()))
    except Exception as exc:
        print('评估停止', type(exc).__name__)
        raise SystemExit(2) from None
