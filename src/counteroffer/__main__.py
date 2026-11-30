"""Module entrypoint for `python -m counteroffer`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
