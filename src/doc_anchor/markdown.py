"""A small Markdown reader focused on links, inline code, headings, and commands."""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Set, Tuple

TICK = chr(96)


@dataclass
class Segment:
    line: int
    text: str
    kind: str  # "inline" or "shell"
    col: int = 0
    block: int = -1


@dataclass
class Link:
    line: int
    col: int
    target: str


@dataclass
class Directive:
    line: int
    action: str
    args: List[str]


@dataclass
class Document:
    path: str
    text: str
    lines: List[str] = field(default_factory=list)
    segments: List[Segment] = field(default_factory=list)
    links: List[Link] = field(default_factory=list)
    anchors: Set[str] = field(default_factory=set)
    directives: List[Directive] = field(default_factory=list)
    suppressed: Dict[int, Set[str]] = field(default_factory=dict)
    ignore_file: bool = False

    def is_suppressed(self, line: int, code: str) -> bool:
        codes = self.suppressed.get(line, set())
        return self.ignore_file or "*" in codes or code in codes

    def suppress(self, line: int, codes: List[str]) -> None:
        self.suppressed.setdefault(line, set()).update(codes or ["*"])


SHELL_LANGS = {"", "sh", "bash", "shell", "zsh", "console", "terminal", "shell-session", "fish"}
FENCE = re.compile(r"^\s{0,8}(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}|~{3,})(.*)$")
INLINE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
REFDEF = re.compile(r"^ {0,3}\[([^\]]+)\]:\s*(.*)$")
HTML_ID = re.compile(r"""<[a-zA-Z][^>]*?\s(?:id|name)\s*=\s*["']([^"']+)["']""")
COMMAND = re.compile(
    r"^(?:\$\s+|(?:[A-Z_][A-Z0-9_]*=\S+\s+))*"
    r"(?:npm|pnpm|yarn|bun|make|gmake|python3?|bash|sh|node|ruby|cd|uv\s+run|poetry\s+run|pipenv\s+run)(?:\s|$)|^\./\S+"
)


