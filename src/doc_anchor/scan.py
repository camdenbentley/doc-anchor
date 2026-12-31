"""Extract documentation references and compare them with the repository."""

from __future__ import annotations

import difflib
import html
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote

from .history import history
from .markdown import Document, Segment, is_command
from .pycli import check_python, index as index_python
from .project import (
    DOC_EXTS, KNOWN_NAMES, TEXT_EXTS, DocAnchorError, Project,
    is_private_env, make_matches, matches, normalize,
)

RULES: Dict[str, Tuple[str, str]] = {
    "DA001": ("error", "Missing local link target"),
    "DA002": ("warning", "Missing heading anchor"),
    "DA003": ("error", "Missing file or directory referenced in documentation"),
    "DA004": ("error", "Missing documented command, script, or Makefile target"),
    "DA005": ("error", "Missing code symbol"),
    "DA006": ("error", "Invalid source line reference"),
    "DA007": ("error", "Environment variable not found in project files"),
    "DA008": ("warning", "Reference differs in letter case from the actual path"),
    "DA009": ("error", "Unknown option for a documented Python command"),
    "DA010": ("error", "Referenced source changed since the documentation was approved"),
    "DA011": ("warning", "New documentation dependency is not recorded in the lockfile"),
    "DA012": ("warning", "Lockfile entry is no longer referenced"),
}

FILE_EXTS = TEXT_EXTS | {
    ".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp", ".ico", ".pdf", ".lock",
    ".csv", ".tsv", ".ipynb", ".lockb", ".mod", ".sum", ".service", ".conf",
}
DEFAULT_EXCLUDE = [
    "CHANGELOG.md", "CHANGES.md", "HISTORY.md", "RELEASES.md",
    "**/changelog/**", "**/changelogs/**",
]
AGENT_NAMES = {"AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", "GEMINI.md", "SKILL.md", ".cursorrules"}
AGENT_PATTERNS = [
    ".github/copilot-instructions.md", ".github/instructions/**", ".github/prompts/**",
    ".github/agents/**", ".cursor/**", ".claude/**", ".agents/**", ".windsurf/**",
]
DOMAIN = re.compile(
    r"^(?:www\.)?(?:[\w-]+\.)+(?:com|org|net|io|dev|ai|app|co|edu|gov|uk|de|me|info)(?:/|$)", re.I
)
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
PATH_CHARS = re.compile(r"^[\w.\-/+~]+$")
HASH_LINES = re.compile(r"^L(\d+)(?:C\d+)?(?:-L?(\d+)(?:C\d+)?)?$")
COLON_LINES = re.compile(r"^(.*?):(\d+)(?:-(\d+))?$")

LOCK_NAME = ".doc-anchor.lock.json"
CONFIG_NAME = ".doc-anchor.json"


@dataclass
class Edit:
    col: int
    old: str
    new: str


@dataclass
class Finding:
    code: str
    doc: str
    line: int
    target: str
    message: str
    severity: str = ""
    suggestions: List[str] = field(default_factory=list)
    edit: Optional[Edit] = None

    def __post_init__(self) -> None:
        if not self.severity:
            self.severity = RULES[self.code][0]

    def to_dict(self, include_edit: bool = False) -> Dict:
        data = {
            "code": self.code,
            "severity": self.severity,
            "doc": self.doc,
            "line": self.line,
            "target": self.target,
            "message": self.message,
            "suggestions": self.suggestions,
        }
        if include_edit and self.edit:
            data["fix"] = {"column": self.edit.col + 1, "old": self.edit.old, "new": self.edit.new}
        return data


@dataclass
class Report:
    documents: List[str] = field(default_factory=list)
    findings: List[Finding] = field(default_factory=list)
    references: int = 0
    dependencies: Dict[str, Dict[str, int]] = field(default_factory=dict)
    suppressed: int = 0
    baseline_hidden: int = 0

    def sort(self) -> None:
        self.findings.sort(key=lambda f: (f.doc, f.line, f.code, f.target))


