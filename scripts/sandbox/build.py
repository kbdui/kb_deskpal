"""Rebuild the packaged, import-free text guest using ziglang 0.17.1."""
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
target = root / "src/deskpal/sandbox/text.wasm"
subprocess.run([
    sys.executable, "-m", "ziglang", "cc", "-target", "wasm32-freestanding",
    "-Oz", "-nostdlib", "-fno-builtin", "-Wl,--no-entry", "-Wl,--export=run",
    "-Wl,--export=buffer", "-Wl,--export-memory", "-Wl,--max-memory=10485760",
    "-Wl,--strip-all", str(Path(__file__).with_name("text.c")), "-o", str(target),
], cwd=root, check=True)
