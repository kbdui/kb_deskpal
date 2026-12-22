"""提供目标维护线索及完成依据。排序只用于分配有限上下文，不替角色作决定。"""
from datetime import datetime, timedelta
import json

from deskpal.work.resources import workspace_key
from deskpal.workflow.store import canonical


def overview(app, db):
    now = app.proactive.clock()
    current = workspace_key(app)
    cursor = app.proactive._meta('goal_visit_cursor')
    rows = db.execute("""SELECT g.*,
        (SELECT a.due_at FROM character_goal_step s JOIN attention a ON a.id=s.attention_id
            WHERE s.goal_id=g.id AND s.revision=g.revision AND a.status IN ('pending','running')
            ORDER BY a.due_at LIMIT 1) AS due_at
        FROM character_goal g WHERE g.status IN ('active','paused') AND NOT g.user_paused
        AND g.use_policy='cloud_allowed' ORDER BY g.id<=?,g.id""", (cursor,)).fetchall()
    visible = []
    for row in rows:
        age = now - datetime.fromisoformat(row['updated_at'])
        paused = row['status'] == 'paused'
        if paused and age < timedelta(days=7):
            continue
        recent = [r[0] for r in db.execute("""SELECT t.status FROM character_goal_step s
            JOIN attention_run r USING(attention_id) JOIN task t ON t.id=r.task_id
            WHERE s.goal_id=? AND t.use_policy='cloud_allowed' AND NOT t.scrubbed
            ORDER BY r.scheduled_at DESC,r.attempt DESC LIMIT 3""", (row['id'],))]
        flags = []
        if paused:
            flags.append('长期自行暂停')
        elif not row['due_at']:
            flags.append('未安排下一步')
        if not paused and age >= timedelta(days=7):
            flags.append('一周未更新目标')
        if sum(status in ('Failed','Uncertain','NeedsReview') for status in recent) >= 2:
            flags.append('近期多次未完成')
        if row['workspace_key'] != current:
            flags.append('工作区已更换，不能自动续做')
        entry = {k: row[k] for k in ('id','revision','title','status','due_at')}
        entry.update(review=flags, recent=recent)
        visible.append((entry, row))
    # 固定保留活跃目标全貌，长时间自行暂停的目标轮转。避免长标题挤掉其余事项。
    visible.sort(key=lambda pair: pair[0]['status'] == 'paused')
    chosen = visible[:10]
    if chosen:
        app.proactive._meta('goal_visit_cursor', chosen[-1][0]['id'])
    goals = [entry for entry, _ in chosen]
    for entry in goals:
        if len(entry['title'].encode()) > 128:
            entry['title'] = entry['title'][:30] + '…'
    for entry, row in sorted(chosen, key=lambda pair: not pair[0]['review']):
        for key in ('progress', 'next_action'):
            if row[key]:
                entry[key] = row[key]
                if len(canonical(goals).encode()) > 4600:
                    entry.pop(key)
    return dict(character_goals=goals, goal_counts=dict(
        active=sum(r['status'] == 'active' for r in rows),
        paused=sum(r['status'] == 'paused' for r in rows)))


def completion(db, goal_id, task_id, mode, prefix):
    """只核对目标实际执行过的操作，不为作品质量背书。"""
    if mode == 'reflection':
        return dict(status='自我评价')
    if mode not in ('creation', 'operation', 'research'):
        return dict(status='成果待核实')
    rows = db.execute("""SELECT a.result FROM character_goal_step s
        JOIN attention_run r USING(attention_id) JOIN task t ON t.id=r.task_id
        JOIN attempt a ON a.task_id=t.id
        WHERE s.goal_id=? AND t.use_policy='cloud_allowed' AND t.scrubbed=0
        AND (t.status='Completed' OR t.id=?) AND a.status='Succeeded'
        AND json_extract(a.result,'$.success')=1 AND json_extract(a.result,'$.outcome')='known'
        ORDER BY t.created_at DESC,a.step_index DESC LIMIT 64""", (goal_id, task_id))
    from deskpal.agent.capabilities import WORKSPACE_EDITS
    for row in rows:
        receipt = json.loads(row[0])
        tool = receipt['tool_name']
        path = (receipt.get('output') or {}).get('path') if isinstance(receipt.get('output'), dict) else None
        if mode == 'research' and tool in ('read_document','read_text','analyze_table','search_documents'):
            return dict(status='有资料操作回执', tool=tool)
        if tool in WORKSPACE_EDITS and isinstance(path, str) and path.replace('\\','/').startswith(prefix):
            if mode == 'operation' or (mode == 'creation' and tool in ('write_text','python_to_file','create_document','plot_chart')):
                return dict(status='有操作回执', tool=tool, path=path)
    return dict(status='成果待核实')
