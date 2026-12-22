"""One-shot trusted adapter, launched with -I -S. Never evaluate source in CPython."""
import mmap
import struct
import sys

HEADER = struct.Struct("<III")
LIMIT = 256 << 10


class TooMuchOutput(Exception):
    pass


def run(monty, binary, source, text, limit):
    # No mounts, OS handlers, host modules, name lookups, snapshots or reused sessions.
    output = bytearray()
    overflow = False

    def collect(stream, chunk):
        nonlocal overflow
        raw = chunk.encode("utf-8")
        if stream != "stdout" or len(output) + len(raw) > limit:
            overflow = True
            raise TooMuchOutput
        output.extend(raw)

    limits = dict(max_feed_duration_secs=1.5, max_memory=32 << 20, max_recursion_depth=128,
                  max_suspensions=32, max_total_sleep_secs=0)
    policy = dict(sleep="call_host", random_start={"seed": 0})
    try:
        with monty.Monty(binary_path=binary, min_processes=0, max_processes=1,
                         max_checkouts_per_worker=1, request_timeout=2.5, checkout_timeout=2) as pool:
            with pool.checkout(limits=limits, os_policy=policy) as session:
                # Only print produces output. Avoid marshalling a trailing expression or object graph.
                session.feed_run(source + "\nNone\n", inputs={"input_text": text}, print_callback=collect)
    except Exception as exc:
        if overflow:
            return 2, 0, b""
        if isinstance(exc, (monty.MontySyntaxError, monty.MontyRuntimeError)):
            frames = exc.traceback()
            kind = exc.display("type-msg").partition(":")[0]
            if not (kind.isascii() and kind.isidentifier() and len(kind) < 48):
                kind = "RuntimeError"
            return 1, frames[-1].line if frames else 0, kind.encode("ascii")
        return 3, 0, b""
    if overflow:
        return 2, 0, b""
    return 0, 0, bytes(output)


def main():
    site, tag, size, binary = sys.argv[1:]
    sys.path.append(site)
    import pydantic_monty as monty

    with mmap.mmap(-1, int(size), tagname=tag) as channel:
        if channel.read(4) != b"REQ1":
            return 3
        n, data_size, limit = HEADER.unpack(channel.read(HEADER.size))
        if not (0 < n <= 32768 and data_size <= 1 << 20 and 0 < limit <= LIMIT):
            return 3
        if len(channel) != 4 + HEADER.size + max(n + data_size, limit):
            return 3
        source = channel.read(n).decode("utf-8")
        text = channel.read(data_size).decode("utf-8-sig")
        status, line, data = run(monty, binary, source, text, limit)
        channel.seek(4)
        channel.write(HEADER.pack(status, line, len(data)))
        channel.write(data)
        channel[:4] = b"RES1"
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(3)