def slugify(heading: str) -> str:
    """Approximate GitHub's heading anchor algorithm."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text).strip().lower().replace(TICK, "").replace("*", "")
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch in "-_ " or cat[0] in "LN" or cat in ("Mn", "Mc"):
            out.append("-" if ch == " " else ch)
    return "".join(out)


def blank(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def parse_destination(text: str, start: int, inline: bool = True) -> Optional[Tuple[int, str, int]]:
    """Read a Markdown destination starting at start."""
    i = start
    while i < len(text) and text[i] in " \t":
        i += 1
    if i >= len(text):
        return None
    if text[i] == "<":
        end = text.find(">", i + 1)
        if end < 0:
            return None
        col, value = i + 1, text[i + 1:end]
        i = end + 1
    else:
        col = i
        depth = 0
        while i < len(text):
            ch = text[i]
            if ch == "\\" and i + 1 < len(text):
                i += 2
                continue
            if ch.isspace():
                break
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    break
                depth -= 1
            i += 1
        value = text[col:i]
    end = i
    if inline:
        while i < len(text) and text[i].isspace():
            i += 1
        if i < len(text) and text[i] in "\"'(":
            quote = ")" if text[i] == "(" else text[i]
            close = text.find(quote, i + 1)
            if close < 0:
                return None
            i = close + 1
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text) or text[i] != ")":
            return None
        end = i + 1
    return col, value, end


def iter_links(masked: str) -> Iterator[Tuple[int, str]]:
    i = 0
    while True:
        pos = masked.find("](", i)
        if pos < 0:
            break
        i = pos + 2
        if masked.rfind("[", 0, pos) < 0:
            continue
        parsed = parse_destination(masked, pos + 2)
        if parsed is not None:
            col, value, end = parsed
            if value:
                yield col, value
            i = max(i, end)


def is_command(text: str) -> bool:
    return bool(COMMAND.match(text))


def parse_document(path: str, text: str) -> Document:
    text = text.lstrip("\ufeff")
    doc = Document(path=path, text=text, lines=text.splitlines())
    prose: Dict[int, str] = {}
    fence_char = ""
    fence_len = 0
    block = 0
    blocks: Dict[int, List[Tuple[int, str]]] = {}
    block_langs: Dict[int, str] = {}

    start = 0
    if doc.lines and doc.lines[0].strip() == "---":
        for j in range(1, len(doc.lines)):
            if doc.lines[j].strip() in ("---", "..."):
                start = j + 1
                break

    for idx in range(start, len(doc.lines)):
        raw = doc.lines[idx]
        n = idx + 1
        if fence_char:
            close = re.match(r"^\s*(`+|~+)\s*$", raw)
            if close and close.group(1)[0] == fence_char and len(close.group(1)) >= fence_len:
                fence_char = ""
                continue
            blocks[block].append((n, raw))
            continue
        m = FENCE.match(raw)
        if m and not (m.group(1)[0] == TICK and TICK in m.group(2)):
            fence_char = m.group(1)[0]
            fence_len = len(m.group(1))
            block += 1
            blocks[block] = []
            info = m.group(2).strip()
            block_langs[block] = info.split()[0].lower().strip("{}.,") if info else ""
            continue
        prose[n] = raw

    regions: List[Tuple[int, int, List[str]]] = []
    region_start: Optional[Tuple[int, List[str]]] = None
    in_comment = False
    comment_start = 0
    comment_parts: List[str] = []

    def handle_directive(line: int, end_line: int, content: str, standalone: bool) -> None:
        nonlocal region_start
        content = content.strip()
        if not content.startswith("doc-anchor:"):
            return
        parts = content[len("doc-anchor:"):].replace(",", " ").split()
        if not parts:
            raise ValueError(f"{path}:{line}: empty doc-anchor directive")
        action, args = parts[0], parts[1:]
        doc.directives.append(Directive(line, action, args))
        if action == "ignore-file":
            doc.ignore_file = True
        elif action == "ignore":
            doc.suppress(end_line + 1 if standalone else line, args)
        elif action == "off":
            region_start = (line, args)
        elif action == "on":
            if region_start:
                regions.append((region_start[0], line, region_start[1]))
            region_start = None
        elif action in ("track", "env"):
            if not args:
                raise ValueError(f"{path}:{line}: '{action}' directive needs at least one target")
        else:
            raise ValueError(f"{path}:{line}: unknown doc-anchor directive '{action}'")

    for n in list(prose):
        raw = prose[n]
        if in_comment:
            end = raw.find("-->")
            if end < 0:
                comment_parts.append(raw)
                prose[n] = blank(raw, 0, len(raw))
                continue
            comment_parts.append(raw[:end])
            raw = blank(raw, 0, end + 3)
            handle_directive(comment_start, n, "\n".join(comment_parts), True)
            in_comment = False

        # Inline code takes precedence over comment markers inside it.
        detection = raw
        for cm in INLINE.finditer(raw):
            detection = blank(detection, cm.start(), cm.end())
        cursor = 0
        while True:
            a = detection.find("<!--", cursor)
            if a < 0:
                break
            b = raw.find("-->", a + 4)
            if b < 0:
                in_comment = True
                comment_start = n
                comment_parts = [raw[a + 4:]]
                raw = blank(raw, a, len(raw))
                break
            content = raw[a + 4:b]
            standalone = not (raw[:a] + raw[b + 3:]).strip()
            raw = blank(raw, a, b + 3)
            detection = blank(detection, a, b + 3)
            handle_directive(n, n, content, standalone)
            cursor = b + 3
        prose[n] = raw

    if region_start:
        regions.append((region_start[0], len(doc.lines), region_start[1]))
    for a, b, codes in regions:
        for n in range(a, b + 1):
            doc.suppress(n, codes)

    used: Dict[str, int] = {}

    def add_heading(value: str) -> None:
        custom = re.search(r"\s*\{#([^}]+)\}\s*$", value)
        if custom:
            doc.anchors.add(custom.group(1))
            value = value[:custom.start()]
        slug = slugify(value)
        candidate = slug
        if candidate in used:
            count = used[slug]
            while True:
                count += 1
                candidate = f"{slug}-{count}"
                if candidate not in used:
                    break
            used[slug] = count
        used.setdefault(candidate, 0)
        doc.anchors.add(candidate)

    for n, raw in prose.items():
        masked = raw
        for m in INLINE.finditer(raw):
            content = m.group(2)
            stripped = content.strip()
            if stripped:
                col = m.start(2) + len(content) - len(content.lstrip())
                doc.segments.append(Segment(n, stripped, "inline", col))
            masked = blank(masked, m.start(), m.end())

        heading = ATX.match(raw)
        if heading:
            value = heading.group(2) or ""
            value = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", value)
            add_heading(value)
        elif re.fullmatch(r" {0,3}(?:=+|-+)\s*", raw) and n - 1 in prose:
            prev = prose[n - 1]
            if prev.strip() and not re.match(r"\s*(?:[-*+>](?:\s|$)|\d+[.)]\s|#{1,6}\s|\|)", prev):
                add_heading(prev.strip())

        for m in HTML_ID.finditer(masked):
            doc.anchors.add(m.group(1))

        ref = REFDEF.match(masked)
        if ref and not ref.group(1).startswith("^"):
            parsed = parse_destination(masked, ref.start(2), inline=False)
            if parsed and parsed[1]:
                doc.links.append(Link(n, parsed[0], parsed[1]))
            continue
        for col, value in iter_links(masked):
            doc.links.append(Link(n, col, value))

    for bid, entries in blocks.items():
        if block_langs.get(bid, "") not in SHELL_LANGS:
            continue
        prompted = any(re.match(r"^\s*\$ ", line) for _, line in entries)
        heredoc: Optional[str] = None
        pending: Optional[Segment] = None
        for n, raw in entries:
            line = raw.strip()
            if heredoc is not None:
                if line == heredoc:
                    heredoc = None
                continue
            col = len(raw) - len(raw.lstrip())
            if pending is None:
                if not line or line.startswith("#"):
                    continue
                if prompted:
                    pm = re.match(r"\$\s+", line)
                    if not pm:
                        continue
                    col += pm.end()
                    line = line[pm.end():]
                if not block_langs.get(bid) and not prompted and not is_command(line):
                    continue
            hd = re.search(r"""(?<!<)<<(?!<)-?\s*['"]?([A-Za-z_][A-Za-z0-9_]*)['"]?""", line)
            continued = line.endswith("\\")
            piece = line[:-1].rstrip() if continued else line
            if pending is None:
                pending = Segment(n, piece, "shell", col, bid)
            else:
                pending.text += " " + piece
            if not continued:
                doc.segments.append(pending)
                pending = None
                if hd:
                    heredoc = hd.group(1)
        if pending is not None:
            doc.segments.append(pending)

    doc.segments.sort(key=lambda s: (s.line, s.col))
    return doc
