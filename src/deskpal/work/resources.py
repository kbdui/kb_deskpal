"""阶段只持有受管资源的引用。读取时重新核对任务、会话、权限和原始回执。"""
from hashlib import sha256
from typing import Any

from deskpal.conversation.attachments import workspace_files
from deskpal.conversation.exchanges import user_text
from deskpal.llm.budget import page
from deskpal.workflow.models import WorkflowBlocked
from deskpal.workflow.store import canonical


def workspace_key(app: Any) -> str:
    return sha256(str(app.core.workspace_dir).encode()).hexdigest()


def capture(db, attention: str, task: str) -> None:
    db.execute("""INSERT INTO work_resource SELECT ?,'upload',id FROM chat_upload
        WHERE task_id=? AND mime=''""", (attention, task))
    db.execute("""INSERT INTO work_resource SELECT ?,'receipt',id FROM attempt
        WHERE task_id=? AND status IN ('Succeeded','Failed') AND json_extract(result,'$.outcome')='known'
        AND json_extract(result,'$.tool_name') NOT IN ('tool_result_page','work_history','work_checkpoint',
            'memory_search','role_read','topic_list','attention_list','task_list','reflection_record',
            'character_goal_list','character_goal_create','character_goal_update','character_goal_status')""",
        (attention, task))
    db.executemany("INSERT INTO work_resource VALUES(?,'artifact',?)",
                   [(attention, item['id']) for item in workspace_files(db, task)])


def work_for(db, attention: str):
    return db.execute("""SELECT w.*,s.number,s.progress,c.source_task FROM work_stage s
        JOIN work_item w USING(root_task) JOIN work_checkpoint c USING(attention_id)
        WHERE s.attention_id=?""", (attention,)).fetchone()


def live(db, work, app: Any, task: str = '') -> bool:
    """任何环节失效都停止复用，绝不降级到默认会话或另一个同名文件。"""
    if work['workspace_key'] != workspace_key(app):
        return False
    root = work['root_task']
    link = db.execute("""SELECT r.conversation_id,r.epoch FROM turn_ref r JOIN conversation c
        ON c.id=r.conversation_id AND c.context_epoch=r.epoch WHERE r.task_id=?
        AND c.archived_at IS NULL AND c.deleted_at IS NULL""", (root,)).fetchone()
    if not link:
        return False
    if task and not db.execute("SELECT 1 FROM turn_ref WHERE task_id=? AND conversation_id=? AND epoch=?",
                               (task, *link)).fetchone():
        return False
    count = db.execute("""SELECT count(*) FROM work_stage s JOIN work_checkpoint k USING(attention_id)
        JOIN task t ON t.id=k.source_task JOIN turn_ref r ON r.task_id=t.id JOIN privacy_control p ON p.id=1
        WHERE s.root_task=? AND s.number<=? AND r.conversation_id=? AND r.epoch=?
        AND t.status='Completed' AND t.scrubbed=0 AND t.cancel_requested=0 AND p.blocked=0
        AND t.privacy_epoch=p.epoch AND r.privacy_epoch=p.epoch AND t.use_policy='cloud_allowed'
        AND NOT EXISTS(SELECT 1 FROM task_amendment a WHERE a.task_id=t.id AND a.consumed_round IS NULL)
        AND NOT EXISTS(SELECT 1 FROM audit_outbox e WHERE e.task_id=t.id AND e.event='tool_authorization_rejected')
        AND NOT EXISTS(SELECT 1 FROM attempt a WHERE a.task_id=t.id
            AND (a.status NOT IN ('Succeeded','Failed') OR json_extract(a.result,'$.outcome') IS NOT 'known'))""",
        (root, work['number'], *link)).fetchone()[0]
    return count == work['number']


def current(db, app: Any, task: str):
    row = db.execute("""SELECT a.id FROM attention_run r JOIN attention a ON a.id=r.attention_id
        AND a.task_id=r.task_id WHERE r.task_id=? AND a.status='running'""", (task,)).fetchone()
    work = work_for(db, row[0]) if row else None
    if work and not live(db, work, app, task):
        raise WorkflowBlocked('原工作资料、会话或工作区发生变化，不能继续使用。')
    return work


def upload_owner(db, app: Any, task: str, name: str) -> str:
    work = current(db, app, task)
    if not work:
        return task
    owners = db.execute("""SELECT u.task_id FROM work_stage s JOIN work_resource r USING(attention_id)
        JOIN work_checkpoint k USING(attention_id) JOIN chat_upload u ON u.id=r.resource_id AND u.task_id=k.source_task
        WHERE s.root_task=? AND s.number<=? AND r.kind='upload' AND u.name=? AND u.mime=''
        UNION ALL SELECT task_id FROM chat_upload WHERE task_id=? AND name=? AND mime='' LIMIT 2""",
        (work['root_task'], work['number'], name, task, name)).fetchall()
    if len(owners) != 1:
        raise ValueError('工作中没有唯一匹配的附件。')
    return owners[0][0]


def _stage(db, work, number: int):
    row = db.execute("""SELECT s.attention_id,s.progress,k.source_task,a.goal FROM work_stage s
        JOIN work_checkpoint k USING(attention_id) JOIN attention a ON a.id=s.attention_id
        WHERE s.root_task=? AND s.number=? AND s.number<=?""", (work['root_task'], number, work['number'])).fetchone()
    if not row:
        raise ValueError('只能读取当前工作已交接的阶段。')
    return row


