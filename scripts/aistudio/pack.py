"""AI-Studio-optimized Repomix packer for trading-connector.

Selection goes through ``git ls-files`` plus explicit prefixes and packs inside an
isolated worktree, so a bare ``repomix .`` never walks ``dist/``, caches or an
installed venv. Provider code, its tests and its contract docs are what an agent
needs; secrets are never present in Git.
"""

from __future__ import annotations

import argparse
import ast
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import NotRequired, TypedDict

FORBIDDEN_SUBSTRINGS = (
    ".env",
    ".venv/",
    "node_modules",
    "__pycache__",
    "dist/",
    ".egg-info",
    ".git/",
    ".repomix/skills",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
)

FORBIDDEN_SUFFIXES = (
    ".db",
    ".db-wal",
    ".db-shm",
    ".parquet",
    ".csv",
    ".npy",
    ".npz",
    ".xlsx",
    ".ipynb",
    ".zip",
    ".gz",
    ".sig",
    ".pem",
    ".key",
    ".png",
    ".jpg",
    ".pdf",
    ".pyc",
)

ALLOWED_SUFFIXES = (".py", ".md", ".toml", ".yaml", ".yml", ".sh", ".json")

# Navigational core: what an agent needs to orient before reading a provider.
MAP_PREFIXES = (
    "AGENTS.md",
    "README.md",
    "pyproject.toml",
    "connectors/",
    "docs/",
)

MAP_ROOT_GLOBS = ("propr_sdk.py", "deploy_*.py")

SANDBOX_SUPPORT_FILES = (
    "scripts/aistudio/aistudio_sandbox.py",
    "scripts/aistudio/aistudio_instructions.md",
    ".repomix/REPO_ATLAS.md",
)

class DomainView(TypedDict):
    mode: str
    seeds: list[str]
    depth: int
    include_prefixes: NotRequired[tuple[str, ...]]


DOMAIN_VIEWS: dict[str, DomainView] = {
    "core-map": {
        "mode": "map",
        "seeds": [
            "AGENTS.md",
            "pyproject.toml",
            "docs/architecture.md",
            "docs/PROVIDER-DRAFT-DISPOSITION-20261107.md",
            ".repomix/REPO_ATLAS.md",
        ],
        "include_prefixes": ("connectors/", "docs/"),
        "depth": 0,
    },
    "propr": {
        "mode": "twin",
        "seeds": [
            "connectors/propr/rest.py",
            "connectors/propr/ws.py",
            "connectors/propr/execution.py",
            "connectors/propr/native_evidence.py",
        ],
        "depth": 1,
    },
    "bybit": {
        "mode": "twin",
        "seeds": [
            "connectors/bybit/broker.py",
            "connectors/bybit/client.py",
            "connectors/bybit/feed.py",
        ],
        "depth": 1,
    },
    "hyperliquid": {
        "mode": "twin",
        "seeds": [
            "connectors/hyperliquid/broker.py",
            "connectors/hyperliquid/client.py",
            "connectors/hyperliquid/feed.py",
        ],
        "depth": 1,
    },
}


def _git_ls_files(repo: Path) -> list[str]:
    out = subprocess.check_output(["git", "-C", str(repo), "ls-files"], text=True)
    return [line.strip() for line in out.splitlines() if line.strip()]


def _is_safe_path(rel: str) -> bool:
    low = rel.lower()
    if any(bad in low for bad in FORBIDDEN_SUBSTRINGS):
        return False
    if any(low.endswith(bad) for bad in FORBIDDEN_SUFFIXES):
        return False
    return low.endswith(ALLOWED_SUFFIXES)


def _resolve_local_module(root: Path, parts: list[str]) -> list[str]:
    if not parts:
        return []
    stems = (root.joinpath(*parts).with_suffix(".py"), root.joinpath(*parts, "__init__.py"))
    return [p.relative_to(root).as_posix() for p in stems if p.is_file()]


def _import_roots(repo: Path) -> tuple[Path, ...]:
    roots = [repo, repo / "connectors", repo / "scripts", repo / "src"]
    roots.extend(sorted(p for p in repo.glob("packages/*/src") if p.is_dir()))
    return tuple(r for r in roots if r.is_dir())


