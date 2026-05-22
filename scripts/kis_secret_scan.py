#!/usr/bin/env python3
"""Scan project files for accidentally committed KIS secrets."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", "__pycache__", ".cache", "logs", "reports"}
SKIP_FILES = {".env", "trading_bot/.env"}

PATTERNS = [
    re.compile(r"(?i)(appkey|app_key|appsecret|app_secret)\s*[:=]\s*['\"]?[A-Za-z0-9+/=]{20,}"),
    re.compile(r"(?i)authorization\s*[:=]\s*['\"]?Bearer\s+[A-Za-z0-9._-]{20,}"),
    re.compile(r"(?i)approval_key\s*[:=]\s*['\"]?[A-Za-z0-9]{20,}"),
    re.compile(r"PS[A-Za-z0-9]{20,}"),
]


def iter_files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT).as_posix()
        if rel in SKIP_FILES:
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        yield path


def main() -> int:
    hits = []
    for path in iter_files():
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for pattern in PATTERNS:
            for match in pattern.finditer(text):
                rel = path.relative_to(ROOT)
                hits.append(f"{rel}: secret-like pattern: {match.group(0)[:40]}...")

    if hits:
        print("KIS secret scan failed:", file=sys.stderr)
        for hit in hits:
            print(f"  {hit}", file=sys.stderr)
        return 1

    print("KIS secret scan passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
