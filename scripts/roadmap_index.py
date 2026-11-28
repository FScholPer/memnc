#!/usr/bin/env python
"""Build docs/roadmap.index.md — a compact section -> line map of the roadmap.

The roadmap is ~3.4k lines, so an agent that reads a window of it easily concludes
"section X does not exist". This index is small enough to paste into a prompt and
tells the reader exactly which line to open.

Usage: python scripts/roadmap_index.py [docs/roadmap.md]
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
SECTION_ID = re.compile(r"(?:§\s*)?(\d+(?:\.\d+)+[a-z]?)")


def build(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    heads: list[tuple[int, int, str, list[str]]] = []
    for no, line in enumerate(lines, start=1):
        m = HEADING.match(line)
        if not m:
            continue
        ids = SECTION_ID.findall(m.group(2))
        heads.append((no, len(m.group(1)), m.group(2).strip(), ids))

    out = [
        f"# {path.name} index",
        "",
        f"{len(lines)} lines, {len(heads)} headings. Open a range with "
        "read_file(path, offset=<line>, limit=<n>) — never read the whole file.",
        "Sections are listed with their line numbers; sub-entries are indented by level.",
        "",
    ]
    for no, level, title, ids in heads:
        indent = "  " * (level - 1)
        tag = f" [{', '.join(dict.fromkeys(ids))}]" if ids else ""
        out.append(f"{indent}- {no}: {title}{tag}")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/roadmap.md")
    dst = src.with_name(src.stem + ".index.md")
    dst.write_text(build(src), encoding="utf-8")
    print(f"{src} -> {dst} ({len(dst.read_text(encoding='utf-8').splitlines())} lines)")
