#  Usage: emit.py RC STDOUT_HEX STDERR_HEX
#  Write the bytes given as hex strings ('-' for nothing) to stdout and to stderr, and exit with RC.
#  A hex string may end with '*N', to write its bytes N times, as the length of a command line is
#  limited (to 32767 characters on Windows).
#  Allows writing anything, including output that isn't text.

import sys


def _bytes(hex_str: str) -> bytes:
    hex_str, _, count = hex_str.partition("*")
    return bytes.fromhex(hex_str) * int(count or 1)


rc = int(sys.argv[1])
for stream, hex_str in ((sys.stdout.buffer, sys.argv[2]), (sys.stderr.buffer, sys.argv[3])):
    if hex_str != "-":
        stream.write(_bytes(hex_str))
        stream.flush()
sys.exit(rc)
