#!/usr/bin/env python3
"""Canonical CLI entrypoint for Zero-G Offload (forwards to zero_g_offload.cli)."""

from __future__ import annotations

import sys
from pathlib import Path

FRAMEWORK_ROOT = Path(__file__).resolve().parent.parent
if str(FRAMEWORK_ROOT) not in sys.path:
    sys.path.insert(0, str(FRAMEWORK_ROOT))

from zero_g_offload.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
