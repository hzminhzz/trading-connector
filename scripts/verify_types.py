"""Fail-closed, locked ty verification of the complete owned Python inventory."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PINNED_TY = "ty 1.0.0"
ROOT = Path(__file__).resolve().parents[1]


def owned_python_files(root: Path) -> tuple[str, ...]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root, check=True, capture_output=True, text=True, timeout=30,
    )
    files = tuple(sorted({
        name for name in result.stdout.split("\0")
        if name and Path(name).suffix in {".py", ".pyi"}
    }))
    if not files:
        raise ValueError("ty scope is empty")
    if any(not (root / name).is_file() or (root / name).is_symlink() for name in files):
        raise ValueError("ty scope contains missing or symlinked Python files")
    return files


def clean_environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith("TY_")}


def verify_types(root: Path = ROOT) -> dict[str, str | int]:
    root = root.resolve()
    files = owned_python_files(root)
    env = clean_environment()
    target = f"{sys.version_info.major}.{sys.version_info.minor}"
    if target not in {"3.13", "3.14"}:
        raise ValueError("verification requires Python 3.13 or 3.14")
    command = [sys.executable, "-m", "ty"]
    version = subprocess.run(
        [*command, "--version"], cwd=root, env=env,
        capture_output=True, text=True, check=False, timeout=30,
    )
    if version.returncode or version.stdout.strip() != PINNED_TY:
        raise ValueError("ty version does not match the locked checker")
    proc = subprocess.run(
        [*command, "check", "--project", str(root), "--python", sys.executable,
         "--python-version", target, "--output-format", "concise", "--color", "never",
         "--error-on-warning", "--force-exclude", "--no-respect-ignore-files",
         "--include-scripts", "--error", "blanket-ignore-comment",
         "--config", "analysis.respect-type-ignore-comments = false", "-v",
         *files],
        cwd=root, env=env, capture_output=True, text=True, check=False, timeout=120,
    )
    output = proc.stdout + proc.stderr
    if proc.returncode:
        raise ValueError("ty check failed:\n" + output[-12000:])
    indexed = re.findall(r"INFO Indexed ([1-9][0-9]*) file\(s\)", output)
    if indexed != [str(len(files))] or "All checks passed!" not in proc.stdout:
        raise ValueError("ty did not prove complete positive Python coverage")
    return {
        "version": PINNED_TY, "python": target, "checked_files": len(files),
        "scope_sha256": hashlib.sha256(("\n".join(files) + "\n").encode()).hexdigest(),
    }


if __name__ == "__main__":
    try:
        print(json.dumps(verify_types(), sort_keys=True))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
