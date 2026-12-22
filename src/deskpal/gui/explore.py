"""独立开发版入口。仅在 GUI 进程启动时准备，绝不导入日常版配置。"""

import os
from pathlib import Path
import sys

from deskpal import __version__


def prepare_experiment() -> Path | None:
    explicit = os.environ.get("DESKPAL_EXPLORE_ROOT")
    if not explicit and ".dev" not in __version__:
        return None
    root = Path(explicit).resolve() if explicit else Path(__file__).resolve().parents[3]
    if Path(sys.prefix).resolve() != root / ".venv" or not Path(__file__).resolve().is_relative_to(root):
        raise RuntimeError("请在实验目录中运行 Deskpal.cmd，使用独立虚拟环境。")
    for key in tuple(os.environ):
        if key.startswith("DESKPAL_") or key in {"DEEPSEEK_API_KEY", "OPENAI_API_KEY", "PYTHONPATH"}:
            del os.environ[key]
    home = root / ".explore"
    for path in (home, home / "data", home / "workspace", home / "models", home / "mobile"):
        path.mkdir(exist_ok=True)
        if path.resolve() != path:
            raise RuntimeError("实验目录不能重定向至其他位置。")
    os.chdir(home)
    os.environ.update(DESKPAL_DATA_DIR=str(home / "data"),
                      DESKPAL_WORKSPACE_DIR=str(home / "workspace"),
                      DESKPAL_MODEL_CACHE_DIR=str(home / "models"))
    config = home / "config.toml"
    for local in (config, home / ".env", home / "mobile" / "access.sqlite3"):
        if local.resolve() != local or (local.exists() and local.stat().st_nlink != 1):
            raise RuntimeError("实验配置和授权库不能使用链接。")
    if not config.exists():
        with config.open("x", encoding="utf-8") as stream:
            stream.write("[proactive]\nenabled = false\n")
    # Keep the experimental phone gateway disabled and on its own port on first run.
    from deskpal.mobile.access import AccessStore
    phone = home / "mobile" / "access.sqlite3"
    if not phone.exists():
        AccessStore(phone).configure(enabled=False, bind="127.0.0.1", port=8766, public_origin="")
    return config
