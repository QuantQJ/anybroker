"""Whether a file holding a secret is open to other users of the machine."""

from __future__ import annotations

import os
import pathlib

__all__ = ['shared_mode']

WINDOWS = os.name == 'nt'


def shared_mode(path: pathlib.Path) -> int | None:
    """The file's mode if other users can reach it, else ``None``.

    Always ``None`` on Windows. Access there is decided by the file's ACL,
    and the mode Python reports is made up from the read-only flag: 666 for
    any ordinary file, which ``chmod`` cannot change. Testing it refused
    every file and protected none.
    """
    if WINDOWS:
        return None
    mode = path.stat().st_mode & 0o777
    return mode if mode & 0o077 else None
