"""仅在打开复杂消息时创建只读预览，和聊天状态及输入控件完全隔离。"""
from pathlib import Path
import json
from uuid import uuid4

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QDialog, QVBoxLayout

ASSETS = Path(__file__).parents[1] / "presentation" / "assets"


def _document(text: str, dark: bool) -> str:
    nonce = uuid4().hex
    policy = ("default-src 'none'; style-src 'unsafe-inline'; "
              f"script-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'")
    style = (ASSETS / "chat-rich.css").read_text(encoding="utf-8")
    scripts = "".join(f'<script nonce="{nonce}">{(ASSETS / name).read_text(encoding="utf-8")}</script>'
                      for name in ("marked.umd.js", "katex.min.js", "chat-rich.js"))
    payload = json.dumps(text, ensure_ascii=False).replace("<", r"\u003c")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
        <meta http-equiv="Content-Security-Policy" content="{policy}">
        <style>html {{color-scheme:{'dark' if dark else 'light'}}}
        body {{margin:30px; font:16px/1.7 'Microsoft YaHei UI',sans-serif;overflow-wrap:anywhere}}
        {style}</style><body><main></main>{scripts}
        <script nonce="{nonce}">
        document.querySelector('main').innerHTML=DeskpalRichText.render({payload});
        document.querySelectorAll('a').forEach(a=>a.removeAttribute('target'));
        document.addEventListener('click',async e=>{{
            const btn=e.target.closest('[data-chat-copy-code]');
            if(btn)btn.textContent=await DeskpalRichText.copy(btn.closest('.chat-code').querySelector('code').textContent)?'已复制':'请手动复制';
        }});
        </script></body></html>"""


class PreviewPage(QWebEnginePage):
    initial = True

    def acceptNavigationRequest(self, url, kind, main_frame):
        target = QUrl(url)
        if main_frame and self.initial and target.scheme() == "data":
            self.initial = False
            return True
        if (main_frame and kind == self.NavigationType.NavigationTypeLinkClicked and
                target.scheme() in {"https", "http"} and target.host() and not target.userInfo()):
            QDesktopServices.openUrl(target)
        return False


class RichPreview(QDialog):
    def __init__(self, parent, text: str, dark: bool):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("完整排版 · Deskpal")
        self.resize(810, 620)
        view = QWebEngineView(self)
        profile = QWebEngineProfile(self)
        page = PreviewPage(profile, view)
        view.setPage(page)
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        for option in ("LocalContentCanAccessFileUrls", "LocalContentCanAccessRemoteUrls",
                       "JavascriptCanOpenWindows", "JavascriptCanAccessClipboard", "NavigateOnDropEnabled"):
            page.settings().setAttribute(getattr(QWebEngineSettings.WebAttribute, option), False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(view)
        view.setHtml(_document(text, dark))


def main() -> int:
    """正文由私有管道送入，不在命令行、文件或浏览器历史中留下副本。"""
    import sys
    from PySide6.QtWidgets import QApplication

    payload = json.loads(sys.stdin.buffer.read(1_048_576))
    app = QApplication([sys.argv[0]])
    preview = RichPreview(None, payload["body"], payload["dark"])
    preview.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
