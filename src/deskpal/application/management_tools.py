"""可信内部管理适配。仍经 Tool Manager 校验参数、权限和实际回执。"""
from collections.abc import Mapping
from dataclasses import asdict
from hashlib import sha256
from deskpal.workflow.store import canonical
from deskpal.workflow.models import WorkflowBlocked
from typing import Any

from deskpal.proactive import management as attention
from deskpal.agent.capabilities import BACKGROUND_TOOLS
from deskpal.tools.models import PermissionLevel, ToolContext, ToolResult, ToolSpec


class ManagementTool:
    def __init__(self, app: Any, name: str, description: str, properties: dict[str, Any], required: list[str]) -> None:
        self.app, self.name = app, name
        self.spec = ToolSpec(name, description, {"type": "object", "properties": properties,
            "required": required, "additionalProperties": False},
            PermissionLevel.CONFIRM if name == "role_update" else PermissionLevel.AUTOMATIC,
            contract_version="2" if name == "role_update" else "1")

    def execute(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        app = self.app
        output: dict[str, Any]
        origin = app.execution.resolve(context.task_id).origin
        if origin == 'proactive' and self.name not in BACKGROUND_TOOLS:
            raise WorkflowBlocked('Proactive work cannot impersonate explicit user management intent')
        command = 'tool:' + sha256(canonical([context.task_id, self.name, dict(arguments)]).encode()).hexdigest()
        if self.name == 'reflection_record':
            from deskpal.proactive.reflection import record
            output = record(app, context.task_id, arguments['topic'], arguments['content'], arguments['reason'])
        elif self.name == 'notification_status':
            output = app.notification_policy.snapshot()
        elif self.name == 'work_history':
            from deskpal.work.resources import history
            output = history(app, context.task_id, **arguments)
        elif self.name == 'tool_result_page':
            from deskpal.llm.budget import page
            if 'stage' in arguments:
                from deskpal.work.resources import receipt
                matches = receipt(app, context.task_id, arguments['stage'], arguments['call_id'])
            else:
                matches = [a.result for a in app.journal.attempts(context.task_id)
                           if a.result and a.result.call_id == arguments['call_id']]
                search = app.journal.web_search_result(context.task_id)
                if search and search.call_id == arguments['call_id']:
                    matches.append(search)
            if len(matches) != 1 or matches[0].output == {'output_omitted': True}:
                return ToolResult(False, error='当前任务没有可读取的唯一回执，请重新核对编号。')
            output = page(canonical(matches[0].output), arguments.get('offset', 0), arguments.get('limit', 3000))
        elif self.name == 'task_list':
            from deskpal.tasks.models import TaskStatus
            page = app.tasks.page_summaries(statuses=(TaskStatus(arguments.get('status', 'Paused')),), limit=20)
            items = []
            for row in page['items']:
                task = app.tasks.get(row['id'])
                if task is None or task.id == context.task_id:
                    continue
                policy = app.tasks.task_use_policy(task.id)
                if app.config.llm.is_cloud and policy == 'local_only':
                    continue
                items.append(dict(id=task.id, status=task.status.value, description=task.request[:160], pause_control=app.task_control.snapshot(task.id)))
            output = dict(items=items, has_more=page['has_more'])
        elif self.name == "memory_search":
            bundle = app._memory_runtime.retrieve(arguments["query"])
            app.journal.set_dependencies(context.task_id, bundle.revisions)
            app.core.track_memory(context.task_id, bundle.revisions)
            app._interaction.admit_tool_memories(context.task_id, bundle.revisions)
            output = {"items": [{"id": item.id, "content": item.content} for item in bundle.records],
                      "revisions": [list(ref) for ref in bundle.revisions]}
        elif self.name == "role_read":
            turn = app._humanization.turn(context.task_id)
            output = app.core.companion_runtime.context(turn["conversation_id"], turn["epoch"], context.task_id,
                                                       allow_restricted=not app.config.llm.is_cloud)
        elif self.name == "role_update":
            runtime = app.core.companion_runtime
            before = runtime.interaction_snapshot()
            # 每份实际操作各自去重；同一任务内的新修改不能共用旧修改的回执。
            runtime.command("character_card", text=arguments["text"], expected_revision=arguments["expected_revision"],
                            command_id=command, use_policy=app._humanization.task_policy(context.task_id))
            snapshot = runtime.interaction_snapshot()
            changed = before["character_card"] != snapshot["character_card"]
            matches = snapshot["character_card"]["text"] == arguments["text"].strip()
            output = {"revision": snapshot["revision"], "character_card": snapshot["character_card"],
                      "status": "saved" if changed else "unchanged" if matches else "previously_applied", "changed": changed,
                      "message": ("角色卡已保存，不要再次执行本次修改。" if changed else
                                  "角色卡已经是所要求的内容，无需再次修改。" if matches else
                                  "本次修改此前已受理，当前角色卡后来已有变化；没有重放旧修改，请以返回的当前正文为准。")}
        elif self.name == 'notification_control':
            output = app.notification_control(arguments['kind'], arguments['paused'], command, arguments.get('until_at'))
        elif self.name in {'task_pause', 'task_continue'}:
            target = arguments['task_id']
            if self.name == 'task_continue' and target == context.task_id:
                raise ValueError('Current task is already executing')
            result = app.pause_task(target, command) if self.name == 'task_pause' else app.continue_task(target, command)
            output = dict(task_id=result.id, status=result.status.value, pause_control=app.task_control.snapshot(target))
        elif self.name.startswith('character_goal_'):
            from deskpal.proactive import pursuits
            try:
                output = pursuits.execute(app, context.task_id, self.name, **arguments)
            except attention.AttentionConflict as exc:
                return ToolResult(False, error=str(exc), tool_name=self.name)
        elif self.name == 'work_checkpoint':
            from deskpal.proactive.continuation import checkpoint
            output = checkpoint(app, context.task_id, **arguments)
        elif self.name in ('topic_save', 'topic_list'):
            from deskpal.proactive import topics
            output = (topics.page(app, task_id=context.task_id, **arguments) if self.name == 'topic_list' else
                      topics.save(app, context.task_id, **arguments))
        elif self.name == 'attention_schedule':
            interval = arguments.get('repeat_hours')
            identity = app.proactive.schedule(context.task_id, arguments['goal'], arguments['reason'], arguments['due_at'],
                arguments.get('mode', 'chat'), repeat_hours=interval)
            output = dict(id=identity, status='scheduled', repeat_hours=interval)
        elif self.name in {'attention_list', 'attention_update', 'attention_end'}:
            try:
                if self.name == 'attention_list':
                    output = attention.active(app.proactive, **arguments)
                else:
                    output = attention.change(app.proactive, context.task_id, user=origin == 'user',
                                              end=self.name == 'attention_end', **arguments)
            except attention.AttentionConflict as exc:
                return ToolResult(False, error=str(exc), tool_name=self.name)
        elif self.name == "task_cancel":
            if arguments["task_id"] == context.task_id:
                raise ValueError("Use the task cancellation control for the current task")
            output = asdict(app.cancel_task(arguments["task_id"], command_id=command))
            output["status"] = output["status"].value
            output["created_at"] = output["created_at"].isoformat()
            output["updated_at"] = output["updated_at"].isoformat()
        else:
            raise ValueError("Unsupported management operation")
        return ToolResult(True, output, tool_name=self.name)


def management_tools(app: Any) -> tuple[ManagementTool, ...]:
    text = {"type": "string", "minLength": 1, "maxLength": 8192}
    identity = {"type": "string", "minLength": 1, "maxLength": 200}
    revision = {"type": "integer", "minimum": 1}
    goal_text = {'type':'string', 'minLength':1, 'maxLength':300}
    goal_fields = dict(title=identity, motivation=goal_text, success_criteria=goal_text, next_action=goal_text)
    target = dict(id=identity, revision=revision, decision_reason=goal_text)
    return (
        ManagementTool(app, 'character_goal_list', '查看自主目标，默认进行中。按 id 可核对单个目标。',
            {'id':identity, 'status':{'type':'string','enum':['active','paused','completed','abandoned']},
             'offset':{'type':'integer','minimum':0}}, []),
        ManagementTool(app, 'character_goal_create', '形成自己的目标，可关联角色 topic_id。due_at 带时区，30天内，默认一天后。勿替用户委托登记。',
            dict(goal_fields, topic_id=identity, due_at=identity), list(goal_fields)),
        ManagementTool(app, 'character_goal_update', '根据真实结果记录 progress、调整目标。重新安排下一步，due_at 默认一天后。勿与 work_checkpoint 重复安排。',
            dict(target, **goal_fields, progress=goal_text, due_at=identity), list(target)),
        ManagementTool(app, 'character_goal_status', '暂停、恢复、完成或放弃自主目标。完成须写 progress 和 completion_kind，创作、操作和研究由宿主另核回执。仅恢复时可指定 due_at。',
            dict(target, status={'type':'string','enum':['paused','active','completed','abandoned']},
                 completion_kind={'type':'string','enum':['reflection','creation','operation','research']},
                 progress=goal_text, due_at=identity), [*target,'status']),
        ManagementTool(app, 'work_checkpoint', '确需分阶段时单独登记已有进展 progress、下一步 remaining。首次可给验收条件 criteria 和已有 topic_id。成功收尾后自动回原会话，权限重新检查。不要用于周期或普通回访。',
            {**{name: {'type':'string','minLength':1,'maxLength':700} for name in ('progress','remaining')},
             'criteria':{'type':'string','minLength':1,'maxLength':300}, 'topic_id':identity}, ['progress','remaining']),
        ManagementTool(app, 'work_history', '仅续办中可用。按阶段号读原要求、补充与实际回执目录，阶段从1开始。用 tool_result_page(stage,call_id) 查详情。',
            {'stage': revision, 'offset': {'type':'integer','minimum':0}, 'limit':{'type':'integer','minimum':1,'maximum':8000}}, ['stage']),
        ManagementTool(app, 'topic_list', '查看角色持续主题，默认仅活跃主题。主题不授予操作权限。',
            {'status': {'type':'string','enum':['active','paused','ended']}, 'offset': {'type':'integer','minimum':0}}, []),
        ManagementTool(app, 'topic_save', '保存有持续价值的主题，不记录推理。新建提供 title、origin 和 motivation，更新提供 id、revision 和变化字段。用户委托新建或改状态须引用当前用户原话 user_quote。next_action 为下一步设想，仅同时给出带时区 due_at 才安排续想。自由思考中要先用 reflection_record 保存实际依据。',
            {'id':identity, 'revision':revision, 'origin':{'type':'string','enum':['user','character']},
             'status':{'type':'string','enum':['active','paused','ended']}, 'title':identity, 'due_at':identity,
             **{name:{'type':'string','maxLength':400} for name in
                ('understanding','progress','question','motivation','next_action','user_quote')}}, []),
        ManagementTool(app, 'tool_result_page', '按 call_id 分段读取本任务工具输出，查同一工作先前阶段另传 stage。offset 按字符计。',
            {'call_id': identity, 'stage': revision, 'offset': {'type':'integer','minimum':0},
             'limit':{'type':'integer','minimum':1,'maximum':8000}}, ['call_id']),
        ManagementTool(app, 'task_list', '查找当前档案的实际任务编号与状态，用于理解用户要求暂停或继续哪项任务；默认列已暂停，目标不明确时询问用户', {'status': {'type':'string','enum':['Created','Planning','Running','Waiting','AwaitingInput','Paused']}}, []),
        ManagementTool(app, 'notification_status', '查看主动聊天与提醒各自的暂停状态及恢复时间', {}, []),
        ManagementTool(app, 'notification_control', '按用户明确要求暂停或恢复主动聊天(chat)或提醒(reminder)，until_at为带时区的恢复时间；两种范围分别设置，不修改日程', {'kind': {'type':'string','enum':['chat','reminder']}, 'paused': {'type':'boolean'}, 'until_at': {'type':'string'}}, ['kind','paused']),
        ManagementTool(app, 'task_pause', '按用户要求暂停指定任务；正在暂停不代表立即中断，当前任务也可请求暂停', {'task_id': identity}, ['task_id']),
        ManagementTool(app, 'task_continue', '按用户明确要求继续指定已暂停任务，不代表授权或重做已完成操作', {'task_id': identity}, ['task_id']),
        ManagementTool(app, 'reflection_record', '主动任务记录值得保留的一份内部思考成果：topic主题、content简短结论、reason依据及不确定性。不是聊天或外部事实，不保存推理过程；可随后quiet。每任务至多一份，记忆采用以反馈学习回执为准', {'topic':text, 'content':text, 'reason':text}, ['topic','content','reason']),
        ManagementTool(app, 'attention_schedule', '安排后续关注。mode=internal 内部维护，chat 主动跟进，reflection 续想。首次时间用带时区的 due_at。用户明确委托持续跟踪时，使用 chat 并设置 repeat_hours，程序每隔这些小时自动续跑；无指定周期先询问。一次性跟进省略 repeat_hours。',
            {'goal':text, 'reason':text, 'due_at':identity, 'mode':{'type':'string','enum':['internal','chat','reflection']},
             'repeat_hours': {'type': 'integer', 'minimum': 1, 'maximum': 720}}, ['goal','reason','due_at']),
        ManagementTool(app, 'attention_list', '查看未结束的主动关注，含复查、续想和周期跟进。可用 query 按目标或理由的关键词查找，续页将 next_offset 传给 offset。',
            {'offset': {'type': 'integer', 'minimum': 0}, 'query': identity}, []),
        ManagementTool(app, 'attention_update', '调整待处理关注，沿用查询到的 id 和 revision，只填变化字段。due_at 带时区。改动周期委托须用 user_quote 引用本轮用户明确要求的原话，repeat_hours 为间隔小时数，按需同时改下次时间。',
            {'id': identity, 'revision': identity, 'goal': text, 'reason': text, 'due_at': identity, 'user_quote': text,
             'repeat_hours': {'type': 'integer', 'minimum': 1, 'maximum': 720}}, ['id', 'revision']),
        ManagementTool(app, 'attention_end', '结束指定关注，保留历史。传查询到的 id 和 revision。只有主动执行时可省略两者结束本轮自身并 quiet。停止后续周期须用 user_quote 引用本轮用户明确要求的原话。',
            {'id': identity, 'revision': identity, 'user_quote': text}, []),
        ManagementTool(app, "memory_search", "检索当前角色记忆及真实编号、版本；写入、更正和遗忘统一交给后续记忆整理", {"query": text}, ["query"]),
        ManagementTool(app, "role_read", "读取角色卡、相处习惯与状态；修改角色卡使用返回对象最外层 revision，而非 character_card.revision", {}, []),
        ManagementTool(app, "role_update", "仅在用户明确要求修改角色卡或角色身份时使用，执行前需用户授权；先 role_read，expected_revision 取最外层 revision。相处习惯调整由反馈学习处理，不要复制进角色卡；成功后不要重复调用", {"text": text, "expected_revision": revision}, ["text", "expected_revision"]),
        ManagementTool(app, "task_cancel", "取消指定其它任务的后续步骤，不撤销已经完成的操作", {"task_id": identity}, ["task_id"]),
    )
