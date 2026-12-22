"""Real Windows Jobs, a real Wasm guest, and only synthetic files."""
import mmap
import os
import sys
from time import monotonic

import pytest

from deskpal.sandbox import process
from deskpal.sandbox._worker import interpret
from deskpal.sandbox.errors import IsolationError, PathViolation, PermissionDenied
from deskpal.sandbox.text import TextBroker
from deskpal.sandbox.workspace import WorkspaceSandbox
from deskpal.tools.manager import BuiltinToolManager
from deskpal.tools.models import ToolCall, ToolContext

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Jobs")


@pytest.fixture
def tools(tmp_path):
    workspace = tmp_path / "files"
    workspace.mkdir()
    policy = WorkspaceSandbox(workspace)
    manager = BuiltinToolManager(policy, text_broker=TextBroker(policy, lambda _: False))
    manager.register_builtin()
    return manager, ToolContext("task", workspace, frozenset({"write_text"}))


def test_unicode_page_query_and_parallel_read(tools):
    manager, ctx = tools
    raw = "猫🐟\r\nABC猫🐟\n"
    args = {"path": "材料.md", "text": raw}
    result = manager.execute(ToolCall("write_text", args), ctx)
    assert result.success, result.error
    assert (ctx.workspace_dir / "材料.md").read_bytes() == raw.encode()
    answer = manager.execute(ToolCall("read_text", dict(path="材料.md", offset=2, limit=4, query="猫🐟")), ctx)
    assert answer.output == dict(text="C猫🐟\n", offset=6, total_chars=10, found=True,
                                 match_offset=7, next_search_offset=9, next_offset=None)
    (ctx.workspace_dir / "empty").touch()
    rows = manager.execute(ToolCall("read_text", dict(path="empty", additional_paths=["材料.md"])), ctx)
    assert [r["output"]["text"] for r in rows.output["items"]] == ["", raw]
    (ctx.workspace_dir / "bad").write_bytes(b"ok\xed\xa0\x80")
    assert not manager.execute(ToolCall("read_text", dict(path="bad", limit=1)), ctx).success


def test_capacity_and_bad_inputs(tools):
    manager, ctx = tools
    (ctx.workspace_dir / "long").write_bytes(b"a" * (1 << 20))
    result = manager.execute(ToolCall("read_text", dict(path="long", query="a" * 255 + "b")), ctx)
    assert result.output == dict(found=False, total_chars=1 << 20, next_offset=None), result.error
    assert not manager.execute(ToolCall("write_text", dict(path="large", text="猫" * 400000)), ctx).success
    assert not (ctx.workspace_dir / "large").exists()


def test_denied_paths_permissions_and_no_fallback(tools, tmp_path, monkeypatch):
    manager, ctx = tools
    outsider = tmp_path / "private"
    outsider.write_text("fixture")
    os.link(outsider, ctx.workspace_dir / "alias")
    for name in ("../private", "alias", str(outsider)):
        with pytest.raises(PathViolation):
            manager.execute(ToolCall("read_text", {"path": name}), ctx)
    call = ToolCall("write_text", dict(path="out", text="safe"))
    with pytest.raises(PermissionDenied):
        manager.execute(call, ToolContext("task", ctx.workspace_dir))
    monkeypatch.setattr(process, "find_spec", lambda _: None)
    failure = manager.execute(call, ctx)
    assert not failure.success and "Wasmtime" in failure.error
    assert not (ctx.workspace_dir / "out").exists()


def test_revoke_before_publish_and_reject_changed_bytes(tools, monkeypatch):
    manager, ctx = tools
    target = ctx.workspace_dir / "out"
    target.write_bytes(b"prior")
    call = ToolCall("write_text", dict(path="out", text="good", overwrite=True))
    grants = iter([True, True, False])
    manager.workspace_preapproved = lambda *_: next(grants)
    with pytest.raises(PermissionDenied):
        manager.execute(call, ToolContext(ctx.task_id, ctx.workspace_dir))
    manager.workspace_preapproved = None
    assert not list(ctx.workspace_dir.glob(".deskpal-*"))
    original = process.execute

    def change(*args):
        frame = original(*args)
        return frame[:24] + b"evil" + frame[28:]

    monkeypatch.setattr(process, "execute", change)
    assert not manager.execute(call, ctx).success
    assert target.read_bytes() == b"prior"


@pytest.mark.parametrize("name", ["path_open", "sock_open", "environ_get", "proc_exit", "fd_write", "spawn"])
def test_guest_cannot_import_host_capabilities(name):
    import wasmtime
    module = wasmtime.wat2wasm('(module (import "wasi_snapshot_preview1" "' + name + '" (func)))')
    with pytest.raises(ValueError, match="imports"):
        interpret(wasmtime, module, (), b"")


def test_guest_cannot_exceed_memory_or_consume_unbounded_cpu():
    import wasmtime
    with pytest.raises(wasmtime.WasmtimeError, match="memory"):
        interpret(wasmtime, wasmtime.wat2wasm("(module (memory 161))"), (), b"")
    loop = wasmtime.wat2wasm("(module (func $spin (loop br 0)) (start $spin))")
    with pytest.raises(wasmtime.Trap, match="fuel"):
        interpret(wasmtime, loop, (), b"")


def test_real_job_limits_no_inherited_secret_or_child(tmp_path, monkeypatch):
    import win32job
    original = process._configure_job
    limits = []

    def capture(job):
        original(job)
        limits.append(win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation))

    monkeypatch.setattr(process, "_configure_job", capture)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-only")
    probe = tmp_path / "probe.py"
    probe.write_text("""
import os, subprocess, sys
assert "DEEPSEEK_API_KEY" not in os.environ
assert "DESKPAL_DATA_DIR" not in os.environ
try:
    subprocess.run([sys.executable, "-I", "-S", "-c", "pass"])
except OSError:
    sys.exit(0)
sys.exit(1)
""")
    with mmap.mmap(-1, 16) as channel:
        process._run(channel, [str(probe)], lambda: None, monotonic()+5)
    basic = limits[0]["BasicLimitInformation"]
    assert basic["ActiveProcessLimit"] == 1
    assert basic["PerProcessUserTimeLimit"] == 30_000_000
    assert limits[0]["ProcessMemoryLimit"] == 192 << 20
    assert basic["LimitFlags"] & win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE


@pytest.mark.parametrize("cancel", [True, False])
def test_timeout_and_cancellation_reap_the_worker(tmp_path, cancel, monkeypatch):
    import win32api
    import win32event
    import win32process

    probe = tmp_path / "wait.py"
    probe.write_text("import time; time.sleep(15)")
    held = []
    spawn = win32process.CreateProcess

    def watch(*args):
        child = spawn(*args)
        owner = win32api.GetCurrentProcess()
        held.append(win32api.DuplicateHandle(owner, child[0], owner, 0, False, 2))
        return child

    monkeypatch.setattr(win32process, "CreateProcess", watch)
    start = monotonic()
    def check():
        if cancel and monotonic() - start > 0.2:
            raise IsolationError("cancel")

    try:
        with mmap.mmap(-1, 16) as channel, pytest.raises(IsolationError, match="cancel" if cancel else "超时"):
            process._run(channel, [str(probe)], check, start + (4 if cancel else 0.35))
        assert win32event.WaitForSingleObject(held[0], 0) == win32event.WAIT_OBJECT_0
    finally:
        for handle in held:
            handle.Close()
