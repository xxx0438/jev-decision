"""Allow running Jev via `python3 -m jev`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
