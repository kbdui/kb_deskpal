"""Windows supervisor for a fixed, trusted interpreter running an import-free Wasm guest."""
from collections.abc import Callable
from importlib.util import find_spec
import mmap
import os
from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore
from time import monotonic
from uuid import uuid4

from .errors import IsolationError

_WORKER = Path(__file__).with_name("_worker.py")
_SLOTS = BoundedSemaphore(3)
MAX_FRAME = 4 * 1024 * 1024 + 2048


def _configure_job(job):
    import win32job as jobs

    kind = jobs.JobObjectExtendedLimitInformation
    limits = jobs.QueryInformationJobObject(job, kind)
    limits["BasicLimitInformation"].update(
        LimitFlags=(jobs.JOB_OBJECT_LIMIT_ACTIVE_PROCESS | jobs.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                    | jobs.JOB_OBJECT_LIMIT_PROCESS_MEMORY | jobs.JOB_OBJECT_LIMIT_PROCESS_TIME
                    | jobs.JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION),
        ActiveProcessLimit=1, PerProcessUserTimeLimit=3 * 10_000_000)
    limits["ProcessMemoryLimit"] = 192 << 20
    jobs.SetInformationJobObject(job, kind, limits)


def _run(channel, command, check: Callable[[], None], deadline: float):
    import win32api
    import win32event
    import win32job
    import win32process

    # Start suspended. No ambient handles or parent environment are inherited.
    job = win32job.CreateJobObject(None, "")
    process = thread = None
    try:
        _configure_job(job)
        binary = str(Path(sys._base_executable).resolve())
        system = os.environ["SystemRoot"]
        process, thread, _, _ = win32process.CreateProcess(
            binary, subprocess.list2cmdline([binary, "-I", "-B", "-S", *command]),
            None, None, False, win32process.CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW,
            {"SystemRoot": system, "WINDIR": system,
             "PROCESSOR_ARCHITECTURE": os.environ["PROCESSOR_ARCHITECTURE"]},
            str(_WORKER.parent), win32process.STARTUPINFO())
        win32job.AssignProcessToJobObject(job, process)
        check()
        if win32process.ResumeThread(thread) != 1:
            raise IsolationError("无法启动隔离进程。")
        while True:
            check()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise IsolationError("隔离进程超时，已停止本次文件处理。")
            rc = win32event.WaitForSingleObject(process, min(50, max(1, int(remaining * 1000))))
            if rc == win32event.WAIT_OBJECT_0:
                break
            if rc != win32event.WAIT_TIMEOUT:
                raise IsolationError("无法确认隔离进程状态。")
        if win32process.GetExitCodeProcess(process) != 0:
            raise IsolationError("隔离进程运行失败或超出资源限制。")
        check()
        return channel[:]
    finally:
        try:
            if process is not None and win32event.WaitForSingleObject(process, 0) != win32event.WAIT_OBJECT_0:
                # Also covers failure before assignment. Never resume an unassigned child.
                try:
                    win32api.TerminateProcess(process, 1)
                except OSError:
                    if win32event.WaitForSingleObject(process, 0) != win32event.WAIT_OBJECT_0:
                        raise
                if win32event.WaitForSingleObject(process, 1500) != win32event.WAIT_OBJECT_0:
                    raise IsolationError("隔离进程回收未确认。")
        finally:
            if thread is not None:
                thread.Close()
            if process is not None:
                process.Close()
            job.Close()


def execute(frame: bytes, check: Callable[[], None], timeout: float = 6.0) -> bytes:
    if len(frame) > MAX_FRAME:
        raise IsolationError("输入超过隔离文件处理上限。")
    deadline = monotonic() + timeout
    check()
    while not _SLOTS.acquire(timeout=0.05):
        check()
        if monotonic() >= deadline:
            raise IsolationError("隔离进程繁忙，请稍后重试。")
    try:
        check()
        spec = find_spec("wasmtime")
        if not spec or not spec.origin:
            raise IsolationError("实验环境缺少 Wasmtime，文件处理已停止。")
        site = Path(spec.origin).parent.parent
        tag = "Local\\Deskpal-" + uuid4().hex
        with mmap.mmap(-1, len(frame) + 4, tagname=tag) as channel:
            channel.write(b"REQ1")
            channel.write(frame)
            result = _run(channel, [str(_WORKER), str(site), tag, str(len(channel))], check, deadline)
            if result[:4] != b"RES1":
                raise IsolationError("隔离进程未提交完整结果。")
            return result[4:]
    except IsolationError:
        raise
    except Exception as exc:
        raise IsolationError("无法建立受限的 Windows 文件处理环境。") from exc
    finally:
        _SLOTS.release()