def _local_import_closure(repo: Path, seeds: list[str], *, depth: int = 1) -> list[str]:
    roots = _import_roots(repo)
    visited: set[str] = set()
    frontier = [s for s in seeds if (repo / s).is_file()]

    for _ in range(max(0, depth) + 1):
        next_frontier: list[str] = []
        for rel in frontier:
            if rel in visited:
                continue
            visited.add(rel)
            if not rel.endswith(".py"):
                continue
            try:
                tree = ast.parse((repo / rel).read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            modules: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    modules.append(node.module)
            for mod in modules:
                parts = mod.split(".")
                for root in roots:
                    for cand in _resolve_local_module(root, parts):
                        resolved = (root / cand).relative_to(repo).as_posix()
                        if resolved not in visited:
                            next_frontier.append(resolved)
        frontier = next_frontier

    return sorted(visited)


def _select_files(
    repo: Path,
    *,
    mode: str,
    targets: list[str],
    depth: int,
    base_ref: str,
    include_prefixes: tuple[str, ...] | None = None,
) -> list[str]:
    tracked = set(_git_ls_files(repo))
    selected: set[str] = set()

    if mode == "map":
        selected.update(targets)
        prefixes = include_prefixes or MAP_PREFIXES
        for rel in tracked:
            if rel.startswith(tuple(prefixes)):
                selected.add(rel)
        for pattern in MAP_ROOT_GLOBS:
            for path in repo.glob(pattern):
                if path.is_file():
                    selected.add(path.relative_to(repo).as_posix())
        if (repo / ".repomix/REPO_ATLAS.md").is_file():
            selected.add(".repomix/REPO_ATLAS.md")
    elif mode == "twin":
        if not targets:
            raise ValueError("--targets is required for --mode twin")
        selected.update(_local_import_closure(repo, targets, depth=depth))
        selected.update(targets)
        for sup in SANDBOX_SUPPORT_FILES:
            if (repo / sup).is_file():
                selected.add(sup)
    elif mode == "diff":
        out = subprocess.check_output(
            ["git", "-C", str(repo), "diff", "--name-only", f"{base_ref}..HEAD"], text=True
        )
        selected.update(p.strip() for p in out.splitlines() if p.strip() and (repo / p.strip()).is_file())
        for sup in SANDBOX_SUPPORT_FILES:
            if (repo / sup).is_file():
                selected.add(sup)
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    safe = sorted(p for p in selected if _is_safe_path(p) and (repo / p).is_file())
    if not safe:
        raise RuntimeError("No safe files matched selection.")
    return safe


def _run_in_isolated_worktree(repo: Path, files: list[str], cmd: list[str]) -> subprocess.CompletedProcess[str]:
    """Run ``repomix`` in a detached temp worktree so it cannot walk the checkout."""
    with tempfile.TemporaryDirectory(prefix="repomix_wt_") as tmp_dir:
        wt = Path(tmp_dir) / "repo"
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "--detach", str(wt), "HEAD"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for rel in files:
                dst = wt / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(repo / rel, dst)
            return subprocess.run(
                cmd, cwd=str(wt), input="\n".join(files) + "\n", text=True, check=False
            )
        finally:
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


def build_skill(repo: Path, *, skill_name: str = "trading-connector-codebase-ref", link_agents: bool = True) -> Path:
    spec = DOMAIN_VIEWS["core-map"]
    if "include_prefixes" not in spec:
        raise ValueError("core-map requires explicit include prefixes")
    files = _select_files(
        repo,
        mode="map",
        targets=list(spec["seeds"]),
        depth=0,
        base_ref="HEAD",
        include_prefixes=spec["include_prefixes"],
    )
    skill_dir = (repo / ".repomix" / "skills" / skill_name).resolve()
    skill_dir.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "repomix",
        "--stdin",
        "--compress",
        "--skill-generate",
        skill_name,
        "--skill-project-name",
        "trading-connector",
        "--skill-output",
        str(skill_dir),
        "--force",
    ]
    proc = _run_in_isolated_worktree(repo, files, cmd)
    if proc.returncode != 0:
        raise SystemExit(proc.returncode)

    if link_agents:
        home = Path.home()
        for parent in (home / ".hermes" / "skills", home / ".agents" / "skills"):
            if parent.is_dir():
                link = parent / skill_name
                if link.is_symlink() or link.exists():
                    if link.is_symlink():
                        link.unlink()
                    else:
                        shutil.rmtree(link)
                link.symlink_to(skill_dir)
                print(f"Linked skill -> {link}")
    return skill_dir


