# SPDX-License-Identifier: GPL-3.0-or-later
"""Module entry point: ``python -m studio``."""

from __future__ import annotations

import sys

from studio.app import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
