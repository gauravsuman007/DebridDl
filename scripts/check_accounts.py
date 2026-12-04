#!/usr/bin/env python3
"""Log in to each real provider that has a key set. Adds and deletes nothing."""

import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from debriddl.providers import PROVIDERS, redact  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(message)s")
failed = False
for name, cls in PROVIDERS.items():
    key = os.environ.get(f"{name.upper()}_API_KEY")
    if not key:
        print(f"{name}: skipped, no key")
        continue
    try:
        cls(key)
        print(f"{name}: ok")
    except Exception as e:
        print(f"{name}: FAILED {redact(e)}")
        failed = True
sys.exit(1 if failed else 0)
