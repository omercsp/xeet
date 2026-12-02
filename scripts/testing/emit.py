#  Usage: emit.py RC STDOUT_HEX STDERR_HEX
#  Write the bytes given as hex strings ('-' for nothing) to stdout and to stderr, and exit with RC.
#  Allows writing anything, including output that isn't text.

import sys

rc = int(sys.argv[1])
for stream, hex_str in ((sys.stdout.buffer, sys.argv[2]), (sys.stderr.buffer, sys.argv[3])):
    if hex_str != "-":
        stream.write(bytes.fromhex(hex_str))
        stream.flush()
sys.exit(rc)
