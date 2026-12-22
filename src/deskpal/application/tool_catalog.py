"""Read-only trusted metadata over the live registry; never execute a tool."""

from collections.abc import Mapping
from dataclasses import asdict
from hashlib import sha256
from typing import Any

from deskpal.tools.ports import ToolManager
from deskpal.workflow.store import canonical


# Presentation only. Presence comes exclusively from list_tools(), not this map.
_DISPLAY = {
    'qq_send': ('回复 QQ 会话', 'qq', '仅向当前预先授权的 QQ 会话发送文字，支持分条回执'),
    'qq_history': ('查看 QQ 会话记录', 'qq', '只读取当前 QQ 私聊或群聊的实际记录'),
    'qq_memory_search': ('查询 QQ 人物与约定', 'qq', '读取插件内有来源的长期人物认知和相处约定'),
    'qq_host_memory_search': ('查询角色主体记忆', 'qq', '按相关性读取同一角色的私人记忆，由模型判断当前场景的披露'),
    'qq_schedule_followup': ('安排 QQ 后续跟进', 'qq', '登记当前会话的内部复查或预先授权的主动聊天'),
    'qq_cancel_followup': ('取消 QQ 后续跟进', 'qq', '取消当前会话的后续工作，保留已发送的消息'),
    'work_checkpoint': ('登记阶段进度', 'agent', '记录进展并安排下一阶段'),
    'work_history': ('查阅工作进度', 'agent', '在同一工作内按阶段核对委托和回执'),
    'topic_list': ('查看持续主题', 'agent', '查看兴趣与长期项目'),
    'character_goal_list': ('查看自主目标', 'agent', '查看角色自己的目标与进展'),
    'character_goal_create': ('形成自主目标', 'agent', '记录动机、完成条件和下一步'),
    'character_goal_update': ('调整自主目标', 'agent', '根据实际结果调整方向和进度'),
    'character_goal_status': ('管理自主目标', 'agent', '暂停、恢复、完成或放弃自己的目标'),
    'topic_save': ('维护持续主题', 'agent', '记录进展、疑问和续想'),
    'tool_result_page': ('读取执行结果', 'agent', '分段读取本次任务的工具回执'),
    'task_list': ('查看任务', 'agent', '查找实际任务与暂停状态'),
    'task_pause': ('暂停任务', 'agent', '在下一次模型判断前暂停指定任务'),
    'task_continue': ('继续任务', 'agent', '继续同一任务，保留已完成操作'),
    'task_cancel': ('取消任务', 'agent', '停止后续步骤，保留已完成操作'),
    'notification_status': ('查看通知状态', 'agent', '查看主动聊天和提醒控制'),
    'notification_control': ('调整通知', 'agent', '分别暂停或恢复主动聊天与提醒'),
    'attention_schedule': ('安排后续关注', 'agent', '有理由地安排后续复查'),
    'attention_list': ('查看主动关注', 'agent', '查找待处理和进行中的关注事项'),
    'attention_update': ('调整主动关注', 'agent', '调整关注内容、理由、下次时间或周期'),
    'attention_end': ('结束主动关注', 'agent', '结束已处理或不再适用的关注，保留历史'),
    'reflection_record': ('记录自主思考', 'agent', '保存角色的简短思考成果，供学习与后续探索使用'),
    'memory_search': ('检索记忆', 'agent', '查找当前角色的相关记忆'),
    'memory_remember': ('保存记忆', 'agent', '保存用户明确要求记住的内容'),
    'memory_correct': ('更正记忆', 'agent', '修正已有理解'),
    'memory_forget': ('遗忘记忆', 'agent', '遗忘及清理相关副本'),
    'role_read': ('读取角色资料', 'agent', '查看当前角色卡与修订'),
    'role_update': ('修改角色卡', 'agent', '按用户明确要求修改角色卡'),
    "echo": ("回显文本", "general", "返回指定文本"),
    "time": ("当前时间", "general", "读取当前 UTC 时间"),
    "deepseek_web_search": ("联网搜索", "general", "DeepSeek 模型内完成的公开网页搜索"),
    "read_text": ("读取文本", "files", "读取工作区 UTF-8 文件"),
    "read_document": ("阅读文档", "files", "按章节、页码或单元格阅读 Word、PDF 和 Excel，支持原文定位"),
    "search_documents": ("检索文档正文", "files", "按关键词查找工作区内多份文档中的相关段落和数据"),
    "run_python": ("受限 Python 计算", "files", "独立执行计算或分析指定文本，只返回打印结果"),
    "analyze_table": ("分析表格", "files", "统计工作区文件或本轮表格附件中的各列数据"),
    "plot_chart": ("绘制图表", "files", "生成折线图、柱状图或散点图，保存为 PNG 并在聊天中展示"),
    "create_document": ("生成文档", "files", "在工作区新建包含正文、数据表和图表的 Word、Excel 或 PDF 文件"),
    "python_to_file": ("用 Python 生成文件", "files", "将打印结果保存为新的工作区文本文件，不覆盖已有文件"),
    "write_text": ("写入文本", "files", "在工作区创建或明确覆盖文本文件"),
    "document_search": ("查找文件", "files", "按文件名查找工作区文件"),
    "document_classify": ("文件分类", "files", "按扩展名查看文件类别，不移动文件"),
    "document_copy": ("复制文件", "files", "复制单个工作区文件"),
    "document_move": ("移动文件", "files", "移动单个工作区文件"),
    "document_delete": ("删除文件", "files", "删除单个工作区普通文件"),
    "screenshot_capture": ("屏幕截图", "screen", "经授权将屏幕区域保存到工作区"),
    "calendar_create": ("新建日程", "schedule", "创建本地一次性日程及可选提醒"),
    "calendar_list": ("查看日程", "schedule", "查询本地日程"),
    "calendar_update": ("修改日程", "schedule", "更新日程及提醒时间"),
    "calendar_delete": ("删除日程", "schedule", "删除日程和待到期提醒"),
    "calendar_events": ("查看日程提醒记录", "schedule", "只读查询持久到期记录"),
    "timer_create": ("新建计时器", "schedule", "创建本地倒计时"),
    "timer_list": ("查看计时器", "schedule", "查询本地计时器"),
    "timer_cancel": ("取消计时器", "schedule", "取消仍在等待的计时器"),
    "timer_events": ("查看计时器到期记录", "schedule", "只读查询持久到期记录"),
}
_LABELS = {'task_id':'任务', 'kind':'范围', 'paused':'是否暂停', 'until_at':'恢复时间', 'reason':'理由与取消条件', 'due_at':'检查时间', 'goal':'关注事项', "path": "文件路径", "source": "源文件", "destination": "目标文件", "text": "文本内容",
    "code": "Python 代码", "input_path": "输入文件", "stdout": "打印结果",
    "upload_name": "本轮附件", "transform": "数据处理代码", "csv_text": "表格数据",
    "x": "横轴列", "y": "数据系列", "y_label": "纵轴说明",
    "sections": "章节", "heading": "小标题", "chart": "图表",
    "mode": "阅读方式", "page": "起始页", "end_page": "结束页", "section": "章节编号",
    "sheet": "工作表", "cell_range": "单元格范围", "offset": "读取偏移量",
    "overwrite": "覆盖已有文件", "id": "对象 ID", "title": "标题", "label": "提醒名称",
    "duration_seconds": "计时秒数", "start_at": "开始时间", "end_at": "结束时间", "reminder_at": "提醒时间",
    "timezone": "时区", "query": "查找内容", "limit": "数量上限", "monitor": "显示器编号",
    "start_after": "开始时间下界", "start_before": "开始时间上界",
    "region": "截图区域", "left": "左侧偏移", "top": "顶部偏移", "width": "宽度", "height": "高度",
    "status": "状态", "after_id": "记录游标", "clear_end": "清除结束时间", "clear_reminder": "清除提醒"}