def receipt(app: Any, task: str, number: int, call_id: str):
    with app.store.read_connection() as db:
        app.store.check_privacy(db, task)
        work = current(db, app, task)
        if not work:
            return []
        row = _stage(db, work, number)
        allowed = {r[0] for r in db.execute("SELECT resource_id FROM work_resource WHERE attention_id=? AND kind='receipt'",
                                          (row['attention_id'],))}
        return [s.result for s in app.journal.attempts(row['source_task'])
                if s.id in allowed and s.result and s.result.call_id == call_id]


def _inventory(db, row) -> dict:
    attempts = db.execute("""SELECT a.id,json_extract(a.result,'$.tool_name') AS tool,
        json_extract(a.result,'$.call_id') AS call_id,a.status,
        CASE WHEN f.resource_id IS NOT NULL THEN json_extract(a.result,'$.output.path') END AS artifact
        FROM work_resource r JOIN attempt a ON a.id=r.resource_id AND a.task_id=?
        LEFT JOIN work_resource f ON f.attention_id=r.attention_id AND f.kind='artifact' AND f.resource_id=a.id
        WHERE r.attention_id=? AND r.kind='receipt' ORDER BY a.step_index""",
        (row['source_task'], row['attention_id']))
    uploads = [r[0] for r in db.execute("""SELECT u.name FROM work_resource r JOIN chat_upload u ON u.id=r.resource_id
        WHERE r.attention_id=? AND r.kind='upload'""", (row['attention_id'],))]
    return dict(progress=row['progress'], next_step=row['goal'], uploads=uploads,
                receipts=[dict(tool=a['tool'], call_id=a['call_id'], status=a['status'],
                               **({'artifact': a['artifact']} if a['artifact'] else {})) for a in attempts])


def _request(db, task: str) -> str:
    text = db.execute("SELECT request FROM task WHERE id=?", (task,)).fetchone()[0]
    amendments = [row[0] for row in db.execute("SELECT content FROM task_amendment WHERE task_id=? ORDER BY sequence", (task,))]
    return '\n\n'.join([user_text(db, task, text), *amendments])


def history(app: Any, task: str, stage: int, offset: int = 0, limit: int = 3000) -> dict:
    with app.store.read_connection() as db:
        app.store.check_privacy(db, task)
        work = current(db, app, task)
        if not work:
            raise ValueError('当前任务没有工作交接记录。')
        row = _stage(db, work, stage)
        return page(canonical(dict(request=_request(db, row['source_task']), **_inventory(db, row))), offset, limit)


def basis(db, work) -> str:
    """先保留验收条件和交接，再整项加入资料。长正文可分页，避免截掉否定词。"""
    row = _stage(db, work, work['number'])
    data = dict(origin=work['origin'], completed_stage=work['number'], criteria=work['criteria'],
                progress=work['progress'], history='work_history(stage) 可核对各阶段完整要求和回执目录，原始要求在阶段1。',
                uploads=[r[0] for r in db.execute("""SELECT u.name FROM work_resource r JOIN work_stage s USING(attention_id)
                    JOIN chat_upload u ON u.id=r.resource_id WHERE s.root_task=? AND s.number<=? AND r.kind='upload'""",
                    (work['root_task'], work['number']))])
    def fits() -> bool:
        return len(canonical(dict(work=data, grants_permission=False)).encode()) <= 8192
    if len(canonical(data['uploads']).encode()) > 2400:
        data['uploads'] = '请按阶段用 work_history 核对完整附件清单'
    original = _request(db, work['root_task'])
    if work['number'] > 1:
        changes = [r[0] for r in db.execute("""SELECT m.content FROM task_amendment m
            JOIN work_checkpoint k ON k.source_task=m.task_id WHERE k.root_task=? AND k.stage BETWEEN 2 AND ?
            ORDER BY k.stage,m.sequence""", (work['root_task'], work['number']))]
        if changes:
            data['additional_requirements'] = changes
            if not fits():
                data.pop('additional_requirements')
                data['read_amended_stages'] = [r[0] for r in db.execute("""SELECT DISTINCT k.stage FROM task_amendment m
                    JOIN work_checkpoint k ON k.source_task=m.task_id WHERE k.root_task=? AND k.stage BETWEEN 2 AND ?
                    ORDER BY k.stage""", (work['root_task'], work['number']))]
    data['original_request'] = original
    if not fits():
        del data['original_request']
        data['read_original_first'] = True
    if work['topic_id']:
        topic = db.execute("""SELECT id,title,revision,origin,question FROM interest_topic
            WHERE id=? AND status='active' AND use_policy='cloud_allowed'""", (work['topic_id'],)).fetchone()
        if topic:
            data['topic'] = dict(topic)
            if not fits():
                data.pop('topic')
    data['recent_receipts'] = []
    for item in reversed(_inventory(db, row)['receipts']):
        data['recent_receipts'].append(item)
        if not fits():
            data['recent_receipts'].pop()
            break
    data['recent_receipts'].reverse()
    if not fits():
        data.pop('recent_receipts')
        data.pop('original_request', None)
        data['read_original_first'] = True
    if not fits() and 'additional_requirements' in data:
        data.pop('additional_requirements')
        data['read_amended_stages'] = list(range(2, work['number'] + 1))
    return canonical(dict(work=data, grants_permission=False))
