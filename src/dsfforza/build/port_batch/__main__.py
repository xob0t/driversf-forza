"""Run the batch CLI and its worker subprocesses with python -m."""

import sys

from dsfforza.build.port_batch.cli import main

if __name__ == "__main__":
    # Keep argparse's original program name after the move to a package.
    sys.argv[0] = "port_batch.py"
    main()
