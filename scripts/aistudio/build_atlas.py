"""Generate a deterministic, AST-only Repository Atlas at ``.repomix/REPO_ATLAS.md``.

Every section is derived from filesystem + ``ast`` + ``tomllib``: the atlas never
imports the package, opens a runtime store, or needs credentials. It must build
on a machine with no venv and no data present.

Sections, in the order an agent needs them:

1. Authority map   — which command advances which stage (``scripts/lib/authority.py``)
2. Package surface — modules with their covering tests; an uncovered module is unverified
3. CLI surface     — declared entrypoints plus argparse subcommands
4. Operational surface — scripts, studies, verification entrypoints
5. Contract docs   — the documents that carry authority, ADRs first
6. Cross-repo pins — sibling package dependencies and the compatibility manifest
"""

from __future__ import annotations

import ast
import json
import re
import tomllib
from pathlib import Path
from typing import TypedDict

REPO_ROOT = Path(__file__).resolve().parents[2]
ATLAS_PATH = REPO_ROOT / ".repomix" / "REPO_ATLAS.md"

class AtlasConfig(TypedDict):
    title: str
    tagline: str
    package_roots: tuple[str, ...]
    script_dir: str | None
    study_dir: str | None
    doc_dir: str
    test_roots: tuple[str, ...]
    authority_module: str
    compat_manifest: str | None
    root_modules: tuple[str, ...]
    root_globs: tuple[str, ...]


CONFIG: AtlasConfig = {
    "title": "trading-connector",
    "tagline": "Provider-isolated custom trading connectors with read-only safety boundaries",
    "package_roots": ("connectors",),
    "script_dir": None,
    "study_dir": None,
    "doc_dir": "docs",
    "test_roots": ("connectors",),
    "authority_module": "scripts/lib/authority.py",
    "compat_manifest": None,
    "root_modules": ("propr_sdk.py",),
    "root_globs": ("deploy_*.py",),
}


