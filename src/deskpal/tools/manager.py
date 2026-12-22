"""Registration, audit, permission gating and dispatch of trusted tools."""

from dataclasses import dataclass, replace
from collections.abc import Callable
from typing import Any, Mapping

from deskpal.execution_log import ExecutionLog, NullExecutionLog
from deskpal.companion.errors import CompanionRevisionConflict, CompanionValidationError
from deskpal.plugins.manifest import FILES, GENERAL, PluginManifest
from deskpal.sandbox.errors import IsolationError, PathViolation, PermissionDenied, ToolNotFound
from deskpal.sandbox.text import TextBroker
from deskpal.sandbox.workspace import WorkspaceSandbox

from ._schema import ArgumentError, freeze_json, snapshot_json, thaw_json, validate_arguments, validate_schema
from .builtin import EchoTool, ReadTextTool, TimeTool, WriteTextTool
from .models import PermissionLevel, ToolCall, ToolContext, ToolResult, ToolSpec
from .ports import Tool
from .python import PythonTool


@dataclass(frozen=True)
class _Registered:
    tool: Tool
    spec: ToolSpec
    plugin_id: str | None = None


def _copy_spec(spec: ToolSpec) -> ToolSpec:
    return ToolSpec(spec.name, spec.description, thaw_json(spec.parameters), spec.permission_level,
                    spec.contract_version)


def _execution_error(exc: Exception) -> str:
    """Expose business categories, never arbitrary plugin exception text."""
    if isinstance(exc, IsolationError):
        return str(exc)
    if isinstance(exc, CompanionRevisionConflict):
        return "角色状态版本已变化，本次未修改；请先 role_read，使用最外层 revision 重新判断。"
    if isinstance(exc, CompanionValidationError):
        return {
            "companion_command_id_conflict": "操作编号已用于另一份角色修改，本次未执行；不要反复更换正文重试。",
            "companion_text_invalid": "角色内容为空、包含无效字符或超过允许长度，本次未修改。",
            "companion_use_policy_invalid": "角色资料用途设置无效，本次未修改。",
        }.get(str(exc), "角色修改参数无效，本次未修改；请核对角色工具的参数要求。")
    if isinstance(exc, ArgumentError):
        return str(exc)
    if isinstance(exc, PathViolation):
        return "File path violates the workspace policy"
    if isinstance(exc, FileNotFoundError):
        return "Workspace file does not exist"
    if isinstance(exc, FileExistsError):
        return "Workspace file already exists; explicit overwrite is required"
    if isinstance(exc, UnicodeError):
        return "File text must be valid UTF-8"
    if isinstance(exc, ValueError):
        return "Invalid tool value or configured file byte limit exceeded"
    if isinstance(exc, OSError):
        return "Workspace file operation failed"
    return "Tool execution failed"


