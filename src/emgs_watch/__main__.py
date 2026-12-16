"""python -m emgs_watch: the same as emgs_status_watch.py."""

import sys

from .cli import run

sys.argv[0] = "python -m emgs_watch"  # how --help names the command
run()
