"""任务身份只由宿主持久记录还原。这里不保存授权、人格文本或模型的判断。"""

from dataclasses import dataclass, field
from hashlib import sha256
import json
import sqlite3
from typing import Literal

from .models import WorkflowBlocked


DESKTOP_USER = "用户从桌面提交"
TaskOrigin = Literal['user', 'proactive', 'plugin']


class ActionDenied(ValueError):
    """可以向模型说明的未执行结果，不能转换成桌面审批。"""


@dataclass(frozen=True)
class ChannelContext:
    plugin_id: str
    channel: str
    account_id: str
    principal_id: str
    conversation_id: str
    conversation_kind: str
    work_id: str = ''
    trigger: str = 'message'
    delivery: str = 'tools'

    @property
    def session_id(self) -> str:
        return f'plugin:{self.plugin_id}:{self.account_id}:{self.conversation_id}'


@dataclass(frozen=True)
class ExecutionContext:
    task_id: str
    origin: TaskOrigin
    basis: str = field(default='current user request', repr=False)
    conversation_id: str = ''
    epoch: int = 0
    channel: ChannelContext | None = field(default=None, repr=False)
    attention_id: str = ''
    method: str = ''
    root_task: str = ''
    work_origin: str = ''
    stage: int = 0
    goal_id: str = ''
    goal_revision: int = 0
    root_is_desktop: bool = False

    @property
    def desktop(self) -> bool:
        return self.origin == 'user' and self.basis == DESKTOP_USER

    @property
    def free_reflection(self) -> bool:
        if self.origin != 'proactive' or self.goal_id:
            return False
        try:
            data = json.loads(self.basis)
        except ValueError:
            return False
        return isinstance(data, dict) and data.get('opportunity') == 'free'

    @property
    def tool_delivery(self) -> bool:
        return self.channel is not None and self.channel.delivery == 'tools'

    def origin_record(self) -> dict[str, str]:
        """沿用旧的规划与回放格式，不向模型扩散工作区权限和其他内部字段。"""
        result = {'kind': self.origin, 'basis': self.basis}
        if self.channel:
            result.update(plugin_id=self.channel.plugin_id, principal_id=self.channel.principal_id)
        return result


def read_channel(db: sqlite3.Connection, task_id: str) -> ChannelContext | None:
    row = db.execute(
        "SELECT items,digest FROM context_snapshot WHERE task_id=? AND purpose='plugin_execution'",
        (task_id,),
    ).fetchone()
    if not row:
        return None
    if sha256(row[0].encode()).hexdigest() != row[1]:
        raise WorkflowBlocked('渠道任务上下文校验失败')
    try:
        return ChannelContext(**json.loads(row[0]))
    except (TypeError, ValueError) as exc:
        raise WorkflowBlocked('渠道任务上下文无效') from exc


def resolve_execution(db: sqlite3.Connection, task_id: str) -> ExecutionContext:
    """在同一个读锁内还原。有目标的续办同时保留两层归属，不能相互覆盖。"""
    channel = read_channel(db, task_id)
    if channel:
        return ExecutionContext(task_id, 'plugin', '受管插件渠道事件',
                                conversation_id=channel.session_id, channel=channel)
    row = db.execute(
        """SELECT o.kind,o.basis,t.conversation_id,t.epoch
           FROM (SELECT ? AS task_id) seed LEFT JOIN task_origin o USING(task_id)
           LEFT JOIN turn_ref t USING(task_id)""", (task_id,),
    ).fetchone()
    # 一次性请求用 single:<任务号> 关联内部记录，没有可发布的持久聊天会话。
    identity = row['conversation_id'] or ''
    turn = dict(conversation_id='' if identity == 'single:' + task_id else identity, epoch=row['epoch'] or 0)
    if row['kind'] is None:
        return ExecutionContext(task_id, 'user', **turn)
    if row['kind'] == 'user':
        return ExecutionContext(task_id, 'user', row['basis'], **turn)
    if row['kind'] != 'proactive':
        raise WorkflowBlocked('无法确定任务来源')
    run = db.execute(
        """SELECT r.attention_id,a.method,s.root_task,w.origin,s.number,g.goal_id,g.revision,
                  o.kind AS root_kind,o.basis AS root_basis
           FROM attention_run r LEFT JOIN attention a ON a.id=r.attention_id
           LEFT JOIN work_stage s USING(attention_id) LEFT JOIN work_item w USING(root_task)
           LEFT JOIN task_origin o ON o.task_id=w.root_task
           LEFT JOIN character_goal_step g USING(attention_id) WHERE r.task_id=?""", (task_id,),
    ).fetchone()
    if not run:
        return ExecutionContext(task_id, 'proactive', row['basis'], **turn)
    return ExecutionContext(
        task_id, 'proactive', row['basis'], **turn, attention_id=run['attention_id'],
        method=run['method'] or '', root_task=run['root_task'] or '', work_origin=run['origin'] or '',
        stage=run['number'] or 0, goal_id=run['goal_id'] or '', goal_revision=run['revision'] or 0,
        root_is_desktop=run['root_kind'] == 'user' and run['root_basis'] == DESKTOP_USER,
    )
