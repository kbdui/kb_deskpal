"""Exchange only UTF-8 bytes with the restricted interpreter. No paths or Python objects."""
from collections.abc import Callable
import struct

from .errors import IsolationError
from . import process

_HEADER = struct.Struct("<III")
PREVIEW = 16 << 10
REPORT = 256 << 10
_HINTS = {
    "SyntaxError": "请检查代码语法。",
    "IndentationError": "请检查缩进。",
    "ModuleNotFoundError": "只可使用解释器自带的模块，不能安装依赖。",
    "ImportError": "请改用受限解释器支持的模块。",
    "PermissionError": "不能直接访问本机文件或系统资源。",
    "FileNotFoundError": "请通过 input_path 提供输入，用 input_text 读取正文。",
    "TimeoutError": "已达到计算时限，请缩小计算规模。",
    "MemoryError": "已达到内存限制，请分批处理。",
    "RecursionError": "已达到递归深度限制。",
    "ZeroDivisionError": "除数为零。",
    "NameError": "请检查变量名，文件正文变量为 input_text。",
    "AttributeError": "请检查属性或改用支持的操作。",
}


def run_python(source: str, data: bytes, *, report: bool, check: Callable[[], None]) -> str:
    check()
    code = source.encode("utf-8")
    if not source.strip() or len(code) > 32768 or b"\0" in code:
        raise IsolationError("代码不能为空、含空字符或超过 32 KiB。")
    if len(data) > 1 << 20:
        raise IsolationError("输入文件超过 1 MiB。")
    data.decode("utf-8")
    limit = REPORT if report else PREVIEW
    frame = _HEADER.pack(len(code), len(data), limit) + (code + data).ljust(limit, b"\0")
    result = process.execute(frame, check, code_job=True)
    check()
    if len(result) != len(frame):
        raise IsolationError("未收到完整的代码执行结果。")
    status, line, length = _HEADER.unpack_from(result)
    if length > limit or length > len(result) - _HEADER.size:
        raise IsolationError("隔离进程返回了无效的输出长度。")
    payload = result[_HEADER.size:_HEADER.size + length]
    if status == 1:
        kind = payload.decode("ascii")
        if not kind.isidentifier() or length >= 48:
            raise IsolationError("受限 Python 执行失败。")
        where = f"第 {line} 行" if line else ""
        hint = _HINTS.get(kind, "请检查代码、输入或受限解释器支持的功能。")
        raise IsolationError(f"受限 Python {where}发生 {kind}。{hint}")
    if status == 2:
        raise IsolationError(f"打印内容超过 {limit // 1024} KiB，请减少输出。")
    if status or line:
        raise IsolationError("受限 Python 运行中断或资源不足，未提交输出。")
    if not payload or b"\0" in payload:
        raise IsolationError("请用 print 输出非空文本，不能含空字符。")
    return payload.decode("utf-8")
