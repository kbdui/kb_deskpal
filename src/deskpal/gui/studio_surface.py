"""Qt Quick 控件承载桌面内容。QWidget 保留已有原生窗口、托盘和多屏定位契约。"""
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QVBoxLayout, QWidget
from shiboken6 import isValid

from .quick_model import DesktopModel

QML = Path(__file__).parent / "qml"


class StudioSurface(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        if QQuickStyle.name() != "FluentWinUI3":
            QQuickStyle.setStyle("FluentWinUI3")
        self.port = DesktopModel(self)
        self.view = QQuickWidget(self)
        self.view.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        self.view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.view.rootContext().setContextProperty("desktop", self.port)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.view)

    def load_studio(self):
        if self.view.rootObject() is not None:
            self.port.flush.emit()
            self.port.publish("clear", {})
            self.release_studio()
        self.view.setSource(QUrl.fromLocalFile(str(QML / "Main.qml")))
        if self.view.status() != QQuickWidget.Status.Ready:
            raise RuntimeError("\n".join(error.toString() for error in self.view.errors()))
        self.port.attached.emit()

    def release_studio(self):
        if isValid(self.view):
            self.view.setSource(QUrl())
