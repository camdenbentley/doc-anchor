"""Statically check documented Python modules, console scripts, and argparse options."""

from __future__ import annotations

import ast
import difflib
import posixpath
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from .project import Project

IDENT = re.compile(r"[A-Za-z_]\w*")
LONG_OPTION = re.compile(r"--[A-Za-z0-9][A-Za-z0-9_-]*")
SECTION = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
ENTRY = re.compile(
    r"""^\s*(?:"([^"]+)"|'([^']+)'|([A-Za-z0-9_.-]+))\s*=\s*(?:"([^"]*)"|'([^']*)')\s*(?:#.*)?$"""
)


@dataclass
class Located:
    path: str
    base: str
    module: str
    runnable: str


@dataclass
class Entry:
    name: str
    module: str
    attribute: str
    base: str
    config: str


@dataclass
class Options:
    names: Set[str] = field(default_factory=set)
    dynamic: bool = False
    found: bool = False
    abbreviations: bool = False
    files: List[str] = field(default_factory=list)


class PythonCLI:
    def __init__(self, project: Project):
        self.p = project
        self._trees: Dict[str, Optional[ast.Module]] = {}
        self._entries: Optional[List[Entry]] = None
        self._options: Dict[Tuple[str, str], Options] = {}

    def tree(self, path: str) -> Optional[ast.Module]:
        if path not in self._trees:
            text = self.p.read(path)
            tree = None
            if text is not None:
                try:
                    tree = ast.parse(text)
                except (SyntaxError, ValueError, RecursionError):
                    pass
            self._trees[path] = tree
        return self._trees[path]

    def entries(self) -> List[Entry]:
        if self._entries is None:
            result = []
            for path in self.p.files:
                if posixpath.basename(path) != "pyproject.toml":
                    continue
                text = self.p.read(path)
                if not text:
                    continue
                section = ""
                for line in text.splitlines():
                    m = SECTION.match(line)
                    if m:
                        section = m.group(1).strip()
                        continue
                    if line.lstrip().startswith("["):
                        section = ""
                        continue
                    if section not in ("project.scripts", "project.gui-scripts", "tool.poetry.scripts"):
                        continue
                    m = ENTRY.match(line)
                    if not m:
                        continue
                    name = m.group(1) or m.group(2) or m.group(3)
                    value = m.group(4) if m.group(4) is not None else m.group(5)
                    value = value.split("[", 1)[0].strip()
                    module, _, attribute = value.partition(":")
                    module = module.strip()
                    if valid_module(module):
                        result.append(Entry(name, module, attribute.strip(), posixpath.dirname(path), path))
            self._entries = result
        return self._entries

    def entry(self, name: str, bases: List[str]) -> Optional[Entry]:
        matches = [e for e in self.entries() if e.name == name]
        if not matches:
            return None
        for base in bases:
            d = base
            while True:
                found = [e for e in matches if e.base == d]
                if found:
                    return found[0] if len(found) == 1 else None
                if not d:
                    break
                d = posixpath.dirname(d)
        return matches[0] if len(matches) == 1 else None

    def locate(self, module: str, bases: List[str], imported: bool = False) -> Optional[Located]:
        rel = module.replace(".", "/")
        for base in bases:
            path = posixpath.join(base, rel)
            file = path + ".py"
            if self.p.is_file(file):
                return Located(file, base, module, file)
            main = posixpath.join(path, "__main__.py")
            init = posixpath.join(path, "__init__.py")
            if imported and self.p.is_file(init):
                return Located(init, base, module, main if self.p.is_file(main) else "")
            if self.p.is_file(main):
                return Located(main, base, module, main)
            if self.p.is_file(init):
                return Located(init, base, module, "")
            if self.p.is_dir(path):
                # Namespace packages may extend into installed distributions.
                return Located(path, base, module, "unknown")
            if self.p.is_dir(posixpath.dirname(path)):
                directory = posixpath.dirname(path)
                prefix = posixpath.basename(path) + "."
                for f in self.p.files:
                    if posixpath.dirname(f) == directory and posixpath.basename(f).startswith(prefix):
                        if f.endswith((".so", ".pyd", ".pyc")):
                            return Located(f, base, module, "unknown")
        return None

    def roots(self, bases: List[str], extra: Optional[List[str]] = None) -> List[str]:
        result: List[str] = []
        for base in bases:
            for candidate in (base, posixpath.join(base, "src")):
                if candidate not in result:
                    result.append(candidate)
        for candidate in extra or []:
            if candidate not in result:
                result.append(candidate)
        if "" not in result:
            result.append("")
        if "src" not in result:
            result.append("src")
        return result

    def local_packages(self, module: str, roots: List[str]) -> List[str]:
        top = module.split(".")[0]
        return [
            root for root in roots
            if self.p.is_file(posixpath.join(root, top, "__init__.py"))
        ]

    def module_names(self, roots: List[str], top: str) -> List[str]:
        result = set()
        for root in roots:
            prefix = posixpath.join(root, top) + "/"
            for f in self.p.files:
                if not f.startswith(prefix) or not f.endswith(".py"):
                    continue
                rel = f[len(root) + 1:] if root else f
                parts = rel[:-3].split("/")
                if parts[-1] in ("__init__", "__main__"):
                    parts.pop()
                if all(IDENT.fullmatch(x) for x in parts):
                    result.add(".".join(parts))
        return sorted(result)

    def import_root(self, path: str, module: Optional[str] = None) -> str:
        if module:
            parts = module.split(".")
            if posixpath.basename(path) in ("__init__.py", "__main__.py"):
                # The package itself maps to its directory.
                package = posixpath.dirname(path)
                expected = "/".join(parts)
                if package == expected or package.endswith("/" + expected):
                    return package[:len(package) - len(expected)].rstrip("/")
            count = len(parts)
            root = path
            for _ in range(count):
                root = posixpath.dirname(root)
            return root
        return posixpath.dirname(path)

    def options(self, start: str, root: str) -> Options:
        key = (start, root)
        if key in self._options:
            return self._options[key]
        result = Options()
        queue = [start]
        seen = set()
        parsers = 0
        parsers_with_help = 0
        while queue:
            path = queue.pop(0)
            if path in seen:
                continue
            seen.add(path)
            if len(seen) > 100:
                result.dynamic = True
                break
            if not self.p.is_file(path):
                continue
            tree = self.tree(path)
            if tree is None:
                result.dynamic = True
                continue
            result.files.append(path)
            uses_argparse = any(
                (isinstance(n, ast.Import) and any(a.name == "argparse" for a in n.names))
                or (isinstance(n, ast.ImportFrom) and n.module == "argparse")
                for n in ast.walk(tree)
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        found = self.locate(alias.name, self.roots([root], [posixpath.dirname(path)]), imported=True)
                        if found and self.p.is_file(found.path):
                            queue.append(found.path)
                elif isinstance(node, ast.ImportFrom):
                    roots = self.roots([root], [posixpath.dirname(path)])
                    module = node.module or ""
                    if node.level:
                        directory = posixpath.dirname(path)
                        valid = True
                        for _ in range(node.level - 1):
                            if not directory:
                                valid = False
                            directory = posixpath.dirname(directory)
                        if not valid:
                            continue
                        roots = [directory]
                    candidates = []
                    if module:
                        candidates.append(module)
                    for alias in node.names:
                        if alias.name != "*":
                            candidates.append(module + "." + alias.name if module else alias.name)
                    for candidate in candidates:
                        found = self.locate(candidate, roots, imported=True)
                        if found and self.p.is_file(found.path):
                            queue.append(found.path)
                if not uses_argparse:
                    continue
                if isinstance(node, ast.Attribute) and node.attr == "REMAINDER":
                    result.dynamic = True
                if isinstance(node, ast.Name) and node.id == "REMAINDER":
                    result.dynamic = True
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else (
                    func.id if isinstance(func, ast.Name) else "")
                kwargs = {k.arg: k.value for k in node.keywords if k.arg}
                if name in ("parse_known_args", "parse_known_intermixed_args"):
                    result.dynamic = True
                elif name == "ArgumentParser":
                    parsers += 1
                    help_value = kwargs.get("add_help")
                    if not (isinstance(help_value, ast.Constant) and help_value.value is False):
                        parsers_with_help += 1
                    if "prefix_chars" in kwargs:
                        result.dynamic = True
                    abbrev = kwargs.get("allow_abbrev")
                    if not (isinstance(abbrev, ast.Constant) and abbrev.value is False):
                        result.abbreviations = True
                elif name == "add_parser":
                    abbrev = kwargs.get("allow_abbrev")
                    if not (isinstance(abbrev, ast.Constant) and abbrev.value is False):
                        result.abbreviations = True
                elif name == "add_argument":
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            if arg.value.startswith("-"):
                                result.names.add(arg.value)
                                action = kwargs.get("action")
                                action_name = (
                                    action.attr if isinstance(action, ast.Attribute)
                                    else action.id if isinstance(action, ast.Name) else "")
                                if action_name == "BooleanOptionalAction" and arg.value.startswith("--"):
                                    result.names.add("--no-" + arg.value[2:])
                        else:
                            result.dynamic = True
                    if any(k.arg is None for k in node.keywords):
                        # Expanded keyword arguments can change option behavior.
                        result.dynamic = True
        result.found = parsers > 0
        if parsers_with_help:
            result.names.update(("-h", "--help"))
        self._options[key] = result
        return result


def valid_module(module: str) -> bool:
    return bool(module) and all(IDENT.fullmatch(part) for part in module.split("."))


def index(project: Project) -> PythonCLI:
    existing = getattr(project, "_python_cli", None)
    if existing is None:
        existing = PythonCLI(project)
        setattr(project, "_python_cli", existing)
    return existing


def check_python(scanner, seg, module: str, args: List[str], cwd: Optional[str],
                 extra_paths: Optional[List[str]] = None, script: Optional[str] = None,
                 entry: Optional[Entry] = None) -> None:
    cli = index(scanner.p)
    bases = [cwd] if cwd is not None else scanner.fallback_dirs()
    if extra_paths:
        # Preserve normal import resolution, adding paths supplied through PYTHONPATH.
        roots = cli.roots(bases, extra_paths)
        roots = list(dict.fromkeys(list(bases) + extra_paths + roots))
    else:
        roots = cli.roots(bases)
    if entry is not None:
        roots = list(dict.fromkeys(cli.roots([entry.base]) + roots))

    label = f"python -m {module}" if module else ""
    if entry is not None:
        label = entry.name

    if script is not None:
        path = script
        root = posixpath.dirname(script)
        label = script
    else:
        if not valid_module(module):
            return
        if scanner.ignored(module):
            return
        found = cli.locate(module, roots, imported=entry is not None)
        local = cli.local_packages(module, roots)
        top = module.split(".")[0]
        if found is None:
            if local:
                scanner.report.references += 1
                names = cli.module_names(local, top)
                suggestions = difflib.get_close_matches(module, names, n=3, cutoff=0.6)
                target = entry.name if entry else module
                message = f"Python module '{module}' does not exist"
                if entry:
                    message = f"command '{entry.name}' in '{entry.config}' refers to missing Python module '{module}'"
                scanner.add("DA004", seg.line, target, message, suggestions)
            return
        if not local:
            # A standalone local Python module is still runnable.
            if not (found.path.endswith(".py") and "." not in module):
                # Subpackages inside namespace packages: only follow if it is Python.
                if not found.path.endswith(".py"):
                    return
        path = found.path
        if not scanner.p.is_file(path):
            return
        if scanner.ignored(path):
            return
        root = cli.import_root(path, module)
        scanner.report.references += 1
        scanner.depend(path, seg.line)
        if entry is None and not found.runnable:
            scanner.add("DA004", seg.line, module,
                        f"Python package '{module}' has no __main__.py and cannot be run with -m")
            return
        if entry is None and found.runnable == "unknown":
            return

    if scanner.ignored(path):
        return
    options = cli.options(path, root)
    if not options.found or options.dynamic:
        return
    for requested in args:
        if requested == "--":
            break
        if not requested.startswith("--"):
            continue
        flag = requested.split("=", 1)[0]
        if not LONG_OPTION.fullmatch(flag):
            continue
        scanner.report.references += 1
        for dependency in options.files:
            # Only files that actually declare argparse options affect this check.
            if dependency != path and declares_options(cli, dependency):
                scanner.depend(dependency, seg.line)
        if flag in options.names:
            continue
        if options.abbreviations:
            expanded = {name for name in options.names if name.startswith(flag)}
            # Prefixes are accepted by argparse when unambiguous in the relevant parser.
            # Multiple subcommands may legitimately share the same prefix.
            if len(expanded) == 1:
                continue
        suggestions = difflib.get_close_matches(flag, sorted(options.names), n=3, cutoff=0.6)
        scanner.add("DA009", seg.line, f"{label} {flag}",
                    f"option '{flag}' is not defined for '{label}'", suggestions)


def declares_options(cli: PythonCLI, path: str) -> bool:
    tree = cli.tree(path)
    if tree is None:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in ("add_argument", "ArgumentParser"):
                return True
    return False
