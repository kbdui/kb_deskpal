"""当前工作区的工具装配、跨阶段附件读取和聊天文件访问。"""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from sqlite3 import Connection
from typing import Any

from deskpal.conversation.repository import ConversationRepository
from deskpal.plugins.manifest import FILES
from deskpal.tools.manager import BuiltinToolManager
from deskpal.workflow.store import WorkflowStore


@dataclass(frozen=True)
class WorkspaceFiles:
    store: WorkflowStore
    conversations: ConversationRepository
    directory: Callable[[], Path]
    owner: Callable[[Connection, str, str], str]

    def register(self, tools: BuiltinToolManager) -> None:
        if tools.text_broker is not None:
            from deskpal.tools.document_reader import DocumentContentSearch, DocumentReader
            from deskpal.tools.report import ReportTool
            from deskpal.tools.tables import TableTool
            broker = tools.text_broker
            reader = DocumentReader(broker, self.document_upload)
            tools.register_plugin_tool(FILES, reader)
            tools.register_plugin_tool(FILES, DocumentContentSearch(reader))
            tables = TableTool(broker, self.table_upload, reader=reader)
            tools.register_plugin_tool(FILES, tables)
            tools.register_plugin_tool(FILES, ReportTool(tables, tools.check_permission))
            tools.register_plugin_tool(FILES, TableTool(broker, self.table_upload, reader=reader,
                                                             publish_check=tools.check_permission))

    def table_upload(self, task_id: str, name: str) -> str:
        return self._task_upload(task_id, name, binary=False)

    def document_upload(self, task_id: str, name: str) -> bytes:
        return self._task_upload(task_id, name, binary=True)

    def _task_upload(self, task_id: str, name: str, *, binary: bool):
        from deskpal.sandbox.errors import IsolationError
        with self.store.read_connection() as db:
            self.store.check_privacy(db, task_id)
            try:
                owner = self.owner(db, task_id, name)
            except ValueError as exc:
                raise IsolationError(str(exc)) from exc
            rows = db.execute("""SELECT CASE WHEN ? THEN u.content ELSE u.extracted END
                FROM chat_upload u JOIN task t ON t.id=u.task_id
                JOIN turn_ref r ON r.task_id=t.id JOIN conversation c ON c.id=r.conversation_id
                WHERE u.task_id=? AND u.name=? AND u.mime='' AND t.scrubbed=0 AND c.deleted_at IS NULL
                AND c.context_epoch=r.epoch AND t.use_policy='cloud_allowed' LIMIT 2""",
                (binary, owner, name)).fetchall()
        if len(rows) != 1:
            raise IsolationError("本任务缺少可用的附件或存在同名附件，请核对文件名。")
        return rows[0][0]

    def workspace_chart_preview(self, conversation_id: str, item_id: str, attachment_id: str) -> dict[str, Any]:
        import base64
        from deskpal.sandbox.errors import PathViolation
        from deskpal.sandbox.workspace import WorkspaceSandbox

        file, root = self.conversations.workspace_attachment(conversation_id, item_id, attachment_id)
        if not file.get("chart_sha256") or root != str(self.directory()):
            return {"unavailable": "图表不属于当前工作区。"}
        try:
            sandbox = WorkspaceSandbox(self.directory())
            if sandbox.workspace_dir != self.directory():
                raise PathViolation("Workspace changed")
            data = sandbox.read_bytes(file["path"], broker_limit=1 << 20)
        except (PathViolation, OSError, RuntimeError, ValueError):
            return {"unavailable": "原图已移动、删除或无法读取。"}
        if sha256(data).hexdigest() != file["chart_sha256"]:
            return {"unavailable": "文件已变化，无法预览原图。"}
        return {"png": base64.b64encode(data).decode("ascii")}

    def workspace_attachment_path(self, conversation_id: str, item_id: str, attachment_id: str) -> dict[str, Any]:
        from deskpal.sandbox.errors import PathViolation
        from deskpal.sandbox.workspace import WorkspaceSandbox

        attachment, recorded_workspace = self.conversations.workspace_attachment(conversation_id, item_id, attachment_id)
        if recorded_workspace != str(self.directory()):
            return {"unavailable": "这条附件属于其他工作区。"}
        try:
            sandbox = WorkspaceSandbox(self.directory())
            if sandbox.workspace_dir != self.directory():
                return {"unavailable": "工作区位置已经变化。"}
            path = sandbox.resolve_path(attachment['path'])
        except (PathViolation, OSError, RuntimeError, ValueError):
            return {"unavailable": "文件已移动、删除或当前不可访问。"}
        return {"local_path": str(path), "openable": attachment['openable']}