class BuiltinToolManager:
    """Execute trusted tools only; registration metadata is immutable internally."""

    def __init__(self, sandbox: WorkspaceSandbox, *, execution_log: ExecutionLog | None = None,
                 text_broker: TextBroker | None = None) -> None:
        self._sandbox = sandbox
        self.text_broker = text_broker
        self._log = execution_log if execution_log is not None else NullExecutionLog()
        self._tools: dict[str, _Registered] = {}
        self._plugins: dict[str, PluginManifest] = {}
        self._result_observer: Callable[[str, ToolResult], None] | None = None
        self._execution_policy: Callable[[str, ToolCall, ToolSpec], bool | None] | None = None
        self.workspace_preapproved: Callable[[str, str], bool] | None = None

    def set_execution_policy(self, policy: Callable[[str, ToolCall, ToolSpec], bool | None]) -> None:
        if self._execution_policy is not None:
            raise ValueError('Execution policy already attached')
        self._execution_policy = policy

    def set_result_observer(self, observer: Callable[[str, ToolResult], None]) -> None:
        """Application-owned projection hook; never authorizes or retries tools."""
        if self._result_observer is not None and self._result_observer is not observer:
            raise ValueError("Tool result observer is already owned")
        self._result_observer = observer

    def register(self, tool: Tool) -> None:
        self._register(tool)

    def declare_plugin(self, manifest: PluginManifest) -> None:
        self._check_manifest(manifest)
        self._plugins[manifest.id] = manifest

    def _check_manifest(self, manifest: PluginManifest) -> None:
        current = self._plugins.get(manifest.id)
        if current is not None and current != manifest:
            raise ValueError(f"Conflicting plugin manifest: {manifest.id}")

    def register_plugin_tool(self, manifest: PluginManifest, tool: Tool) -> None:
        self._check_manifest(manifest)
        self._register(tool, manifest.id)
        self._plugins[manifest.id] = manifest

    def plugin_manifests(self) -> tuple[PluginManifest, ...]:
        return tuple(self._plugins.values())

    def _register(self, tool: Tool, plugin_id: str | None = None) -> None:
        source = tool.spec
        if not isinstance(source.name, str) or not source.name.strip():
            raise ValueError("Tool name must be a non-empty string")
        if source.name in self._tools:
            raise ValueError(f"Tool {source.name} is already registered")
        if not isinstance(source.description, str):
            raise ValueError("Tool description must be a string")
        if not isinstance(source.contract_version, str) or not source.contract_version.strip():
            raise ValueError("Tool contract version must be a non-empty string")
        if type(source.permission_level) not in (int, PermissionLevel):
            raise ValueError("Tool permission level must be 0, 1 or 2")
        try:
            permission = PermissionLevel(source.permission_level)
        except ValueError:
            raise ValueError("Tool permission level must be 0, 1 or 2") from None
        parameters = snapshot_json(source.parameters)
        if not isinstance(parameters, Mapping):
            raise ValueError("Tool parameter schema must be an object")
        validate_schema(parameters)
        spec = ToolSpec(source.name, source.description, freeze_json(parameters), permission,
                        source.contract_version)
        self._log.record("tool_registered", data={"tool_name": spec.name, "permission_level": int(permission)})
        self._tools[spec.name] = _Registered(tool, spec, plugin_id)

    def register_builtin(self) -> None:
        """Only expose restricted Python when the Windows broker is installed."""
        # Check all names before mutation so a second call cannot partly register.
        names = {"echo", "time", "read_text", "write_text"}
        if self.text_broker is not None:
            names.update(("run_python", "python_to_file"))
        if names.intersection(self._tools):
            raise ValueError("One or more builtin tools are already registered")
        self.register_plugin_tool(GENERAL, EchoTool())
        self.register_plugin_tool(GENERAL, TimeTool())
        self.register_plugin_tool(FILES, ReadTextTool(self._sandbox, self.text_broker))
        self.register_plugin_tool(FILES, WriteTextTool(self._sandbox))
        if self.text_broker is not None:
            self.register_plugin_tool(FILES, PythonTool(self.text_broker))
            self.register_plugin_tool(FILES, PythonTool(self.text_broker, publish_check=self.check_permission))

    def list_tools(self) -> tuple[ToolSpec, ...]:
        return tuple(_copy_spec(entry.spec) for entry in self._tools.values())

    def catalog_metadata(self, name: str) -> dict[str, str]:
        """Trusted, read-only availability; registration never implies success."""
        entry = self._tools.get(name)
        if entry is None:
            raise ToolNotFound("Tool is not registered")
        origin = ("builtin" if entry.plugin_id or type(entry.tool).__module__.startswith("deskpal.tools.")
                  else "host_registered")
        result = {"origin": origin, "plugin_id": entry.plugin_id or origin,
                  "availability": "check_at_execution", "reason": "执行时检查参数、工作区权限与资源状态"}
        if type(entry.tool).__module__ == "deskpal.tools.screenshot":
            inspect = getattr(entry.tool, "catalog_availability", None)
            if callable(inspect):
                result.update(inspect())
        return result

    def _lookup(self, call: ToolCall, context: ToolContext) -> _Registered:
        entry = self._tools.get(call.name)
        if entry is None:
            self._log.record("tool_failed", context.task_id,
                             {"tool_name": call.name, "call_id": call.call_id, "error": "Unknown tool"})
            raise ToolNotFound(f"Tool {call.name} is not registered")
        return entry

    def _permission(self, entry: _Registered, call: ToolCall, context: ToolContext) -> None:
        if self._execution_policy is not None and self._execution_policy(context.task_id, call, entry.spec) is True:
            return  # 可信渠道已逐次核对当前预授权；不等待桌面审批。
        try:
            spec = _copy_spec(entry.spec)
            if (entry.plugin_id == FILES.id and self.workspace_preapproved is not None
                    and self.workspace_preapproved(context.task_id, call.name)):
                spec = replace(spec, permission_level=PermissionLevel.AUTOMATIC)
            self._sandbox.check_permission(spec, context)
        except (PermissionDenied, PathViolation) as exc:
            self._log.record("permission_checked", context.task_id,
                             {"tool_name": entry.spec.name, "call_id": call.call_id, "allowed": False})
            self._log.record("tool_failed", context.task_id,
                             {"tool_name": entry.spec.name, "call_id": call.call_id,
                              "error": "Explicit authorization required" if isinstance(exc, PermissionDenied)
                              else "Invalid workspace context"})
            raise
        self._log.record("permission_checked", context.task_id,
                         {"tool_name": entry.spec.name, "call_id": call.call_id, "allowed": True})

    def check_permission(self, call: ToolCall, context: ToolContext) -> None:
        self._permission(self._lookup(call, context), call, context)

    def execute(self, call: ToolCall, context: ToolContext) -> ToolResult:
        argument_error: str | None = None
        arguments: Any = None
        try:
            # Snapshot at the call boundary, before sandbox/audit callbacks run.
            arguments = snapshot_json(call.arguments)
        except Exception as exc:
            argument_error = _execution_error(exc)
        entry = self._lookup(call, context)
        self._permission(entry, call, context)
        if argument_error is not None:
            return self._failed(call, context, argument_error)
        try:
            validate_arguments(arguments, entry.spec.parameters)
        except Exception as exc:
            return self._failed(call, context, _execution_error(exc))
        self._log.record("tool_started", context.task_id,
                         {"tool_name": entry.spec.name, "call_id": call.call_id, "arguments": snapshot_json(arguments)})
        try:
            if self.text_broker is not None and type(entry.tool) is WriteTextTool:
                frozen_call = ToolCall(call.name, arguments, call.call_id)
                output = self.text_broker.write(context.task_id, arguments,
                                                lambda: self._permission(entry, frozen_call, context))
                result = ToolResult(True, output=output)
            else:
                result = entry.tool.execute(arguments, replace(context, call_id=call.call_id))
            if not isinstance(result, ToolResult) or type(result.success) is not bool:
                raise ArgumentError("Tool returned an invalid result")
            if result.outcome not in {"known", "unknown"}:
                raise ArgumentError("Tool returned an invalid outcome")
            if result.success:
                output = snapshot_json(result.output)
                normalized = ToolResult(True, output=output, tool_name=entry.spec.name, call_id=call.call_id)
            else:
                if result.error is not None and not isinstance(result.error, str):
                    raise ArgumentError("Tool returned an invalid error")
                normalized = ToolResult(False, output=snapshot_json(result.output),
                                        error=result.error or "Tool execution failed",
                                        tool_name=entry.spec.name, call_id=call.call_id, outcome=result.outcome)
            if result.outcome == "unknown":
                normalized = ToolResult(False, normalized.output, "Operation outcome is unknown",
                                        entry.spec.name, call.call_id, "unknown")
        except (PathViolation, PermissionDenied) as exc:
            self._log.record("tool_failed", context.task_id,
                             {"tool_name": entry.spec.name, "call_id": call.call_id,
                              "error": "File path violates the workspace policy" if isinstance(exc, PathViolation)
                              else "Explicit authorization required"})
            raise
        except Exception as exc:
            return self._failed(call, context, _execution_error(exc))
        # Audit writes sit outside tool error handling: log failures must propagate.
        if not normalized.success:
            self._log.record("tool_failed", context.task_id, self._result_data(normalized))
        else:
            self._log.record("tool_completed", context.task_id, self._result_data(normalized))
            if self._result_observer is not None:
                # A projection failure cannot turn a completed side effect into
                # a retryable tool failure. Its source remains independently
                # discoverable as an unassociated reminder.
                try:
                    self._result_observer(context.task_id, normalized)
                except Exception:
                    pass
        return normalized

    @staticmethod
    def _result_data(result: ToolResult) -> dict[str, Any]:
        return {"tool_name": result.tool_name, "call_id": result.call_id,
                "success": result.success, "output": snapshot_json(result.output), "error": result.error}

    def _failed(self, call: ToolCall, context: ToolContext, error: str) -> ToolResult:
        result = ToolResult(False, error=error, tool_name=call.name, call_id=call.call_id)
        self._log.record("tool_failed", context.task_id, self._result_data(result))
        return result
