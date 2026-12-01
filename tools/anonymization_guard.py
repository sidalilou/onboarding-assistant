"""Block any client-identifying or test-tenant-specific string from entering the repository.

Patterns are stored encoded so that the guard itself never contains them in clear text.
Tenant-specific values belong in the azd environment / `.env`, never in tracked files.
Usage:
    python tools/anonymization_guard.py            # scan staged files (pre-commit)
    python tools/anonymization_guard.py --all      # scan every tracked + untracked file
"""

from __future__ import annotations

import base64
import subprocess
import sys
from pathlib import Path

ENCODED_PATTERNS = [
    "aWRmbQ==",
    "cGlpYXV0bw==",
    "bmFoZGk=",
    "Z3Jpb2w=",
    "aG1pZGk=",
    "bGFtYXJjaGU=",
    "ZGUtZnJhbmNlIG1vYmlsaXQ=",
    "b3h5Z2Vu",
    "ZWFzeXZpc3Rh",
    # Development test tenant (domain, resource suffix, Container Apps host, tenant id).
    "ZGlheDg4MTM4ODU0",
    "a2tjaW1t",
    "Ymx1ZXJpdmVyLTdlNmZhZmVh",
    "Y2ZjOGM4NzItOGUwOS00M2E5LTgwNzQtNzFhN2UzZjA0OTEx",
]
PATTERNS = [base64.b64decode(p).decode() for p in ENCODED_PATTERNS]
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".zip", ".pdf", ".pyc"}


def git(*args: str) -> list[str]:
    out = subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def files_to_scan(scan_all: bool) -> list[str]:
    if scan_all:
        return git("ls-files", "--cached", "--others", "--exclude-standard")
    return git("diff", "--cached", "--name-only", "--diff-filter=ACMR")


def staged_content(path: str, scan_all: bool) -> str:
    if scan_all:
        return Path(path).read_text(encoding="utf-8", errors="ignore")
    return subprocess.run(
        ["git", "show", f":{path}"], capture_output=True, text=True, encoding="utf-8", errors="ignore"
    ).stdout


def main() -> int:
    scan_all = "--all" in sys.argv
    hits: list[str] = []
    for path in files_to_scan(scan_all):
        if Path(path).suffix.lower() in SKIP_SUFFIXES or not Path(path).exists():
            continue
        lowered_path = path.lower()
        for i, pattern in enumerate(PATTERNS):
            if pattern in lowered_path:
                hits.append(f"{path}: forbidden pattern #{i} in file name")
        for n, line in enumerate(staged_content(path, scan_all).splitlines(), 1):
            low = line.lower()
            for i, pattern in enumerate(PATTERNS):
                if pattern in low:
                    hits.append(f"{path}:{n}: forbidden pattern #{i}")
    if hits:
        print("Anonymization guard: client-identifying content detected.", file=sys.stderr)
        print("\n".join(hits), file=sys.stderr)
        print("Replace with 'POC' / 'Client' / a role name, then retry.", file=sys.stderr)
        return 1
    print("Anonymization guard: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
