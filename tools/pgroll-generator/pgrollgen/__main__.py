"""Allow ``python -m pgrollgen``."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
