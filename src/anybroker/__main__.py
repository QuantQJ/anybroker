"""``python -m anybroker`` -- the same command as ``anybroker``."""

from .check import main

if __name__ == '__main__':
    raise SystemExit(main())
