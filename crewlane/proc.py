"""Run git and gh."""

from __future__ import annotations

import subprocess
from pathlib import Path


def run(
    command: list[str], cwd: Path | str | None = None, stdin: str | None = None, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    """Both print UTF-8 on every platform. Bytes that are not UTF-8, as in an old source file, survive a round trip."""
    return subprocess.run(
        command, cwd=cwd, input=stdin, timeout=timeout, capture_output=True, encoding="utf-8", errors="surrogateescape"
    )
