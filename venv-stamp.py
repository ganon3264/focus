import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STAMP = ROOT / ".venv" / ".deps-stamp"
INPUTS = ("requirements.lock.txt", "pyproject.toml")


def fingerprint() -> str:
    digest = hashlib.sha256()
    for name in INPUTS:
        digest.update((ROOT / name).read_bytes())
    return digest.hexdigest()


def main() -> int:
    current = fingerprint()
    if "--write" in sys.argv[1:]:
        STAMP.write_text(current)
        return 0
    try:
        return 0 if STAMP.read_text().strip() == current else 1
    except OSError:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
