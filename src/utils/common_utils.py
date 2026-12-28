"""Atomic file write helpers used by skills memory."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write_bytes(
    target: Path,
    content: bytes,
    *,
    suffix: str = ".tmp",
    replace=os.replace,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=suffix, dir=target.parent
    )
    tmp_path = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        replace(tmp_path, target)
    finally:
        tmp_path.unlink(missing_ok=True)


def atomic_write_text(
    target: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    suffix: str = ".tmp",
    replace=os.replace,
) -> None:
    atomic_write_bytes(target, text.encode(encoding), suffix=suffix, replace=replace)
