"""Runs what a Windows Terminal tab was opened for (claude-sessions --open).

The one argument is the hex of a JSON list: the directory, then the command.
The tab's command line is rebuilt by wt.exe and then read by wsl.exe's login
shell, so only characters neither of them interprets arrive unchanged.
"""

import json
import os
import sys

cwd, *argv = json.loads(bytes.fromhex(sys.argv[1]))
os.chdir(cwd)
os.execvp(argv[0], argv)
