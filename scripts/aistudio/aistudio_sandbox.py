"""Unpack a Repomix XML pack into a temp tree so its files can be inspected."""

from __future__ import annotations

import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


def unpack(xml_path: Path, dest: Path | None = None) -> Path:
    root = dest or Path(tempfile.mkdtemp(prefix="aistudio_pack_"))
    tree = ET.parse(xml_path).getroot()
    n = 0
    for node in tree.iter():
        if node.tag != "file":
            continue
        rel = node.get("path")
        if not rel or rel.startswith(("/", "..")):
            continue
        content = "".join(node.itertext())
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        n += 1
    print(f"unpacked {n} files -> {root}")
    return root


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: aistudio_sandbox.py <pack.xml> [dest]")
    unpack(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
