"""Regression witnesses for the real pinned checker and its coverage gate."""
from pathlib import Path
import subprocess

import pytest

from scripts import verify_types as gate


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "checker-fixture"\nversion = "0.0.1"\n'
        'requires-python = ">=3.13,<3.15"\n',
        encoding="utf-8",
    )
    return tmp_path


def test_positive_scope_tracks_ignored_owned_files(repo: Path, monkeypatch):
    (repo / "good.py").write_text("value: int = 1\n", encoding="utf-8")
    (repo / ".gitignore").write_text("tracked.py\ncache.py\n", encoding="utf-8")
    (repo / "tracked.py").write_text("value: str = 'ok'\n", encoding="utf-8")
    (repo / "cache.py").write_text("value: int = 'invalid'\n", encoding="utf-8")
    subprocess.run(["git", "add", "-f", "tracked.py"], cwd=repo, check=True)
    monkeypatch.setenv("TY_CONFIG_FILE", str(repo / "does-not-exist.toml"))
    receipt = gate.verify_types(repo)
    assert gate.owned_python_files(repo) == ("good.py", "tracked.py")
    assert receipt["checked_files"] == 2
    assert receipt["version"] == gate.PINNED_TY
    assert len(str(receipt["scope_sha256"])) == 64


@pytest.mark.parametrize(
    ("source", "diagnostic"),
    [
        ("def f(x: int) -> int: return x\nf('wrong')\n", "invalid-argument-type"),
        ("def f() -> int: return 'wrong'\n", "invalid-explicit-return"),
        ("def f(x: int | None) -> int: return x + 1\n", "unsupported-operator"),
        ("value: int = 'wrong'\n", "invalid-assignment"),
        (
            "from typing import Protocol\n"
            "class P(Protocol):\n    def f(self, x: int) -> str: ...\n"
            "class Bad:\n    def f(self, x: str) -> str: return x\n"
            "value: P = Bad()\n",
            "invalid-assignment",
        ),
        (
            "from dataclasses import dataclass\n"
            "@dataclass\nclass Row:\n    quantity: int\n"
            "Row(quantity='wrong')\n",
            "invalid-argument-type",
        ),
        (
            "from typing import TypedDict\n"
            "class Row(TypedDict):\n    quantity: int\n"
            "row: Row = {'quantity': 'wrong'}\n",
            "invalid-assignment|invalid-argument-type|invalid-key",
        ),
        ("value: int = 'wrong'  # type: ignore\n", "invalid-assignment"),
        ("value: int = 'wrong'  # ty: ignore\n", "blanket-ignore-comment"),
    ],
)
def test_real_checker_rejects_invalid_contracts(repo: Path, source: str, diagnostic: str):
    (repo / "bad.py").write_text(source, encoding="utf-8")
    with pytest.raises(ValueError, match=diagnostic):
        gate.verify_types(repo)


def test_warning_is_failure(repo: Path):
    with (repo / "pyproject.toml").open("a", encoding="utf-8") as handle:
        handle.write('[tool.ty.rules]\ninvalid-assignment = "warn"\n')
    (repo / "bad.py").write_text("value: int = 'wrong'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid-assignment"):
        gate.verify_types(repo)


def test_narrowed_scope_is_failure(repo: Path):
    with (repo / "pyproject.toml").open("a", encoding="utf-8") as handle:
        handle.write('[tool.ty.src]\nexclude = ["bad.py"]\n')
    (repo / "good.py").write_text("value: int = 1\n", encoding="utf-8")
    (repo / "bad.py").write_text("value: int = 'wrong'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="complete positive Python coverage"):
        gate.verify_types(repo)


def test_empty_scope_is_failure(repo: Path):
    with pytest.raises(ValueError, match="scope is empty"):
        gate.verify_types(repo)


def test_wrong_checker_version_is_failure(repo: Path, monkeypatch):
    (repo / "good.py").write_text("value: int = 1\n", encoding="utf-8")
    monkeypatch.setattr(gate, "PINNED_TY", "ty 0.0.0")
    with pytest.raises(ValueError, match="locked checker"):
        gate.verify_types(repo)
