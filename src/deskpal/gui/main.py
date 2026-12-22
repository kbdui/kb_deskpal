"""Optional desktop entry point. Configuration is loaded by the background factory."""

import argparse
from pathlib import Path
import sys
from collections.abc import Sequence

from .startup import BACKGROUND_ARGUMENT, StartupRegistration


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deskpal Windows 桌面应用")
    parser.add_argument("--config", type=Path, help="TOML 配置路径；密钥使用环境/.env或系统凭据引用")
    parser.add_argument("--offline", action="store_true", help="本次运行使用离线模型，不调用云 API")
    parser.add_argument(BACKGROUND_ARGUMENT, action="store_true", help="后台启动，在系统托盘打开主窗口")
    parser.add_argument("--setup", "--maintenance", dest="maintenance", action="store_true",
                        help="启动独立配置、模型缓存和备份恢复维护界面")
    args = parser.parse_args(argv)
    from .explore import prepare_experiment
    experiment = prepare_experiment()
    if experiment is not None:
        if args.config and args.config.resolve() != experiment:
            parser.error("实验环境只能使用独立的 .explore/config.toml")
        args.config = experiment
    try:
        from PySide6.QtCore import QCoreApplication, QEvent, Qt
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QApplication
        from PySide6.QtQuickWidgets import QQuickWidget
        from shiboken6 import delete
    except ImportError:
        print("GUI 依赖未安装：请在项目环境运行 python -m pip install -r requirements-gui.txt", file=sys.stderr)
        return 2
    from deskpal.application.factory import create_application
    from deskpal.config import load_config
    from deskpal.maintenance.service import default_config_path
    from .branding import APP_ICON
    from .launcher import DesktopLauncher

    app = QApplication([sys.argv[0]])
    QApplication.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, False)
    QCoreApplication.setOrganizationName("Deskpal")
    QCoreApplication.setApplicationName("Deskpal Explore" if experiment else "Deskpal")
    app.setWindowIcon(QIcon(str(APP_ICON)))
    app.setQuitOnLastWindowClosed(False)
    config_path = args.config if args.config is not None else default_config_path()
    if sys.platform == "win32" and not experiment:
        try:
            StartupRegistration(config_path).upgrade()
        except (ImportError, OSError):
            pass  # The explicit startup setting can still be saved again.
    launcher = DesktopLauncher(config_path, lambda: create_application(load_config(config_path,
        provider_override="offline" if args.offline else None, allow_missing=True)), maintenance=args.maintenance,
        background=args.background, maintenance_provider_override="offline" if args.offline else None)
    launcher.start()
    result = app.exec()
    launcher.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    delete(app)
    return result