def is_markdown(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in DOC_EXTS


def is_agent_doc(path: str) -> bool:
    return posixpath.basename(path) in AGENT_NAMES or matches(path, AGENT_PATTERNS) and (
        is_markdown(path) or path.endswith(".txt")
    )


def discover(
    project: Project,
    selected: Optional[Sequence[str]] = None,
    agent_only: bool = False,
    include: Optional[Sequence[str]] = None,
    exclude: Optional[Sequence[str]] = None,
) -> List[str]:
    excludes = list(DEFAULT_EXCLUDE) + list(exclude or [])

    def candidate(p: str) -> bool:
        return is_markdown(p) or posixpath.basename(p) == ".cursorrules"

    if selected:
        result = set()
        for sel in selected:
            sel = sel.replace("\\", "/")
            if sel.startswith("./"):
                sel = sel[2:]
            norm = normalize("", sel)
            if norm is not None and project.is_file(norm):
                result.add(norm)
                continue
            found = [
                p for p in project.files
                if candidate(p) and (
                    matches(p, [sel]) or (norm is not None and project.is_dir(norm) and (norm == "" or p.startswith(norm + "/")))
                )
            ]
            if not found:
                raise DocAnchorError(f"no documents match '{sel}'")
            result.update(found)
        paths = sorted(result)
        return [p for p in paths if not matches(p, exclude or []) and (not agent_only or is_agent_doc(p))]

    result_list = []
    for p in project.files:
        if not candidate(p):
            continue
        if include and not matches(p, include):
            continue
        if matches(p, excludes):
            continue
        if agent_only and not is_agent_doc(p):
            continue
        result_list.append(p)
    return result_list


def placeholder(text: str) -> bool:
    return (
        any(c in text for c in "<>{}$*[]|")
        or "..." in text
        or "…" in text
        or text in ("-", "--")
    )


def has_file_extension(path: str) -> bool:
    name = posixpath.basename(path.rstrip("/"))
    return name in KNOWN_NAMES or PurePosixPath(name).suffix.lower() in FILE_EXTS


def split_shell(text: str) -> List[List[str]]:
    """Split a shell line into simple commands. Never executes anything."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return []
    commands: List[List[str]] = []
    current: List[str] = []
    for tok in tokens:
        if tok.startswith("#"):
            break
        if tok and all(c in ";&|()" for c in tok):
            if current:
                commands.append(current)
                current = []
            continue
        current.append(tok)
    if current:
        commands.append(current)
    return commands


class Scanner:
    def __init__(
        self,
        project: Project,
        strict: bool = False,
        disable: Optional[Sequence[str]] = None,
        ignore_targets: Optional[Sequence[str]] = None,
    ):
        self.p = project
        self.strict = strict
        self.disable = set(disable or [])
        self.ignore_targets = list(ignore_targets or [])
        unknown = self.disable - set(RULES)
        if unknown:
            raise DocAnchorError("unknown rule code(s): " + ", ".join(sorted(unknown)))
        self.report = Report()
        self.doc: Document
        self._seen = set()

    def scan(self, documents: Sequence[str]) -> Report:
        self.report = Report(documents=list(documents))
        self._seen = set()
        self._clones = {}
        self._created = {}
        for path in documents:
            doc = self.p.document(path)
            if doc is None:
                raise DocAnchorError(f"cannot read document as UTF-8 text: {path}")
            self.doc = doc
            self.report.dependencies[path] = {}
            if doc.ignore_file:
                continue
            self._scan_doc(doc)
        self.report.sort()
        return self.report

    def ignored(self, target: str) -> bool:
        return bool(self.ignore_targets) and matches(target, self.ignore_targets)

    def add(
        self,
        code: str,
        line: int,
        target: str,
        message: str,
        suggestions: Optional[List[str]] = None,
        severity: str = "",
        edit: Optional[Edit] = None,
    ) -> None:
        if code in self.disable or self.ignored(target):
            return
        if self.doc.is_suppressed(line, code):
            self.report.suppressed += 1
            return
        key = (code, self.doc.path, line, target)
        if key in self._seen:
            return
        self._seen.add(key)
        self.report.findings.append(
            Finding(code, self.doc.path, line, target, message, severity, suggestions or [], edit)
        )

    def depend(self, path: str, line: int, symbol: Optional[str] = None, explicit: bool = False) -> None:
        if not self.p.is_file(path) or is_private_env(path):
            return
        if path in (LOCK_NAME, CONFIG_NAME) or (path == self.doc.path and not explicit):
            return
        if is_markdown(path) and not explicit:
            return
        if self.p.read(path) is None:
            return
        if self.doc.is_suppressed(line, "DA010"):
            return
        if self.ignored(path):
            return
        key = path if symbol is None else f"{path}::{symbol}"
        deps = self.report.dependencies[self.doc.path]
        deps.setdefault(key, line)

    def column(self, line: int, col: Optional[int], literal: str) -> Optional[int]:
        if not (1 <= line <= len(self.doc.lines)) or not literal:
            return None
        raw = self.doc.lines[line - 1]
        if col is not None and raw[col:col + len(literal)] == literal:
            return col
        # Locate a complete path token, avoiding partial replacements.
        pattern = r"(?<![\w./+-])" + re.escape(literal) + r"(?![\w./+-])"
        found = [m.start() for m in re.finditer(pattern, raw)]
        return found[0] if len(found) == 1 else None

    def missing_path(
        self,
        code: str,
        line: int,
        target: str,
        base: str,
        literal: Optional[str] = None,
        col: Optional[int] = None,
        severity: str = "",
        link: bool = False,
        allow_fix: bool = True,
        alternatives: Sequence[str] = (),
    ) -> None:
        normalized = normalize(base, target)
        corrected = self.p.exact_case(normalized) if normalized else None
        suggestions = [corrected] if corrected else self.p.similar_paths(target)
        edit = None
        unique = None
        historical: List[str] = []
        split_history = False
        if not corrected:
            h = history(self.p)
            for candidate_base in dict.fromkeys([base, *alternatives]):
                candidate_path = normalize(candidate_base, target)
                renamed = h.renamed(candidate_path)
                if renamed is not None and renamed not in historical:
                    historical.append(renamed)
                if candidate_path:
                    latest = next((ch for ch in h.changes
                                   if candidate_path in ch.files or candidate_path in ch.directories), None)
                    if latest and candidate_path not in latest.files:
                        choices = latest.directories[candidate_path]
                        if len(choices) != 1 or None in choices:
                            split_history = True
        if corrected:
            unique = corrected
        elif historical:
            suggestions = historical + [p for p in suggestions if p not in historical]
            suggestions = suggestions[:3]
            if len(historical) == 1:
                unique = historical[0]
        elif split_history:
            unique = None
        else:
            moved = self.p.moved_candidates(target)
            if len(moved) == 1:
                unique = moved[0]
        literal = target if literal is None else literal
        if unique is not None and allow_fix:
            position = self.column(line, col, literal)
            if position is not None:
                if target.startswith("/"):
                    new = "/" + unique
                else:
                    new = posixpath.relpath(unique or ".", base or ".")
                    if target.startswith("./") and not new.startswith("../"):
                        new = "./" + new
                if target.endswith("/") and not new.endswith("/"):
                    new += "/"
                if link:
                    from urllib.parse import quote
                    new = quote(new, safe="/._-~")
                edit = Edit(position, literal, new)
        if corrected:
            self.add("DA008", line, target, f"'{target}' differs in case; actual path is '{corrected}'",
                     suggestions, edit=edit)
        else:
            noun = "link target" if link else "path"
            self.add(code, line, target, f"{noun} '{target}' does not exist", suggestions, severity, edit)

    def check_case(self, path: str, line: int, target: str) -> bool:
        corrected = self.p.exact_case(path)
        if corrected:
            self.add("DA008", line, target, f"'{target}' differs in case; actual path is '{corrected}'", [corrected])
            return True
        return False

    def _scan_doc(self, doc: Document) -> None:
        for link in doc.links:
            self.check_link(link.line, link.col, link.target)

        cwd: Optional[str] = None
        unknown_cwd = False
        current_block = -1
        for seg in doc.segments:
            if seg.kind == "shell":
                if seg.block != current_block:
                    current_block = seg.block
                    cwd = None
                    unknown_cwd = False
                cwd, unknown_cwd = self.check_command(seg, cwd, unknown_cwd)
            else:
                text = seg.text
                if is_command(text) and any(c.isspace() for c in text):
                    self.check_command(seg, None, False)
                elif any(c.isspace() for c in text.strip()) and self.is_console_command(text):
                    self.check_command(seg, None, False)
                elif text.startswith("env:") and re.fullmatch(r"env:[A-Z_][A-Z0-9_]*", text):
                    self.check_env(seg.line, text[4:])
                else:
                    self.check_inline(seg)

        for d in doc.directives:
            if d.action == "track":
                for target in d.args:
                    self.check_inline(Segment(d.line, target, "inline", -1), directive=True)
            elif d.action == "env":
                for target in d.args:
                    self.check_env(d.line, target)

    def check_env(self, line: int, name: str) -> None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise DocAnchorError(f"{self.doc.path}:{line}: invalid environment variable name '{name}'")
        self.report.references += 1
        if not self.p.has_env(name):
            self.add("DA007", line, name, f"environment variable '{name}' was not found in project files")

    def check_lines(self, path: str, line: int, target: str, first: int, last: Optional[int]) -> None:
        text = self.p.read(path)
        if text is None:
            return
        count = len(text.splitlines())
        end = first if last is None else last
        if first < 1 or end < first or end > count:
            self.add("DA006", line, target, f"'{target}' is outside the valid line range of '{path}' ({count} lines)")

    def check_link(self, line: int, col: int, raw: str) -> None:
        target = html.unescape(raw)
        target = re.sub(r"\\([\\() ])", r"\1", target)
        if SCHEME.match(target) and not COLON_LINES.match(target):
            return
        if target.startswith("//") or placeholder(target):
            return
        if self.ignored(target):
            return
        path_part, _, fragment = target.partition("#")
        path_part = path_part.split("?", 1)[0]
        path_part = unquote(path_part)
        fragment = unquote(fragment)
        base = posixpath.dirname(self.doc.path)

        if not path_part:
            resolved: Optional[str] = self.doc.path
        else:
            resolved = normalize(base, path_part)
            if resolved is None:
                return  # Outside the scanned repository.
        self.report.references += 1
        assert resolved is not None

        if not self.p.exists(resolved):
            corrected = self.p.exact_case(resolved)
            # Rendered documentation sites may link to extensionless pages.
            if not corrected and not path_part.endswith("/") and resolved:
                for ext in (".md", ".markdown", "/index.md", "/README.md"):
                    if self.p.is_file(resolved + ext):
                        resolved = resolved + ext
                        break
            if not self.p.exists(resolved) or (corrected and not self.p.exists(resolved)):
                original_path = raw.partition("#")[0].split("?", 1)[0]
                self.missing_path(
                    "DA001", line, path_part, base,
                    literal=original_path, col=col, link=True,
                    allow_fix=bool(original_path),
                )
                return

        self.check_case(resolved, line, target)
        self.depend(resolved, line)
        if not fragment or not self.p.is_file(resolved):
            return
        if is_markdown(resolved):
            other = self.p.document(resolved)
            if other is None:
                return
            if fragment in ("", "top") or fragment in other.anchors:
                return
            if fragment.startswith("user-content-") and fragment[len("user-content-"):] in other.anchors:
                return
            close = difflib.get_close_matches(fragment, sorted(other.anchors), n=3, cutoff=0.5)
            self.add("DA002", line, target, f"anchor '#{fragment}' was not found in '{resolved}'",
                     ["#" + c for c in close])
        else:
            m = HASH_LINES.match(fragment)
            if m:
                self.check_lines(resolved, line, target, int(m.group(1)), int(m.group(2)) if m.group(2) else None)

    def resolve_loose(self, path: str, bases: Optional[Sequence[str]] = None) -> Optional[str]:
        docdir = posixpath.dirname(self.doc.path)
        if bases is None:
            bases = [docdir, ""]
        for base in bases:
            p = normalize(base, path)
            if p is not None and self.p.exists(p) and not self.p.exact_case(p):
                return p
        for base in bases:
            p = normalize(base, path)
            if p is not None and self.p.exists(p):
                return p
        return None

    def check_inline(self, seg: Segment, directive: bool = False) -> None:
        text = seg.text
        line = seg.line
        if not directive and self.ignored(text):
            return
        symbol: Optional[str] = None
        path = text
        if "::" in text:
            path, symbol = text.split("::", 1)
            if not path or not symbol:
                return
        line_range: Optional[Tuple[int, int]] = None
        if symbol is None:
            m = COLON_LINES.match(path)
            if m:
                path = m.group(1)
                line_range = (int(m.group(2)), int(m.group(3) or m.group(2)))
            elif "#" in path:
                p, _, frag = path.partition("#")
                hm = HASH_LINES.match(frag)
                if hm:
                    path = p
                    line_range = (int(hm.group(1)), int(hm.group(2) or hm.group(1)))

        if not path:
            return
        if not directive:
            if placeholder(path) or not PATH_CHARS.fullmatch(path):
                return
            if path.startswith(("/", "~", "@", "-")) or DOMAIN.match(path) and not self.resolve_loose(path):
                return
            if path in (".", "..", "./", "../"):
                return
        else:
            if path.startswith(("/", "~")):
                if not (path.startswith("/") and self.p.root):
                    raise DocAnchorError(f"{self.doc.path}:{line}: track path must be inside the repository: '{path}'")

        explicit = directive or symbol is not None
        docdir = posixpath.dirname(self.doc.path)
        bases = ["", docdir] if directive else [docdir, ""]

        # Decide whether ordinary inline code is intended to be a repository path.
        looks = explicit or line_range is not None and (has_file_extension(path) or "/" in path)
        severity = ""
        if not looks:
            if path.startswith(("./", "../")):
                looks = True
            elif "/" in path:
                first = path.split("/", 1)[0]
                first_is_dir = any(self.p.is_dir(normalize(b, first)) for b in bases) if first not in ("", ".", "..") else False
                looks = first_is_dir or has_file_extension(path)
            elif has_file_extension(path):
                if self.resolve_loose(path, bases) or self.p.suffix_matches(path):
                    looks = True
                elif self.strict and not re.match(r"^(?:Node|Vue|React|Next|Nuxt|Express|Angular|Three|D3|Chart|Nest|Deno)\.[jJ][sS]$", path):
                    looks = True
                    severity = "warning"
            elif path in KNOWN_NAMES:
                looks = True
        if not looks:
            return

        possible = [normalize(b, path) for b in bases]
        if all(p is None for p in possible):
            if directive:
                raise DocAnchorError(f"{self.doc.path}:{line}: tracked path escapes the repository: '{path}'")
            return

        self.report.references += 1
        resolved = self.resolve_loose(path, bases)
        if resolved is None and not path.startswith(("../", "./", "/")):
            suffixes = self.p.suffix_matches(path)
            if suffixes:
                if len(suffixes) == 1:
                    resolved = suffixes[0]
                else:
                    # Ambiguous shorthand: valid if at least one occurrence has the symbol.
                    if symbol is not None:
                        valid = []
                        for s in suffixes:
                            try:
                                if self.p.is_file(s) and self.p.symbol(s, symbol):
                                    valid.append(s)
                            except DocAnchorError:
                                continue
                        if len(valid) == 1:
                            resolved = valid[0]
                        elif valid:
                            return
                        else:
                            self.add("DA005", line, text, f"symbol '{symbol}' was not found in any '{path}'")
                            return
                    else:
                        return

        if resolved is None:
            # Prefer the root when the first component exists there.
            base = docdir
            first = path.split("/", 1)[0]
            if not path.startswith((".", "/")):
                if self.p.is_dir(normalize("", first)) or directive:
                    base = ""
                elif not self.p.is_dir(normalize(docdir, first)):
                    base = ""
            self.missing_path(
                "DA003", line, path, base, literal=path,
                col=seg.col if seg.col >= 0 else None,
                severity=severity, allow_fix=True,
                alternatives=bases,
            )
            return

        self.check_case(resolved, line, path)
        if symbol is not None:
            if not self.p.is_file(resolved):
                self.add("DA005", line, text, f"cannot find symbol '{symbol}': '{resolved}' is not a file")
                return
            if self.p.read(resolved) is None:
                return
            try:
                found = self.p.symbol(resolved, symbol)
            except DocAnchorError as exc:
                self.add("DA005", line, text, str(exc), severity="warning")
                return
            if found is None:
                names = self.p.symbol_names(resolved)
                close = difflib.get_close_matches(symbol, names, n=3, cutoff=0.5)
                self.add("DA005", line, text, f"symbol '{symbol}' was not found in '{resolved}'",
                         [f"{resolved}::{c}" for c in close])
                return
            self.depend(resolved, line, symbol=symbol, explicit=True)
            return

        if line_range and self.p.is_file(resolved):
            self.check_lines(resolved, line, text, line_range[0], line_range[1])
        if directive and self.p.is_dir(resolved):
            # Explicit directory tracking includes all indexed files below it.
            prefix = resolved + "/" if resolved else ""
            for p in self.p.files:
                if p.startswith(prefix):
                    self.depend(p, line, explicit=True)
            # Track the directory membership through a synthetic? Individual files suffice,
            # but added files would not register. Store nothing extra here.
            return
        self.depend(resolved, line, explicit=directive)

    def is_console_command(self, text: str) -> bool:
        commands = split_shell(text)
        if not commands:
            return False
        tokens = commands[0]
        while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
            tokens = tokens[1:]
        if len(tokens) >= 2 and tokens[:2] in (["uv", "run"], ["poetry", "run"], ["pipenv", "run"]):
            tokens = tokens[2:]
        return bool(tokens) and index_python(self.p).entry(tokens[0], self.fallback_dirs()) is not None

    def fallback_dirs(self) -> List[str]:
        dirs = [""]
        d = posixpath.dirname(self.doc.path)
        chain = []
        while d:
            chain.append(d)
            d = posixpath.dirname(d)
        for d in chain:
            if d not in dirs:
                dirs.append(d)
        return dirs

    def check_command(
        self, seg: Segment, cwd: Optional[str], unknown: bool
    ) -> Tuple[Optional[str], bool]:
        clone_key = (self.doc.path, seg.block)
        if not hasattr(self, "_clones"):
            self._clones = {}
        for original in split_shell(seg.text):
            tokens = list(original)
            python_paths: List[str] = []
            for prefix in tokens:
                if prefix.startswith("PYTHONPATH="):
                    for value in prefix.split("=", 1)[1].split(":"):
                        if value and not placeholder(value) and not value.startswith(("/", "~")):
                            normalized = normalize(cwd or "", value)
                            if normalized is not None:
                                python_paths.append(normalized)
                if not (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", prefix)
                        or prefix in ("sudo", "time", "exec", "command", "$", "env")):
                    break
            while tokens and (
                re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0])
                or tokens[0] in ("sudo", "time", "exec", "command", "$", "env")
            ):
                tokens.pop(0)
            # Remove redirections.
            for i, tok in enumerate(tokens):
                if re.match(r"^(?:\d*)?(?:>>?|<)", tok):
                    tokens = tokens[:i]
                    break
            if not tokens:
                continue

            wrapped = False
            if len(tokens) >= 2 and tokens[:2] in (
                ["uv", "run"], ["poetry", "run"], ["pipenv", "run"], ["pdm", "run"], ["hatch", "run"]
            ):
                tokens = tokens[2:]
                wrapped = True
                while tokens and tokens[0].startswith("-"):
                    # Wrapper options with values are ambiguous; skip complex forms.
                    if tokens[0] in ("--with", "--python", "-p", "--project", "--directory", "--env-file"):
                        tokens = []
                        break
                    tokens = tokens[1:]
                if not tokens:
                    continue
            del wrapped

            cmd = tokens[0]
            if cmd in ("pushd", "popd"):
                unknown = True
                continue
            if cmd == "git" and len(tokens) > 2 and tokens[1] == "clone":
                positional = []
                i = 2
                while i < len(tokens):
                    t = tokens[i]
                    if t in ("-b", "--branch", "--depth", "-o", "--origin", "-c", "--config", "--reference"):
                        i += 2
                        continue
                    if not t.startswith("-"):
                        positional.append(t)
                    i += 1
                if positional:
                    dest = positional[1] if len(positional) > 1 else positional[0].rstrip("/").split("/")[-1].split(":")[-1]
                    if len(positional) == 1 and dest.endswith(".git"):
                        dest = dest[:-4]
                    if seg.kind == "shell":
                        self._clones.setdefault(clone_key, set()).add(dest)
                continue
            if cmd == "mkdir":
                # Directories created by a documented setup sequence are not stale.
                created = [t for t in tokens[1:] if not t.startswith("-")]
                if seg.kind == "shell":
                    self._created = getattr(self, "_created", {})
                    for t in created:
                        base = cwd if cwd is not None else ""
                        n = normalize(base, t)
                        if n is not None:
                            self._created.setdefault(clone_key, set()).add(n)
                continue
            if cmd == "cd":
                args = [t for t in tokens[1:] if t != "--"]
                if not args or args[0] == "-" or placeholder(args[0]) or args[0].startswith(("/", "~")):
                    unknown = True
                    continue
                if unknown:
                    continue
                target = args[0]
                if cwd is not None:
                    bases = [cwd]
                else:
                    bases = self.fallback_dirs()
                found = None
                base_here = cwd if cwd is not None else ""
                direct = normalize(base_here, target)
                if seg.kind == "shell" and not self.p.is_dir(direct):
                    if target.rstrip("/") in self._clones.get(clone_key, set()):
                        cwd = ""
                        continue
                    if direct is not None and direct in getattr(self, "_created", {}).get(clone_key, set()):
                        # A newly created directory has no known contents; skip checks inside it.
                        unknown = True
                        continue
                for b in bases:
                    candidate = normalize(b, target)
                    if candidate is not None and self.p.is_dir(candidate):
                        found = candidate
                        break
                self.report.references += 1
                if found is None:
                    base = cwd if cwd is not None else ""
                    if normalize(base, target) is not None:
                        self.missing_path("DA004", seg.line, target, base, allow_fix=True)
                    unknown = True
                else:
                    cwd = found
                continue

            if unknown:
                continue
            if cmd in ("npm", "pnpm", "yarn", "bun"):
                self.check_package(seg, tokens, cwd)
            elif cmd in ("make", "gmake"):
                self.check_make(seg, tokens, cwd)
            elif re.fullmatch(r"python(?:3(?:\.\d+)?)?|bash|sh|zsh|node|ruby|perl", cmd):
                self._python_paths = python_paths
                self.check_interpreter(seg, tokens, cwd)
            elif cmd.startswith("./") and seg.kind == "shell":
                self.check_command_path(seg, cmd, cwd)
                if cmd.endswith(".py"):
                    resolved = self.resolve_loose(cmd, [cwd] if cwd is not None else self.fallback_dirs())
                    if resolved and self.p.is_file(resolved):
                        check_python(self, seg, "", tokens[1:], cwd, script=resolved)
            else:
                entry = index_python(self.p).entry(cmd, [cwd] if cwd is not None else self.fallback_dirs())
                if entry is not None:
                    check_python(self, seg, entry.module, tokens[1:], cwd, entry=entry)
        return cwd, unknown

    def check_command_path(self, seg: Segment, path: str, cwd: Optional[str]) -> None:
        if placeholder(path) or path.startswith(("/", "~")) or "://" in path:
            return
        bases = [cwd] if cwd is not None else self.fallback_dirs()
        possible = [normalize(b, path) for b in bases]
        if all(p is None for p in possible):
            return
        self.report.references += 1
        resolved = self.resolve_loose(path, bases)
        if resolved is None:
            self.missing_path("DA004", seg.line, path, bases[0])
            return
        self.check_case(resolved, seg.line, path)
        self.depend(resolved, seg.line)

    def check_interpreter(self, seg: Segment, tokens: List[str], cwd: Optional[str]) -> None:
        cmd = tokens[0]
        args = tokens[1:]
        i = 0
        while i < len(args):
            arg = args[i]
            if arg in ("-", "-c", "-e", "--eval", "-p", "--print", "--version", "-V", "--help", "-h"):
                return
            if arg == "-m":
                if cmd.startswith("python") and i + 1 < len(args):
                    check_python(self, seg, args[i + 1], args[i + 2:], cwd,
                                 extra_paths=getattr(self, "_python_paths", []))
                return
            if arg == "--":
                i += 1
                break
            if arg.startswith("-"):
                takes_value = {"-W", "-X"} if cmd.startswith("python") else (
                    {"-r", "--require", "--import", "--loader", "--experimental-loader"} if cmd == "node"
                    else {"-o", "-O"} if cmd in ("bash", "sh", "zsh") else set()
                )
                i += 2 if arg in takes_value else 1
                continue
            if arg.startswith("+") and cmd in ("bash", "sh", "zsh"):
                i += 1
                continue
            break
        if i < len(args):
            target = args[i]
            # Bare shell snippets such as "sh something" are still explicit script calls.
            self.check_command_path(seg, target, cwd)
            if cmd.startswith("python") and target.endswith(".py") and not placeholder(target):
                resolved = self.resolve_loose(target, [cwd] if cwd is not None else self.fallback_dirs())
                if resolved and self.p.is_file(resolved):
                    check_python(self, seg, "", args[i + 1:], cwd, script=resolved)

    def check_package(self, seg: Segment, tokens: List[str], cwd: Optional[str]) -> None:
        tool = tokens[0]
        args = tokens[1:]
        directory: Optional[str] = None
        positional: List[str] = []
        if_present = False
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--":
                break
            if a in ("--filter", "-F", "--workspace", "-w", "--workspaces", "-r", "--recursive", "--global", "-g") or a.startswith(
                ("--filter=", "--workspace=", "--workspaces=")
            ):
                return
            if a in ("--prefix", "-C", "--dir", "--cwd"):
                if i + 1 >= len(args):
                    return
                directory = args[i + 1]
                i += 2
                continue
            if a.startswith(("--prefix=", "--dir=", "--cwd=")):
                directory = a.split("=", 1)[1]
                i += 1
                continue
            if a == "--if-present":
                if_present = True
            if a.startswith("-"):
                i += 1
                continue
            positional.append(a)
            # Continue parsing later options up to "--", which separates script arguments.
            i += 1

        if not positional:
            return
        shorthand = False
        if positional[0] in ("run", "run-script"):
            if len(positional) < 2:
                return
            script = positional[1]
        elif positional[0] in ("test", "t", "tst"):
            if tool == "bun":
                return  # bun test runs its built-in test runner.
            script = "test"
        elif tool in ("pnpm", "yarn", "bun"):
            script = positional[0]
            shorthand = True
        else:
            return

        if tool == "bun" and ("/" in script or has_file_extension(script)):
            self.check_command_path(seg, script, cwd)
            return
        if placeholder(script):
            return

        bases = [cwd] if cwd is not None else self.fallback_dirs()
        if directory is not None:
            if placeholder(directory) or directory.startswith(("/", "~")):
                return
            changed = [normalize(b, directory) for b in bases]
            bases = [b for b in changed if b is not None]
            if not bases:
                return

        manifests: List[Tuple[str, Dict]] = []
        invalid = False
        for b in bases:
            manifest = posixpath.join(b, "package.json")
            if self.p.is_file(manifest):
                data = self.p.package(manifest)
                if data is None:
                    invalid = True
                    continue
                manifests.append((manifest, data))
        for manifest, data in manifests:
            scripts = data.get("scripts", {})
            if isinstance(scripts, dict) and script in scripts:
                self.report.references += 1
                # Lock only the documented script, not every dependency update.
                self.depend(manifest, seg.line, symbol="scripts." + script if "." not in script else None, explicit=True)
                return
        if shorthand or if_present or invalid:
            return
        self.report.references += 1
        shown = f"{tool} run {script}"
        if not manifests:
            self.add("DA004", seg.line, shown, f"no package.json found for '{shown}'", severity="warning")
            return
        manifest, data = manifests[0]
        scripts = data.get("scripts", {})
        names = list(scripts) if isinstance(scripts, dict) else []
        close = difflib.get_close_matches(script, names, n=3, cutoff=0.5)
        self.add("DA004", seg.line, shown, f"script '{script}' is not defined in '{manifest}'", close)

    def check_make(self, seg: Segment, tokens: List[str], cwd: Optional[str]) -> None:
        args = tokens[1:]
        directory = None
        makefile = None
        targets: List[str] = []
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("-C", "--directory", "-f", "--file", "--makefile"):
                if i + 1 >= len(args):
                    return
                if a in ("-C", "--directory"):
                    directory = args[i + 1]
                else:
                    makefile = args[i + 1]
                i += 2
                continue
            if a.startswith("--directory="):
                directory = a.split("=", 1)[1]
            elif a.startswith(("--file=", "--makefile=")):
                makefile = a.split("=", 1)[1]
            elif a.startswith("-C") and len(a) > 2:
                directory = a[2:]
            elif a.startswith("-f") and len(a) > 2:
                makefile = a[2:]
            elif a in ("-j", "--jobs", "-l", "--load-average"):
                if i + 1 < len(args) and re.fullmatch(r"\d+(?:\.\d+)?", args[i + 1]):
                    i += 1
            elif a in ("-I", "-o", "-W", "--include-dir"):
                i += 1
            elif a in ("-h", "--help", "--version", "-v"):
                return
            elif a.startswith("-"):
                pass
            elif "=" in a:
                pass
            else:
                targets.append(a)
            i += 1
        if not targets:
            return

        bases = [cwd] if cwd is not None else self.fallback_dirs()
        if directory is not None:
            if placeholder(directory) or directory.startswith(("/", "~")):
                return
            bases = [n for n in (normalize(b, directory) for b in bases) if n is not None]

        infos = []
        for b in bases:
            if makefile is not None:
                if placeholder(makefile) or makefile.startswith(("/", "~")):
                    return
                mf = normalize(b, makefile)
                mf = mf if mf is not None and self.p.is_file(mf) else None
            else:
                mf = self.p.find_makefile(b)
            if mf:
                infos.append((b, mf, self.p.makefile(mf, base=b)))

        for target in targets:
            if placeholder(target):
                continue
            self.report.references += 1
            matched = False
            for b, mf, info in infos:
                if make_matches(target, info):
                    self.depend(mf, seg.line)
                    matched = True
                    break
                if self.p.exists(normalize(b, target)):
                    matched = True
                    break
            if matched:
                continue
            if not infos:
                self.add("DA004", seg.line, f"make {target}", f"no Makefile found for 'make {target}'", severity="warning")
                continue
            if any(info.dynamic for _, _, info in infos):
                continue
            mf = infos[0][1]
            names = sorted({n for _, _, info in infos for n in info.targets})
            close = difflib.get_close_matches(target, names, n=3, cutoff=0.5)
            self.add("DA004", seg.line, f"make {target}", f"target '{target}' is not defined in '{mf}'", close)
