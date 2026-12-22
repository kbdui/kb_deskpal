import base64
import io
import json
import zipfile

import pytest

from deskpal.application.desktop import DesktopFacade
from deskpal.application.factory import create_application
from deskpal.config import load_config
from deskpal.conversation.extract import prepare
from deskpal.conversation.uploads import lookup, UploadError
from deskpal.tasks.models import TaskStatus


def test_chat_uploads_survive_retry_followup_and_clear(qapp, tmp_path, monkeypatch):
    from PySide6.QtGui import QImage
    from deskpal.llm import providers

    requests = []

    def fake(request, timeout):
        payload = json.loads(request.data)
        requests.append(payload)
        decision = dict(
            action="clarify" if len(requests) == 1 else "answer",
            reply="请补充" if len(requests) == 1 else "好了",
            organize_memory=False,
        )
        return io.BytesIO(
            json.dumps(
                {
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": json.dumps(decision)}],
                        }
                    ]
                }
            ).encode()
        )

    monkeypatch.setattr(providers, "_default_transport", fake)
    config = load_config(
        environ={
            "DEEPSEEK_API_KEY": "fake",
            "DESKPAL_DATA_DIR": str(tmp_path / "data"),
            "DESKPAL_WORKSPACE_DIR": str(tmp_path / "workspace"),
            "DESKPAL_PROACTIVE_ENABLED": "false",
        }
    )
    app = create_application(config)
    try:
        image = QImage(45, 40, QImage.Format_RGB32)
        image.fill(0xFF229944)
        assert image.save(str(tmp_path / "a.png"))
        png = (tmp_path / "a.png").read_bytes()
        files = (prepare("a.png", png), prepare("note.md", b"secret-material"))
        conversation = app.conversation_ensure_default()
        cid = conversation["id"]
        params = dict(
            request="请看材料",
            command_id="fixture-one",
            conversation_id=cid,
            expected_context_epoch=conversation["context_epoch"],
            uploads=files,
        )
        api = DesktopFacade(app)
        task = api.execute("desktop_submit", params)["task_id"]
        assert app.wait(task, 10).status == TaskStatus.AWAITING_INPUT
        assert api.execute("desktop_submit", params)["task_id"] == task
        with pytest.raises(UploadError):
            api.execute("desktop_submit", dict(params, uploads=files[:1]))
        system = requests[0]["input"][0]
        assert system["role"] == "system" and "[附件处理]" in system["content"]
        assert "secret-material" not in system["content"]
        first = requests[0]["input"][-1]["content"]
        assert "secret-material" in first[0]["text"]
        assert first[1]["image_url"] == "data:image/png;base64," + base64.b64encode(png).decode()
        page = app._conversation_repository.timeline(cid)
        assert "secret-material" not in repr(page)
        message = next(i for i in page["items"] if i.get("uploads"))
        assert len(message["uploads"]) == 2
        with app.store.read_connection() as db:
            assert lookup(db, cid, message["id"], message["uploads"][0]["id"]).content == png
            with pytest.raises(KeyError):
                lookup(db, "other", message["id"], message["uploads"][0]["id"])
        reply = dict(
            task_id=task,
            content="补充表格",
            command_id="fixture-two",
            conversation_id=cid,
            expected_context_epoch=conversation["context_epoch"],
            expected_revision=page["conversation"]["awaiting_input"][0]["revision"],
            uploads=(prepare("more.csv", b"foo,bar"),),
        )
        assert api.execute("task_answer", reply)["accepted"]
        assert app.wait(task, 10).status == TaskStatus.COMPLETED
        assert "foo,bar" in requests[-1]["input"][-1]["content"][0]["text"]
        assert api.execute("task_answer", reply)["accepted"]
        page = app._conversation_repository.timeline(cid)
        assert [f["name"] for row in page["items"] for f in row.get("uploads", [])] == [
            "a.png",
            "note.md",
            "more.csv",
        ]
        other = app.submit("你好", conversation_id=cid, expected_context_epoch=conversation["context_epoch"])
        assert app.wait(other.id, 10).status == TaskStatus.COMPLETED
        assert "secret-material" not in repr(requests[-1])
        app.conversation_clear(
            cid,
            expected_revision=app._conversation_repository.timeline(cid)["conversation"]["revision"],
            command_id="clear-files",
        )
        with app.store.read_connection() as db:
            assert db.execute("SELECT count(*) FROM chat_upload").fetchone()[0] == 0
    finally:
        app.close(timeout=10)


def test_extraction_limits_and_formats(qapp, tmp_path):
    # 标准字体 PDF，避免无头环境中 QPainter 将字体转成轮廓。
    stream = b"BT /F1 18 Tf 30 100 Td (attachment) Tj ET\n"
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        b"<</Length %d>>\nstream\n" % len(stream) + stream + b"endstream",
    ]
    pdf = b"%PDF-1.4\n"
    offsets = b""
    for i, obj in enumerate(objects, 1):
        offsets += b"%010d 00000 n \n" % len(pdf)
        pdf += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    pdf += (
        b"xref\n0 6\n0000000000 65535 f \n"
        + offsets
        + b"trailer\n<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % len(pdf)
    )
    assert "attachment" in prepare("demo.pdf", pdf).text
    import sys
    if sys.platform == "win32":
        from openpyxl import Workbook
        workbook = Workbook()
        workbook.active.title = "hello"
        workbook.active.append(["原始数据"])
        buffer = io.BytesIO()
        workbook.save(buffer)
        assert "hello" in prepare("test.xlsx", buffer.getvalue()).text
    for name, member, xml in [
        ("test.docx", "word/document.xml", "<d><p><t>hello</t></p></d>"),
        ("test.pptx", "ppt/slides/slide1.xml", "<s><t>hello</t></s>"),
    ]:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            z.writestr(member, xml)
        assert "hello" in prepare(name, buffer.getvalue()).text
    for name, blob in [("a.exe", b"x"), ("../x.txt", b"x"), ("x.png", b"wrong"), ("x.txt", b"x" * 65537)]:
        with pytest.raises(UploadError):
            prepare(name, blob)
