"""内置渠道在此装配。生命周期由宿主按阶段统一调用。"""
import sqlite3
from typing import Any


def declare(tools: Any) -> None:
    from .qq.runtime import MANIFEST
    tools.declare_plugin(MANIFEST)


def install(app: Any) -> dict[str, Any]:
    from .qq.runtime import MANIFEST, QqRuntime, QqTool, UnavailableQq
    try:
        qq = QqRuntime(app, app.channels)
    except (sqlite3.Error, ValueError, OSError):
        qq = UnavailableQq(app)
    if isinstance(qq, QqRuntime):
        app.channels.register(MANIFEST.id, qq)
        for name in qq.tool_names:
            app.tools.register_plugin_tool(MANIFEST, QqTool(qq, name))

    def stop() -> None:
        qq.stopping = True
        qq.stop_receiver()

    app.plugins.register_lifecycle(MANIFEST.id, start=qq.start, idle=qq.poll, stop=stop, close=qq.close)
    return {MANIFEST.id: qq}
