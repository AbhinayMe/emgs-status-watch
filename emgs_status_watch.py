#!/usr/bin/env python3
"""Check EMGS student visa applications and report only when a status changes.

The code lives in the emgs_watch package (src/emgs_watch); this file keeps the
usual command working: python3 emgs_status_watch.py [--loop | --show | --bot ...].
Run it with --help for the options; settings are listed in .env.example.
"""

import os
import sys

# The package sits in src/ in the repository, and next to this file in the image.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

try:
    from emgs_watch.cli import run
except ModuleNotFoundError as e:
    if e.name != "emgs_watch":
        raise
    sys.exit("The emgs_watch package wasn't found next to this file or in src/: copy the whole repository.")

if __name__ == "__main__":
    run()
