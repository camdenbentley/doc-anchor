"""Index a repository and inspect its files, commands, and symbols without executing code."""

from __future__ import annotations

import ast
import difflib
import fnmatch
import hashlib
import json
import os
import posixpath
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .markdown import Document, parse_document

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__",
    "dist", "build", "target", ".tox", ".nox", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".next", ".idea", "coverage", ".eggs",
}
DOC_EXTS = {".md", ".markdown", ".mdx", ".mdc"}
TEXT_EXTS = {
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java",
    ".rb", ".php", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".swift", ".kt", ".scala",
    ".sh", ".bash", ".zsh", ".sql", ".json", ".jsonc", ".toml", ".yaml", ".yml", ".ini",
    ".cfg", ".xml", ".html", ".css", ".scss", ".vue", ".svelte", ".proto", ".graphql",
    ".tf", ".lua", ".ex", ".exs", ".dart", ".r", ".env", ".txt", ".md", ".markdown",
}
KNOWN_NAMES = {
    "Makefile", "makefile", "GNUmakefile", "Dockerfile", "Justfile", "justfile",
    "Procfile", "Gemfile", "Rakefile", "LICENSE", ".env.example", ".env.sample",
    ".gitignore", ".dockerignore", "go.mod", "go.sum",
}
MAX_BYTES = 2 * 1024 * 1024


class DocAnchorError(Exception):
    """An input, configuration, or filesystem error."""


@lru_cache(maxsize=1024)
def _glob_regex(pattern: str) -> "re.Pattern[str]":
    p = pattern
    if p.startswith("./"):
        p = p[2:]
    out = []
    i = 0
    while i < len(p):
        c = p[i]
        if p[i:i + 3] == "**/":
            out.append("(?:.*/)?")
            i += 3
        elif p[i:i + 2] == "**":
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[" and "]" in p[i + 1:]:
            end = p.index("]", i + 1)
            body = p[i + 1:end]
            if body.startswith("!"):
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            i = end + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def matches(path: str, patterns: Iterable[str]) -> bool:
    for pattern in patterns:
        if pattern.endswith("/"):
            pattern = pattern + "**"
        rx = _glob_regex(pattern)
        if rx.match(path):
            return True
        if "/" not in pattern:
            if any(rx.match(part) for part in path.split("/")):
                return True
    return False


def normalize(base: str, target: str) -> Optional[str]:
    """Resolve a POSIX path against a repository-relative directory."""
    if target.startswith("/"):
        joined = target.lstrip("/")
    else:
        joined = posixpath.join(base, target)
    result = posixpath.normpath(joined) if joined else "."
    if result == "..":
        return None
    if result.startswith("../") or result.startswith("/"):
        return None
    return "" if result == "." else result


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_private_env(path: str) -> bool:
    name = posixpath.basename(path)
    if name == ".env":
        return True
    if name.startswith(".env."):
        return name not in {".env.example", ".env.sample", ".env.template", ".env.dist"}
    return False


@dataclass
class Symbol:
    name: str
    text: str
    start: int
    end: int


@dataclass
class MakeInfo:
    targets: Set[str] = field(default_factory=set)
    dynamic: bool = False
    files: List[str] = field(default_factory=list)


