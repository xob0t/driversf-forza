"""Run the engine sound CLI as a module."""

import sys

from .cli import main

if __name__ == "__main__":
    # Keep argparse's program name from the original single-file module.
    sys.argv[0] = "engine_sound.py"
    sys.exit(main())
