"""Packaging guards: the pip fallback path in start.sh/test.sh must be able to
install a working environment from requirements.lock.txt alone.

The lock is exported from uv.lock (`uv export --locked --all-extras
--no-emit-project -o requirements.lock.txt`), so it drifts when a dependency is
added to pyproject and nobody regenerates it — at which point uv users are fine
and everyone else gets an ImportError at startup. Because it comes from uv.lock it
keeps per-platform markers and hashes, so Windows does not try to build Linux-only
packages such as uvloop from source.
"""

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[2]
REQUIREMENT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)")


def _normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _direct_dependencies() -> dict[str, str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    groups = {"dependencies": project.get("dependencies", [])}
    groups.update(project.get("optional-dependencies", {}))
    deps = {}
    for extra, entries in groups.items():
        for entry in entries:
            name = re.split(r"[<>=!~\[\s;]", entry, maxsplit=1)[0]
            deps[name] = extra
    return deps


def _locked() -> dict[str, str]:
    locked = {}
    for line in (ROOT / "requirements.lock.txt").read_text().splitlines():
        match = REQUIREMENT.match(line)
        if match:
            locked[_normalise(match.group(1))] = match.group(2)
    return locked


def test_lock_covers_every_direct_dependency():
    locked = _locked()
    missing = [
        f"{name} (from {extra})"
        for name, extra in _direct_dependencies().items()
        if _normalise(name) not in locked
    ]
    assert not missing, f"requirements.lock.txt is stale, missing: {', '.join(missing)}"


def test_lock_install_plan_is_windows_safe():
    selected = []
    for line in (ROOT / "requirements.lock.txt").read_text().splitlines():
        if not REQUIREMENT.match(line):
            continue
        req = Requirement(line.rstrip(" \\"))
        if req.marker is None or req.marker.evaluate({"sys_platform": "win32"}):
            selected.append(_normalise(req.name))
    assert "uvloop" not in selected
