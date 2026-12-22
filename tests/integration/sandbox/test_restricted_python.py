"""Real Monty and Windows jobs with disposable fixtures only."""
from dataclasses import replace
import sys
from time import monotonic

import pytest

from deskpal.sandbox import process
from deskpal.sandbox.errors import IsolationError, PermissionDenied, PathViolation
from deskpal.sandbox.python import run_python
from deskpal.sandbox.text import TextBroker
from deskpal.sandbox.workspace import WorkspaceSandbox
from deskpal.tools.manager import BuiltinToolManager
from deskpal.tools.models import ToolCall, ToolContext

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Jobs")


@pytest.fixture
def tools(tmp_path):
    root = tmp_path / "files"
    root.mkdir()
    workspace = WorkspaceSandbox(root)
    manager = BuiltinToolManager(workspace, text_broker=TextBroker(workspace, lambda _: False))
    manager.register_builtin()
    return manager, ToolContext("task", root)


def compute(code, data=b""):
    return run_python(code, data, report=False, check=lambda: None)


def test_compute_utf8_isolated_sessions_and_no_ambient_access(tools, tmp_path, monkeypatch):
    manager, ctx = tools
    monkeypatch.setenv("DESKPAL_SYNTHETIC", "synthetic-only")
    source = ctx.workspace_dir / "数据.json"
    source.write_bytes(b'\xef\xbb\xbf[3,4,5]')
    info = manager.execute(ToolCall("run_python", dict(input_path=source.name,
        code="import json\nnumbers = json.loads(input_text)\nprint('总计', sum(numbers))")), ctx)
    assert info.success, info.error
    assert info.output == {"stdout": "总计 12\n"}
    with pytest.raises(IsolationError, match="NameError"):
        compute("print(numbers)")
    marker = tmp_path / "fixture.txt"
    marker.write_text("synthetic-only")
    for code in ("import os\nprint(os.environ['DESKPAL_SYNTHETIC'])",
                 f"print(open({marker.as_posix()!r}).read())",
                 "import socket\nprint(socket)", "import subprocess\nprint(subprocess)"):
        with pytest.raises(IsolationError) as error:
            compute(code)
        assert "synthetic-only" not in str(error.value)
    assert not manager.execute(ToolCall("run_python", dict(code="print(1)", path="file.txt")), ctx).success
    assert list(ctx.workspace_dir.iterdir()) == [source]


@pytest.mark.parametrize("source,reason", [
    ("print('secret')\n1/0", "第 2 行.*ZeroDivisionError"),
    ("print(1 + )", "SyntaxError"),
    ("print('猫' * 6000)", "16 KiB"),
    ("x = 42", "print"),
    ("while True: pass", "TimeoutError|时限|中断|限制|超时"),
    ("print(len('x' * 100000000))", "MemoryError|中断|限制"),
])
def test_failed_runs_cannot_publish_partial_output(source, reason):
    with pytest.raises(IsolationError, match=reason) as error:
        compute(source)
    assert "secret" not in str(error.value)


def test_publish_control_and_recheck(tools):
    manager, ctx = tools
    target = ctx.workspace_dir / "report.md"
    call = ToolCall("python_to_file", dict(code="print('测试', sum(range(101)))", path=target.name))
    with pytest.raises(PermissionDenied):
        manager.execute(call, ctx)
    grants = iter([True, True, False])
    manager.workspace_preapproved = lambda *_: next(grants)
    with pytest.raises(PermissionDenied):
        manager.execute(call, ctx)
    assert not list(ctx.workspace_dir.iterdir())
    manager.workspace_preapproved = None
    allowed = replace(ctx, authorized_tools=frozenset({"python_to_file"}))
    result = manager.execute(call, allowed)
    assert result.success, result.error
    assert target.read_bytes() == "测试 5050\n".encode()
    assert result.output == dict(path=target.name, bytes_written=target.stat().st_size)
    for path in (target.name, "other.cmd", "other.py", "other.lnk"):
        failure = manager.execute(ToolCall("python_to_file", dict(code="print(0)", path=path)), allowed)
        assert not failure.success
    assert target.read_bytes() == "测试 5050\n".encode()
    for field in ("path", "input_path"):
        with pytest.raises(PathViolation):
            manager.execute(ToolCall("python_to_file", {**call.arguments, "path": "out.txt",
                                                       field: "../outside.txt"}), allowed)
    for code in ("print('partial')\n1/0", "print('a'*262144)"):
        assert not manager.execute(ToolCall("python_to_file", dict(path="fail.txt", code=code)), allowed).success
    assert list(ctx.workspace_dir.iterdir()) == [target]


def test_full_input_and_output_limits(tools):
    manager, ctx = tools
    (ctx.workspace_dir / "max.txt").write_bytes(b"x" * (1 << 20))
    manager.workspace_preapproved = lambda *_: True
    args = dict(code="print(input_text[:len(input_text)//4], end='')", input_path="max.txt", path="out.txt")
    result = manager.execute(ToolCall("python_to_file", args), ctx)
    assert result.success, result.error
    assert (ctx.workspace_dir / "out.txt").read_bytes() == b"x" * (256 << 10)
    error = manager.execute(ToolCall("run_python", dict(code="猫" * 12000)), ctx)
    assert not error.success and "32 KiB" in error.error


def test_missing_runtime_or_bad_frame_never_falls_back(tools, monkeypatch):
    manager, ctx = tools
    call = ToolCall("python_to_file", dict(code="print('ok')", path="out.txt"))
    manager.workspace_preapproved = lambda *_: True
    monkeypatch.setattr(process, "find_spec", lambda _: None)
    assert "Monty" in manager.execute(call, ctx).error
    monkeypatch.setattr(process, "execute", lambda *a, **kw: b"bad")
    assert not manager.execute(call, ctx).success
    assert not list(ctx.workspace_dir.iterdir())


def test_cancel_running_interpreter_reaps_job(monkeypatch):
    import win32job
    snapshot = win32job.QueryInformationJobObject
    counts = []
    assigned = win32job.AssignProcessToJobObject
    jobs = []

    def watch(job, process):
        assigned(job, process)
        jobs.append(job)

    cleanup = []

    def track(job, kind):
        info = snapshot(job, kind)
        if kind == win32job.JobObjectBasicAccountingInformation:
            cleanup.append(info["ActiveProcesses"])
        return info

    monkeypatch.setattr(win32job, "AssignProcessToJobObject", watch)
    monkeypatch.setattr(win32job, "QueryInformationJobObject", track)
    start = monotonic()

    def cancel():
        if jobs:
            counts.append(snapshot(jobs[-1], win32job.JobObjectBasicAccountingInformation)["ActiveProcesses"])
            if counts[-1] == 2:
                raise IsolationError("cancelled")

    with pytest.raises(IsolationError, match="cancelled"):
        run_python("while True: pass", b"", report=True, check=cancel)
    assert 2 in counts and monotonic() - start < 6
    assert cleanup[-1] == 0
    assert compute("print(3)") == "3\n"