def display_name(name: str) -> str:
    return _DISPLAY.get(name, (name, "other", ""))[0]


def parameter_fields(schema: Mapping[str, Any]) -> list[dict[str, Any]]:
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    if not isinstance(properties, Mapping):
        return []
    return [{"name": name, "label": _LABELS.get(name, name), "required": name in required,
             "type": field.get("type", "any") if isinstance(field, Mapping) else "any",
             "schema": field} for name, field in properties.items()]


def argument_fields(arguments: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every actual parameter survives, including unknown/nested future fields."""
    def node(name: str, value: Any) -> dict[str, Any]:
        kind = ("object" if isinstance(value, Mapping) else "array" if isinstance(value, (tuple, list))
                else "null" if value is None else "boolean" if isinstance(value, bool)
                else "number" if isinstance(value, (int, float)) else "string")
        children = ([node(key, item) for key, item in value.items()] if isinstance(value, Mapping)
                    else [node(str(index), item) for index, item in enumerate(value)] if isinstance(value, (tuple, list)) else [])
        return {"name": name, "label": _LABELS.get(name, name), "type": kind, "value": value, "children": children}
    return [node(name, value) for name, value in arguments.items()]


class ToolCatalog:
    def __init__(self, tools: ToolManager) -> None:
        self._tools = tools

    def _items(self) -> list[dict[str, Any]]:
        specs = self._tools.list_tools()
        if len(specs) > 1024:
            raise ValueError("Tool catalogue exceeds its bounded registry limit")
        items: list[dict[str, Any]] = []
        project = getattr(self._tools, "catalog_metadata", None)
        for spec in sorted(specs, key=lambda item: item.name):
            metadata = project(spec.name) if callable(project) else {"origin": "host_registered", "plugin_id": "host_registered", "availability": "check_at_execution", "reason": "执行时检查"}
            name, category, summary = _DISPLAY.get(spec.name, (spec.name, "other", spec.description))
            items.append({"id": spec.name, "name": spec.name, "display_name": name, "category": category,
                "summary": summary, "description": spec.description, "plugin_id": metadata["plugin_id"],
                "origin": metadata["origin"], "contract_version": spec.contract_version,
                "permission_level": int(spec.permission_level), "availability": metadata["availability"],
                "reason": metadata["reason"], "parameter_fields": parameter_fields(spec.parameters),
                "parameter_schema": dict(spec.parameters),
                "result_fields": [{"name": "success", "label": "是否成功", "type": "boolean"},
                    {"name": "output", "label": "执行结果", "type": "any", "description": "实际工具结果；不承诺尚未注册的结果字段"},
                    {"name": "error", "label": "失败原因", "type": ["string", "null"]}]})
        # Force an independent finite-JSON copy before returning registry values.
        import json
        return list(json.loads(canonical(items)))

    def catalog(self, *, q: str = "", category: str | None = None, origin: str | None = None,
                plugin_id: str | None = None,
                cursor: str | None = None, limit: int = 50, known_catalog_revision: str | None = None) -> dict[str, Any]:
        if not isinstance(q, str) or len(q) > 200 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid catalogue query or page limit")
        if any(value is not None and (not isinstance(value, str) or len(value) > 200)
               for value in (category, origin, plugin_id)):
            raise ValueError("Invalid catalogue filter")
        items = self._items()
        revision = sha256(canonical(items).encode()).hexdigest()
        filtered = [item for item in items if (not category or item["category"] == category) and (not origin or item["origin"] == origin)
                    and (not plugin_id or item["plugin_id"] == plugin_id)
                    and (not q or q.casefold() in (item["name"] + item["display_name"] + item["summary"]).casefold())]
        query = sha256(canonical([q, category, origin, plugin_id]).encode()).hexdigest()[:16]
        prefix = revision + ":" + query + ":"
        offset = 0
        if cursor is not None:
            if not isinstance(cursor, str) or len(cursor) > 120 or not cursor.startswith(prefix) or not cursor[len(prefix):].isdigit():
                raise ValueError("Catalogue changed or cursor does not match filters")
            offset = int(cursor[len(prefix):])
            if offset > len(filtered):
                raise ValueError("Catalogue cursor is outside this result")
        unchanged = known_catalog_revision == revision and cursor is None
        chosen = [] if unchanged else filtered[offset:offset + limit]
        more = not unchanged and offset + limit < len(filtered)
        return {"schema_version": 1, "items": chosen, "catalog_revision": revision, "unchanged": unchanged,
                "has_more": more, "next_cursor": prefix + str(offset + limit) if more else None,
                "capabilities": {"read_only": True, "installation": False, "enable_disable": False}}

    def detail(self, id: str, *, catalog_revision: str | None = None) -> dict[str, Any]:
        if not isinstance(id, str) or not id or len(id) > 200:
            raise ValueError("Invalid tool identity")
        items = self._items()
        revision = sha256(canonical(items).encode()).hexdigest()
        if catalog_revision is not None and catalog_revision != revision:
            raise ValueError("Tool catalogue changed; refresh its current contract")
        item = next((item for item in items if item["id"] == id), None)
        if item is None:
            raise KeyError(id)
        return {"schema_version": 1, "item": item, "catalog_revision": revision}

    def plugins(self) -> dict[str, Any]:
        items = self._items()
        manifests = getattr(self._tools, "plugin_manifests", None)
        groups: dict[str, dict[str, Any]] = {
            manifest.id: {
                "id": manifest.id, "name": manifest.name, "description": manifest.description,
                "origin": "builtin", "tool_ids": [], "api_version": manifest.api_version,
                "event_sources": list(manifest.event_sources), "page_title": manifest.page_title,
                "capabilities": {"read_only": True, "installation": False, "enable_disable": False,
                                 "storage": manifest.storage, "page": manifest.page_title is not None},
            }
            for manifest in (manifests() if callable(manifests) else ())
        }
        for item in items:
            identity = item["plugin_id"]
            group = groups.setdefault(identity, {"id": identity, "name": "内置工具" if identity == "builtin" else "主机注册的可信工具",
                "origin": item["origin"], "tool_ids": [], "capabilities": {"read_only": True, "installation": False, "enable_disable": False}})
            group["tool_ids"].append(item["id"])
        result = list(groups.values())
        return {"schema_version": 1, "items": result,
                "catalog_revision": sha256(canonical(result).encode()).hexdigest()}
