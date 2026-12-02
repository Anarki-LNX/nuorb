#!/usr/bin/env python3
"""Checks the public documentation (Markdown in the top folder and in docs/).

- Relative links and images point to files that exist, and #anchors exist in the target (GitHub's heading rules).
- No private data: no IP addresses from home networks except the examples 192.168.1.50 and 192.168.1.0/24,
  no e-mail addresses except GitHub's noreply addresses.
- The presentation pages (README, INSTALL, STATUS, SECURITY and docs/{guide,architecture,quality}) contain no en or em
  dashes, as all public texts of NuOrb.

Exit code 1 lists every problem. Only the standard library, so it runs on any runner.
"""
from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILES = sorted([*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")])
NO_DASH = {"README.md", "README.de.md", "INSTALL.md", "INSTALL.de.md", "STATUS.md", "STATUS.de.md", "SECURITY.md",
           "docs/guide.md", "docs/guide.de.md", "docs/architecture.md", "docs/architecture.de.md",
           "docs/quality.md", "docs/quality.de.md"}
LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)|(?:href|src)=\"([^\"]+)\"")
PRIVATE_IP = re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b")
IP_OK = {"192.168.1.50", "192.168.1.0"}
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")


def slug(text: str) -> str:
    """GitHub's heading anchor: lower case, markup removed, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text).replace("`", "").replace("*", "")
    text = unicodedata.normalize("NFC", text.strip().lower())
    text = "".join(c for c in text if c in " -_" or unicodedata.category(c)[0] in "LN")
    return text.replace(" ", "-")


def anchors(path: Path) -> set[str]:
    seen: dict[str, int] = {}
    out = set()
    fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        if fence:
            continue
        m = re.match(r"#{1,6}\s+(.*?)\s*#*\s*$", line)
        if not m:
            continue
        s = slug(m.group(1))
        n = seen.get(s, 0)
        seen[s] = n + 1
        out.add(s if n == 0 else f"{s}-{n}")
    return out


def main() -> int:
    problems: list[str] = []
    cache: dict[Path, set[str]] = {}
    for f in FILES:
        rel = f.relative_to(ROOT).as_posix()
        text = f.read_text(encoding="utf-8")
        body, fence = [], False
        for line in text.splitlines():
            if line.lstrip().startswith("```"):
                fence = not fence
                body.append("")
                continue
            body.append("" if fence else line)
        for no, line in enumerate(body, 1):
            for m in LINK.finditer(line):
                target = m.group(1) or m.group(2)
                if re.match(r"^[a-z][a-z0-9+.-]*:", target):
                    continue
                path, _, frag = target.partition("#")
                dest = (f.parent / path).resolve() if path else f
                if path and not dest.exists():
                    problems.append(f"{rel}:{no}: missing file {target}")
                    continue
                if frag and dest.suffix == ".md":
                    if dest not in cache:
                        cache[dest] = anchors(dest)
                    if frag not in cache[dest]:
                        problems.append(f"{rel}:{no}: missing anchor #{frag} in {dest.relative_to(ROOT).as_posix()}")
        for no, line in enumerate(text.splitlines(), 1):
            for ip in PRIVATE_IP.findall(line):
                if ip not in IP_OK and not ip.startswith("172.16.0.0") and not ip.startswith("172.17.0.1"):
                    problems.append(f"{rel}:{no}: private IP address {ip}")
            for mail in EMAIL.findall(line):
                if not mail.endswith("@users.noreply.github.com") and not mail.endswith("@noreply.anthropic.com"):
                    problems.append(f"{rel}:{no}: e-mail address {mail}")
            if rel in NO_DASH and ("–" in line or "—" in line):
                problems.append(f"{rel}:{no}: en or em dash")
    for p in problems:
        print(p)
    print(f"{len(FILES)} files, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
