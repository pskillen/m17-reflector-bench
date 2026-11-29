"""Allow ``python -m m17bench``."""

import sys

from m17bench.cli import main

if __name__ == "__main__":
    sys.exit(main())
