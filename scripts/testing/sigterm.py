#  Usage: sigterm.py PID_FILE SECONDS [ignore]
#  Write the process id to PID_FILE, then sleep for SECONDS. With 'ignore', SIGTERM is ignored (and
#  that is set up before the process id is written, so the file also tells the process is ready),
#  so only SIGKILL stops the process.

import os
import signal
import sys
import time

if len(sys.argv) > 3 and sys.argv[3] == "ignore":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

with open(sys.argv[1], "w") as f:
    f.write(str(os.getpid()))

time.sleep(float(sys.argv[2]))
sys.exit(0)
