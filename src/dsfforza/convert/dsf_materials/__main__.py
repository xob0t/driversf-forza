"""python -m dsfforza.convert.dsf_materials"""

import sys

from dsfforza.convert.dsf_materials import main

if __name__ == "__main__":
    # Preserve the original module name in argparse usage and error messages.
    sys.argv[0] = "dsf_materials.py"
    sys.exit(main())
