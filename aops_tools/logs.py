"""Use the pinned native compressor directly. Keep originals in their existing location."""

import sys
from pathlib import Path
import sysconfig

# The native compressor works without importing the optional server and AI packages.
sys.path.insert(0, str(Path(sysconfig.get_path("platlib")) / "headroom"))
from _core import LogCompressor, LogCompressorConfig

if __name__ == "__main__":
    source = sys.stdin.buffer if sys.argv[1] == "-" else open(sys.argv[1], "rb")
    with source:
        content = source.read(8_388_609)
    if len(content) > 8_388_608 or b"\0" in content:
        sys.exit("Supply UTF-8 text up to 8 MiB.")
    emit = LogCompressor(LogCompressorConfig(enable_ccr=False)).compress(
        content.decode("utf-8", "replace"), 1.0
    )
    print(
        f"Headroom preview. {emit.original_line_count} input lines, {emit.compressed_line_count} retained. Check the original for omitted lines.",
        file=sys.stderr,
    )
    print(emit.compressed)
