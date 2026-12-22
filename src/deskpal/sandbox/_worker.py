"""Trusted one-shot interpreter. Run with -I -S. No project imports or WASI."""
import mmap
from pathlib import Path
import struct
import sys

HEADER = struct.Struct("<6I")
CAP = 1 << 20


def interpret(engine_api, module_bytes, request, data):
    """Only the supplied bytes cross into the guest. No imports, linker or host callbacks."""
    w = engine_api
    cfg = w.Config()
    cfg.consume_fuel = True
    cfg.parallel_compilation = False
    cfg.wasm_threads = False
    cfg.wasm_memory64 = False
    cfg.wasm_multi_memory = False
    cfg.memory_reservation = 16 << 20
    cfg.max_wasm_stack = 256 << 10
    engine = w.Engine(cfg)
    store = w.Store(engine)
    store.set_limits(memory_size=10 << 20, table_elements=32, instances=1, tables=1, memories=1)
    store.set_fuel(250_000_000)
    module = w.Module(engine, module_bytes)
    if module.imports:
        raise ValueError("Host imports are forbidden")
    exports = w.Instance(store, module, []).exports(store)
    memory = exports["memory"]
    base = exports["buffer"](store)
    if base < 0 or base + 20 + len(data) > memory.data_len(store):
        raise ValueError("Invalid guest memory")
    memory.write(store, data, base + 20)
    status = exports["run"](store, *request)
    if status in (1, 2):
        return HEADER.pack(status, 0, 0, 0, 0, 0)
    if status != 0:
        raise ValueError("Unknown result")
    count, start, match, lo, hi = struct.unpack("<5I", memory.read(store, base, base + 20))
    if request[0]:
        # The worker never chooses a path or performs publication.
        if lo or hi > CAP or base + 20 + hi > memory.data_len(store):
            raise ValueError("Invalid write size")
        result = memory.read(store, base + 20, base + 20 + hi)
    else:
        if not 0 <= lo <= hi <= request[1] or hi - lo > 32000:
            raise ValueError("Invalid selection")
        result = data[lo:hi]
    return HEADER.pack(0, count, start, match, lo, hi) + result


def main():
    # Passed by the trusted supervisor, never provided by the model.
    site, tag, size = sys.argv[1:]
    sys.path.append(site)
    import wasmtime

    with mmap.mmap(-1, int(size), tagname=tag) as channel:
        if channel.read(4) != b"REQ1":
            return 3
        request = HEADER.unpack(channel.read(HEADER.size))
        op, n, qlen, *_ = request
        if op not in (0, 1) or n > (4 * CAP if op else CAP) or qlen > 1024:
            return 3
        data = channel.read(n + qlen)
        if len(data) != n + qlen:
            return 3
        guest = Path(__file__).with_name("text.wasm").read_bytes()
        result = interpret(wasmtime, guest, request, data)
        channel.seek(4)
        channel.write(result)
        channel[:4] = b"RES1"
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # No tracebacks, requests or file contents in diagnostic output.
        sys.exit(3)