def _lines(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8").splitlines())
    except (UnicodeDecodeError, OSError):
        return 0


_DOC_RE = re.compile(r'^\s*(?:"""|\'\'\')(.{0,400}?)(?:"""|\'\'\')', re.S)


def _doc_line(path: Path) -> str:
    """First docstring line, with a regex fallback for syntax newer than this interpreter.

    The atlas must give the same answer under any Python 3 the repo might be built
    with, so a file the local ``ast`` cannot parse still reports its summary instead
    of degrading every such row to ``(unparsed)``.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return "(unreadable)"
    try:
        doc = ast.get_docstring(ast.parse(text)) or ""
    except SyntaxError:
        match = _DOC_RE.match(text)
        doc = match.group(1) if match else ""
    doc = doc.strip()
    if not doc:
        return "-"
    return doc.splitlines()[0].strip().replace("|", "/")[:120]


def _covering(module_path: Path, test_text: dict[str, str]) -> list[str]:
    """Tests that name this module, without letting ``config``/``models`` match everything.

    A bare stem is only searched when it is distinctive (>= 8 chars). Every module
    is also searched by its qualified ``provider.stem`` form and its repo-relative
    path, which is how a test actually imports or cites it.
    """
    stem = module_path.stem
    parent = module_path.parent.name
    qualified = f"{parent}.{stem}"
    rel = module_path.as_posix()
    hits: list[str] = []
    for name, text in test_text.items():
        if rel in text or qualified in text or (len(stem) >= 8 and stem in text):
            hits.append(name)
    return sorted(hits)


def _md_title(path: Path) -> tuple[str, int]:
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return "(unreadable)", 0
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip().replace("|", "/")[:100], len(text.splitlines())
    return "(no h1)", len(text.splitlines())


def _authority_section(repo: Path) -> list[str]:
    lines = [
        "## 1. Authority Map",
        "",
        "One row per stage: who advances it, through which command, and which document "
        "governs it. A command listed here is the sanctioned path; anything else that "
        "looks like it does the same thing is out of scope.",
        "",
        "| Stage | Sanctioned Command | Owner Module | Governing Doc | Verified |",
        "|---|---|---|---|---|",
    ]
    path = repo / str(CONFIG["authority_module"])
    if not path.is_file():
        return [*lines, "| MISSING | `scripts/lib/authority.py` | - | - | no |", ""]
    tree = ast.parse(path.read_text(encoding="utf-8"))
    rows: object = None
    for node in tree.body:
        target = getattr(node, "target", None)
        if isinstance(node, ast.AnnAssign) and getattr(target, "id", "") == "AUTHORITY":
            if node.value is None:
                continue
            rows = ast.literal_eval(node.value)
        elif isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "AUTHORITY":
            rows = ast.literal_eval(node.value)
    if not rows:
        return [*lines, "| none parsed | - | - | - | no |", ""]
    if not isinstance(rows, (list, tuple)):
        raise ValueError("AUTHORITY must be a list or tuple of rows")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("AUTHORITY rows must be mappings")
        doc = row.get("doc") or "-"
        doc_cell = f"`{Path(str(doc)).name}`" if doc != "-" else "-"
        verified = "yes" if row.get("verified") else "**no**"
        lines.append(
            f"| {row.get('stage', '?')} | `{row.get('command', '?')}` | "
            f"`{row.get('module', '-')}` | {doc_cell} | {verified} |"
        )
    lines.append("")
    return lines


def _package_section(repo: Path) -> list[str]:
    lines = [
        "## 2. Package Surface",
        "",
        "Modules grouped by package root. `Covering Tests` counts test files that name "
        "the module stem; a module with none is unverified code.",
        "",
        "| Module | Lines | Purpose | Covering Tests |",
        "|---|---|---|---|",
    ]
    test_text: dict[str, str] = {}
    for root in CONFIG["test_roots"]:
        for tf in sorted((repo / str(root)).rglob("test_*.py")):
            test_text[tf.name] = tf.read_text(encoding="utf-8", errors="ignore")

    seen: set[str] = set()
    for root in CONFIG["package_roots"]:
        for py in sorted((repo / str(root)).rglob("*.py")):
            rel = py.relative_to(repo).as_posix()
            if rel in seen or "__pycache__" in rel:
                continue
            seen.add(rel)
            covering = _covering(py, test_text)
            cov = ", ".join(f"`{c}`" for c in covering[:3]) if covering else "**NONE**"
            if len(covering) > 3:
                cov += f" (+{len(covering) - 3})"
            lines.append(f"| `{rel}` | {_lines(py)} | {_doc_line(py)} | {cov} |")
    for rel_root in CONFIG["root_modules"]:
        py = repo / str(rel_root)
        if py.is_file():
            covering = _covering(py, test_text)
            cov = ", ".join(f"`{c}`" for c in covering[:3]) if covering else "**NONE**"
            lines.append(f"| `{rel_root}` | {_lines(py)} | {_doc_line(py)} | {cov} |")
    for pattern in CONFIG["root_globs"]:
        for py in sorted(repo.glob(str(pattern))):
            if not py.is_file():
                continue
            rel = py.relative_to(repo).as_posix()
            if rel in seen:
                continue
            seen.add(rel)
            covering = _covering(py, test_text)
            cov = ", ".join(f"`{c}`" for c in covering[:3]) if covering else "**NONE**"
            lines.append(f"| `{rel}` | {_lines(py)} | {_doc_line(py)} | {cov} |")
    if len(lines) == 6:
        lines.append("| none parsed | - | - | - |")
    lines.append("")
    return lines


def _cli_section(repo: Path) -> list[str]:
    lines = ["## 3. CLI Surface", ""]
    pyproject = repo / "pyproject.toml"
    entry: dict[str, str] = {}
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        entry = data.get("project", {}).get("scripts", {}) or {}
    if entry:
        lines += ["| Console Script | Target |", "|---|---|"]
        for name, target in sorted(entry.items()):
            lines.append(f"| `{name}` | `{target}` |")
        lines.append("")
    else:
        lines += ["No console script is declared; this repo is consumed as a library.", ""]

    subcommands: set[str] = set()
    for target in entry.values():
        mod_rel = target.split(":")[0].replace(".", "/")
        leaf = mod_rel.split("/")[-1]
        for cand in (
            repo / (mod_rel + ".py"),
            repo / mod_rel / "__init__.py",
            repo / "src" / (mod_rel + ".py"),
            *(repo / str(r) / (leaf + ".py") for r in CONFIG["package_roots"]),
        ):
            if cand.is_file():
                try:
                    tree = ast.parse(cand.read_text(encoding="utf-8"))
                except (SyntaxError, UnicodeDecodeError):
                    continue
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    func = node.func
                    if getattr(func, "attr", "") != "add_parser":
                        continue
                    if node.args and isinstance(node.args[0], ast.Constant):
                        subcommands.add(str(node.args[0].value))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Compare) or len(node.comparators) != 1:
                        continue
                    left = node.left
                    comp = node.comparators[0]
                    if (isinstance(left, ast.Attribute)
                            and left.attr in {"command", "action"}
                            and isinstance(comp, ast.Constant)
                            and isinstance(comp.value, str)):
                        subcommands.add(str(comp.value))
                break
    subcommands = {s for s in subcommands if re.fullmatch(r"[a-z][a-z0-9-]*", s)}
    if subcommands:
        lines += [
            "**Subcommands parsed from the entry module:** "
            + ", ".join(f"`{s}`" for s in sorted(subcommands)),
            "",
        ]
    elif entry:
        lines += ["*No argparse subcommands found by static parse; inspect the entry module.*", ""]
    return lines


def _ops_section(repo: Path) -> list[str]:
    lines = ["## 4. Operational Surface", ""]
    shown = False
    for key in ("script_dir", "study_dir"):
        rel = CONFIG.get(key)
        if not rel:
            continue
        base = repo / str(rel)
        if not base.is_dir():
            continue
        scripts = sorted(
            p for p in base.iterdir()
            if p.is_file() and p.suffix in {".py", ".sh"} and p.name != "__init__.py"
        )
        if not scripts:
            continue
        shown = True
        label = "Scripts" if key == "script_dir" else "Studies"
        lines += [f"**{label} (`{rel}/`, {len(scripts)}):**", "", "| File | Lines | Purpose |", "|---|---|---|"]
        for p in scripts:
            if p.suffix == ".py":
                purpose = _doc_line(p)
            else:
                purpose = "-"
            lines.append(f"| `{rel}/{p.name}` | {_lines(p)} | {purpose} |")
        lines.append("")
    if not shown:
        lines += ["No script or study directory is declared for this repo.", ""]
    return lines


def _docs_section(repo: Path) -> list[str]:
    docs = repo / str(CONFIG["doc_dir"])
    lines = [
        "## 5. Contract Docs",
        "",
        "Every document under `docs/` that carries authority. Read the one a task names "
        "rather than the whole corpus.",
        "",
        "| Doc | Lines | Title |",
        "|---|---|---|",
    ]
    if not docs.is_dir():
        return [*lines, "| none | - | - |", ""]
    for p in sorted(docs.glob("*.md")):
        title, n = _md_title(p)
        lines.append(f"| `docs/{p.name}` | {n} | {title} |")
    subdirs = sorted(d for d in docs.iterdir() if d.is_dir())
    if subdirs:
        lines += ["", "**Subdirectories:** " + ", ".join(f"`docs/{d.name}/`" for d in subdirs), ""]
    lines.append("")
    return lines


def _pins_section(repo: Path) -> list[str]:
    lines = [
        "## 6. Cross-Repo Pins",
        "",
        "Sibling packages this repo resolves from another checkout, and the manifest "
        "that pins their compatibility.",
        "",
    ]
    pyproject = repo / "pyproject.toml"
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        deps = data.get("project", {}).get("dependencies", []) or []
        sources = data.get("tool", {}).get("uv", {}).get("sources", {}) or {}
        related = [d for d in deps if any(k in d for k in ("copytrade", "prop", "connector", "ml4t"))]
        if related:
            lines += ["**Declared sibling dependencies:** " + ", ".join(f"`{d}`" for d in related), ""]
        if sources:
            lines += ["| Source | Pin |", "|---|---|"]
            for name, spec in sorted(sources.items()):
                lines.append(f"| `{name}` | `{json.dumps(spec, sort_keys=True)}` |")
            lines.append("")
    manifest = CONFIG.get("compat_manifest")
    if manifest and (repo / str(manifest)).is_file():
        raw = json.loads((repo / str(manifest)).read_text(encoding="utf-8"))
        lines += [f"**Compatibility manifest** (`{manifest}`):", "", "```json",
                  json.dumps(raw, indent=2, sort_keys=True), "```", ""]
    if len(lines) == 6:
        lines.append("No cross-repo pins declared.")
        lines.append("")
    return lines


def build_atlas(repo: Path = REPO_ROOT, out_path: Path = ATLAS_PATH) -> Path:
    title = str(CONFIG["title"])
    sections = [
        f"# {title} Compiled Repository Atlas",
        "",
        f"> {CONFIG['tagline']}",
        ">",
        "> Auto-generated by `scripts/aistudio/build_atlas.py` from the working tree. "
        "**Do not hand-edit.**",
        "> Refresh: `uv run --frozen python scripts/aistudio/build_atlas.py`.",
        "",
        *_authority_section(repo),
        *_package_section(repo),
        *_cli_section(repo),
        *_ops_section(repo),
        *_docs_section(repo),
        *_pins_section(repo),
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(sections), encoding="utf-8")
    return out_path


if __name__ == "__main__":
    written = build_atlas()
    print(f"Wrote {written} ({written.stat().st_size} bytes)")
