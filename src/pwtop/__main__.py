"""Allow running via `python3 -m pwtop`."""

import sys

from .app import main

if __name__ == "__main__":
    sys.exit(main())