def build_pack(
    repo: Path,
    *,
    mode: str,
    targets: list[str],
    depth: int,
    base_ref: str,
    out_path: Path,
    token_budget: int | None,
    include_diffs: bool,
    logs_count: int,
    include_prefixes: tuple[str, ...] | None = None,
) -> Path:
    files = _select_files(
        repo,
        mode=mode,
        targets=targets,
        depth=depth,
        base_ref=base_ref,
        include_prefixes=include_prefixes,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["repomix", "--stdin", "--style", "xml", "--output", str(out_path),
           "--include-logs", "--include-logs-count", str(logs_count)]
    cmd.append("--compress" if mode == "map" else "--parsable-style")
    instr = repo / "scripts/aistudio/aistudio_instructions.md"
    if mode != "map" and instr.is_file():
        cmd.extend(["--instruction-file-path", str(instr)])
    if include_diffs:
        cmd.append("--include-diffs")
    if token_budget is not None:
        cmd.extend(["--token-budget", str(token_budget)])

    proc = _run_in_isolated_worktree(repo, files, cmd)
    if proc.returncode != 0:
        raise SystemExit(proc.returncode)
    if mode != "map":
        ET.parse(out_path)
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI-Studio-optimized Repomix packer (trading-connector)")
    parser.add_argument("--repo", default=".", help="Repository root (default: .)")
    parser.add_argument("--mode", choices=("map", "twin", "diff"), default=None)
    parser.add_argument("--view", choices=tuple(sorted(DOMAIN_VIEWS)), default=None)
    parser.add_argument("--targets", nargs="*", default=[])
    parser.add_argument("--depth", type=int, default=1)
    parser.add_argument("--base", default="origin/main~1")
    parser.add_argument("--token-budget", type=int, default=None)
    parser.add_argument("--include-diffs", action="store_true")
    parser.add_argument("--logs-count", type=int, default=10)
    parser.add_argument("--skill", action="store_true")
    parser.add_argument("--skill-name", default="trading-connector-codebase-ref")
    parser.add_argument("--no-link-agents", action="store_true")
    parser.add_argument("--no-refresh-atlas", action="store_true")
    parser.add_argument("-o", "--output", default=None)
    args = parser.parse_args(argv)

    repo = Path(args.repo).resolve()
    if not args.no_refresh_atlas:
        from build_atlas import build_atlas

        build_atlas(repo=repo, out_path=repo / ".repomix" / "REPO_ATLAS.md")

    if args.skill:
        print(f"Skill ready: {build_skill(repo, skill_name=args.skill_name, link_agents=not args.no_link_agents)}")
        if not args.mode and not args.view:
            return 0

    mode = args.mode
    targets = list(args.targets)
    depth = args.depth
    include_prefixes: tuple[str, ...] | None = None
    if args.view:
        spec = DOMAIN_VIEWS[args.view]
        mode = str(spec["mode"])
        targets = spec["seeds"] + targets
        depth = spec["depth"]
        raw = spec.get("include_prefixes")
        if raw:
            include_prefixes = raw
    if not mode:
        parser.error("Either --mode, --view, or --skill is required")
    if not args.output:
        parser.error("-o/--output is required when packing XML")

    built = build_pack(
        repo,
        mode=mode,
        targets=targets,
        depth=depth,
        base_ref=args.base,
        out_path=Path(args.output).resolve(),
        token_budget=args.token_budget,
        include_diffs=args.include_diffs,
        logs_count=args.logs_count,
        include_prefixes=include_prefixes,
    )
    print(f"XML verified: {built} ({built.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
