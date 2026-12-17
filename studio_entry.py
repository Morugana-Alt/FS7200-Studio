# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone entry point for PyInstaller portable executable builds."""

from __future__ import annotations

import os
import sys

# Ensure portable cache dir is registered before pyopticfilm initializes
import studio.paths  # noqa: F401
from studio.app import main


def _run() -> int:
    # Ensure Qt high-DPI scaling is crisp on Windows laptops & 4K monitors
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    return main(sys.argv)


if __name__ == "__main__":
    raise SystemExit(_run())