def python_symbols(text: str) -> Dict[str, Symbol]:
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    result: Dict[str, Symbol] = {}

    def record(name: str, node: ast.AST) -> None:
        start = getattr(node, "lineno", 1)
        decorators = getattr(node, "decorator_list", [])
        if decorators:
            start = min([start] + [d.lineno for d in decorators])
        end = getattr(node, "end_lineno", None) or start
        result[name] = Symbol(name, "".join(lines[start - 1:end]), start, end)

    def targets(node: ast.AST) -> Iterable[str]:
        if isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, (ast.Tuple, ast.List)):
            for child in node.elts:
                yield from targets(child)

    def visit(body: List[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + node.name
                record(name, node)
                if isinstance(node, ast.ClassDef):
                    visit(node.body, name + ".")
                    for child in ast.walk(node):
                        if isinstance(child, ast.Attribute) and isinstance(child.ctx, ast.Store):
                            if isinstance(child.value, ast.Name) and child.value.id in ("self", "cls"):
                                attr = name + "." + child.attr
                                if attr not in result:
                                    record(attr, child)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for child in node.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            record(name + "." + child.name, child)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    for name in targets(t):
                        record(prefix + name, node)
            elif isinstance(node, ast.AnnAssign):
                for name in targets(node.target):
                    record(prefix + name, node)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    if alias.name != "*":
                        name = prefix + (alias.asname or alias.name.split(".")[0])
                        if name not in result:
                            record(name, node)
            elif isinstance(node, (ast.If, ast.Try, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
                for field_name in ("body", "orelse", "finalbody"):
                    visit(getattr(node, field_name, []) or [], prefix)
                for handler in getattr(node, "handlers", []) or []:
                    visit(handler.body, prefix)

    visit(tree.body)
    return result


def generic_symbol(path: str, text: str, symbol: str) -> Optional[Symbol]:
    """Find a symbol outside Python; return an approximation suitable for drift tracking."""
    ext = PurePosixPath(path).suffix.lower()
    if ext == ".json":
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return None
        keys = symbol.strip("/").split("/") if symbol.startswith("/") else symbol.split(".")
        for key in keys:
            if isinstance(value, dict) and key in value:
                value = value[key]
            elif isinstance(value, list) and key.isdigit() and int(key) < len(value):
                value = value[int(key)]
            else:
                return None
        return Symbol(symbol, json.dumps(value, sort_keys=True, ensure_ascii=False), 1, 1)

    lines = text.splitlines(keepends=True)
    last = re.split(r"\.|::", symbol)[-1]
    esc = re.escape(last)
    patterns = [
        rf"\b(?:def|class|function|func|fn|struct|enum|interface|type|trait|const|let|var|module|namespace|record)\s+(?:\([^)]*\)\s*)?{esc}\b",
        rf"^\s*(?:export\s+)?(?:async\s+)?{esc}\s*[:=]",
        rf"^\s*(?:\[[^]]+\]\s*)?$",  # never needed; removed below
    ]
    patterns.pop()
    # Methods and conventional C-style declarations.
    patterns.append(
        rf"^\s*(?:(?:public|private|protected|static|async|override|final|export|virtual|inline|default)\s+)*"
        rf"(?:[\w<>\[\],?]+\s+)?{esc}\s*\([^;]*\)\s*(?::[^{{;]+)?\{{"
    )
    compiled = [re.compile(p) for p in patterns]
    for i, line in enumerate(lines):
        if any(p.search(line) for p in compiled):
            # YAML/TOML: take following indented or nested lines approximately.
            end = i
            if ext in {".yaml", ".yml"}:
                indent = len(line) - len(line.lstrip())
                while end + 1 < len(lines):
                    nxt = lines[end + 1]
                    if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                        break
                    end += 1
            elif "{" in line or any(lines[j].strip() == "{" for j in range(i + 1, min(i + 2, len(lines)))):
                depth = 0
                seen = False
                for j in range(i, len(lines)):
                    for ch in lines[j]:
                        if ch == "{":
                            depth += 1
                            seen = True
                        elif ch == "}":
                            depth -= 1
                    end = j
                    if seen and depth <= 0:
                        break
            return Symbol(symbol, "".join(lines[i:end + 1]).rstrip() + "\n", i + 1, end + 1)

    if ext == ".toml":
        for i, line in enumerate(lines):
            if line.strip() in (f"[{symbol}]", f"[[{symbol}]]"):
                end = i
                while end + 1 < len(lines) and not lines[end + 1].lstrip().startswith("["):
                    end += 1
                return Symbol(symbol, "".join(lines[i:end + 1]), i + 1, end + 1)

    # Nested YAML cannot always be expressed as a top-level key. Fall back to
    # requiring the final identifier to occur in the file, tracking the whole file.
    if re.search(rf"(?<![\w$]){esc}(?![\w$])", text):
        return Symbol(symbol, text, 1, max(1, len(lines)))
    return None


class Project:
    def __init__(self, root: Path, exclude: Optional[List[str]] = None):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise DocAnchorError(f"not a directory: {root}")
        self.exclude = list(exclude or [])
        self.files: List[str] = []
        self.dirs: Set[str] = {""}
        self._text: Dict[str, Optional[str]] = {}
        self._docs: Dict[str, Document] = {}
        self._symbols: Dict[str, Dict[str, Symbol]] = {}
        self._listing: Dict[str, Set[str]] = {}
        self._corpus: Optional[str] = None

        for current, dirs, files in os.walk(self.root, followlinks=False):
            rel = Path(current).relative_to(self.root).as_posix()
            rel = "" if rel == "." else rel
            kept = []
            for d in sorted(dirs):
                p = posixpath.join(rel, d)
                if d in SKIP_DIRS or d.endswith(".egg-info") or matches(p, self.exclude):
                    continue
                if (Path(current) / d).is_symlink():
                    if self.contains(Path(current) / d):
                        self.dirs.add(p)
                    continue
                self.dirs.add(p)
                kept.append(d)
            dirs[:] = kept
            for f in sorted(files):
                p = posixpath.join(rel, f)
                if self.contains(Path(current) / f):
                    self.files.append(p)
        self.files.sort()
        self.file_set = set(self.files)
        self.by_name: Dict[str, List[str]] = {}
        for p in self.files + sorted(self.dirs - {""}):
            self.by_name.setdefault(posixpath.basename(p), []).append(p)

    def contains(self, path: Path) -> bool:
        try:
            path.resolve().relative_to(self.root)
            return True
        except (ValueError, OSError, RuntimeError):
            return False

    def exists(self, path: Optional[str]) -> bool:
        if path is None:
            return False
        if path == "":
            return True
        p = self.root / path
        try:
            return p.exists() and self.contains(p)
        except (OSError, ValueError):
            return False

    def is_file(self, path: Optional[str]) -> bool:
        return path is not None and path != "" and self.exists(path) and (self.root / path).is_file()

    def is_dir(self, path: Optional[str]) -> bool:
        return path is not None and self.exists(path) and (self.root / path).is_dir()

    def exact_case(self, path: str) -> Optional[str]:
        """Return the correctly cased path if path exists with different casing."""
        current = ""
        changed = False
        for part in path.split("/"):
            if not part:
                continue
            if current not in self._listing:
                try:
                    self._listing[current] = set(os.listdir(self.root / current))
                except OSError:
                    return None
            names = self._listing[current]
            if part not in names:
                found = sorted(n for n in names if n.lower() == part.lower())
                if len(found) != 1:
                    return None
                part = found[0]
                changed = True
            current = posixpath.join(current, part)
        return current if changed else None

    def read(self, path: str) -> Optional[str]:
        if path not in self._text:
            value: Optional[str] = None
            if self.is_file(path) and not is_private_env(path):
                try:
                    p = self.root / path
                    if p.stat().st_size <= MAX_BYTES:
                        data = p.read_bytes()
                        if b"\x00" not in data:
                            value = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                except (OSError, UnicodeDecodeError):
                    value = None
            self._text[path] = value
        return self._text[path]

    def document(self, path: str) -> Optional[Document]:
        if path not in self._docs:
            text = self.read(path)
            if text is None:
                return None
            try:
                self._docs[path] = parse_document(path, text)
            except ValueError as exc:
                raise DocAnchorError(str(exc)) from exc
        return self._docs[path]

    def suffix_matches(self, target: str) -> List[str]:
        target = target.lstrip("./") if target.startswith("./") else target
        target = target.rstrip("/")
        if not target:
            return []
        name = posixpath.basename(target)
        return sorted(
            p for p in self.by_name.get(name, [])
            if p == target or p.endswith("/" + target)
        )

    def moved_candidates(self, target: str) -> List[str]:
        name = posixpath.basename(target.rstrip("/"))
        return sorted(self.by_name.get(name, []))

    def similar_paths(self, target: str, limit: int = 3) -> List[str]:
        candidates = self.moved_candidates(target)
        if candidates:
            return candidates[:limit]
        name = posixpath.basename(target.rstrip("/"))
        close = difflib.get_close_matches(name, list(self.by_name), n=limit, cutoff=0.85)
        out: List[str] = []
        for c in close:
            out.extend(self.by_name[c][:1])
        return out[:limit]

    def symbol(self, path: str, name: str) -> Optional[Symbol]:
        text = self.read(path)
        if text is None:
            return None
        if path.endswith((".py", ".pyi")):
            if path not in self._symbols:
                try:
                    self._symbols[path] = python_symbols(text)
                except (SyntaxError, ValueError, RecursionError) as exc:
                    raise DocAnchorError(f"cannot parse Python file {path}: {exc}") from exc
            return self._symbols[path].get(name)
        return generic_symbol(path, text, name)

    def symbol_names(self, path: str) -> List[str]:
        if path.endswith((".py", ".pyi")):
            self.symbol(path, "__name__")
            return list(self._symbols.get(path, {}))
        return []

    def package(self, path: str) -> Optional[Dict]:
        text = self.read(path)
        if text is None:
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def find_makefile(self, directory: str) -> Optional[str]:
        for name in ("GNUmakefile", "makefile", "Makefile"):
            p = posixpath.join(directory, name)
            if self.is_file(p):
                # On case-insensitive systems, return the actual spelling.
                corrected = self.exact_case(p)
                return corrected or p
        return None

    def makefile(self, path: str, seen: Optional[Set[str]] = None, base: Optional[str] = None) -> MakeInfo:
        seen = seen if seen is not None else set()
        info = MakeInfo()
        if path in seen:
            return info
        seen.add(path)
        text = self.read(path)
        if text is None:
            info.dynamic = True
            return info
        info.files.append(path)
        base = posixpath.dirname(path) if base is None else base
        logical = re.sub(r"\\\n", " ", text).splitlines()
        for line in logical:
            if not line.strip() or line.lstrip().startswith("#") or line.startswith("\t"):
                continue
            inc = re.match(r"\s*(-?include|sinclude)\s+(.+)", line)
            if inc:
                for item in inc.group(2).split("#")[0].split():
                    if any(c in item for c in "$*%"):
                        info.dynamic = True
                        continue
                    p = normalize(base, item)
                    if p is not None and self.is_file(p):
                        sub = self.makefile(p, seen, base)
                        info.targets.update(sub.targets)
                        info.files.extend(sub.files)
                        info.dynamic = info.dynamic or sub.dynamic
                    elif inc.group(1) == "include":
                        info.dynamic = True
                continue
            # Skip variable assignments.
            if re.match(r"\s*(?:(?:export|override|private)\s+)*[\w.$-]+\s*(?:::?=|[?+!]?=)", line):
                continue
            m = re.match(r"^\s*([^:=#]+?)\s*::?(?!=)(.*)$", line)
            if not m:
                continue
            left, right = m.group(1), m.group(2)
            if re.match(r"\s*[A-Za-z_][\w.-]*\s*[:?+!]?=", right):
                # Target-specific variable assignment still declares a target in practice.
                pass
            for name in left.split():
                if "$" in name:
                    info.dynamic = True
                elif not name.startswith(".") or "/" in name or name[1:2].islower():
                    info.targets.add(name)
        return info

    def has_env(self, name: str) -> bool:
        if self._corpus is None:
            chunks = []
            for p in self.files:
                ext = PurePosixPath(p).suffix.lower()
                base = posixpath.basename(p)
                if ext in {".md", ".markdown", ".mdx", ".mdc"}:
                    continue
                if ext in TEXT_EXTS or base in KNOWN_NAMES or base.startswith(("Dockerfile", ".env")) or base in {
                    "docker-compose.yml", "compose.yaml",
                }:
                    text = self.read(p)
                    if text:
                        chunks.append(text)
            self._corpus = "\n".join(chunks)
        return re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", self._corpus) is not None


def make_matches(target: str, info: MakeInfo) -> bool:
    if target in info.targets:
        return True
    for pattern in info.targets:
        if "%" in pattern and fnmatch.fnmatchcase(target, pattern.replace("%", "*")):
            return True
    return False
