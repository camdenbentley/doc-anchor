"""Find renamed files and directories in local Git history."""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

from .project import Project


@dataclass
class Change:
    files: Dict[str, str] = field(default_factory=dict)
    directories: Dict[str, Set[Optional[str]]] = field(default_factory=dict)

    def add(self, old: str, new: str) -> None:
        self.files[old] = new
        parent = posixpath.dirname(old)
        while parent:
            suffix = old[len(parent):]
            destination = new[:-len(suffix)] if new.endswith(suffix) else None
            if destination == parent:
                destination = None
            self.directories.setdefault(parent, set()).add(destination)
            parent = posixpath.dirname(parent)

    def mapped(self, path: str) -> Optional[str]:
        if path in self.files:
            return self.files[path]
        choices = self.directories.get(path)
        if choices and len(choices) == 1:
            return next(iter(choices))
        return None


class History:
    def __init__(self, project: Project):
        self.p = project
        self.changes: List[Change] = []  # newest first
        self.cache: Dict[str, Optional[str]] = {}
        self.loaded = False

    def git(self, *args: str) -> Optional[bytes]:
        env = dict(os.environ)
        env["GIT_OPTIONAL_LOCKS"] = "0"
        env["GIT_TERMINAL_PROMPT"] = "0"
        try:
            result = subprocess.run(
                ["git", "-c", "core.fsmonitor=false", "-C", str(self.p.root), *args],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout if result.returncode == 0 else None

    def load(self) -> None:
        if self.loaded:
            return
        self.loaded = True
        prefix_raw = self.git("rev-parse", "--show-prefix")
        if prefix_raw is None:
            return
        prefix = prefix_raw.decode("utf-8", "surrogateescape").rstrip("\n")

        def local(path: str) -> Optional[str]:
            if not path.startswith(prefix):
                return None
            return path[len(prefix):]

        staged = self.git("diff", "--cached", "--find-renames", "--diff-filter=R",
                          "--name-status", "-z", "--no-ext-diff", "--no-textconv")
        committed = self.git("log", "--find-renames", "--diff-filter=R", "--name-status",
                             "-z", "--format=%x01%H", "--no-ext-diff", "--no-textconv",
                             "--no-show-signature", "-n", "1000", "HEAD", "--")
        for data in (staged, committed):
            if not data:
                continue
            tokens = data.decode("utf-8", "surrogateescape").split("\0")
            current: Optional[Change] = None
            i = 0
            while i < len(tokens):
                token = tokens[i].lstrip("\n")
                i += 1
                if token.startswith("\x01"):
                    current = Change()
                    self.changes.append(current)
                    continue
                if re.fullmatch(r"R\d+", token) and i + 1 < len(tokens):
                    old, new = local(tokens[i]), local(tokens[i + 1])
                    i += 2
                    if current is None:
                        current = Change()
                        self.changes.append(current)
                    if old is not None and new is not None:
                        current.add(old, new)

    def renamed(self, path: Optional[str]) -> Optional[str]:
        if not path:
            return None
        self.load()
        if path in self.cache:
            return self.cache[path]
        result = None
        # Find the most recent rename of this path, then follow later renames.
        for i, change in enumerate(self.changes):
            mapped = change.mapped(path)
            if mapped is not None:
                current: str = mapped
                break
            if path in change.directories:
                # The latest matching directory change split or inconsistently moved files.
                current = ""
                i = -1
                break
        else:
            current = ""
            i = -1

        if i >= 0:
            valid = True
            for change in reversed(self.changes[:i]):
                mapped = change.mapped(current)
                if mapped is not None:
                    current = mapped
                elif current in change.directories:
                    valid = False
                    break
            if valid and current != path and self.p.exists(current):
                result = current
        self.cache[path] = result
        return result


def history(project: Project) -> History:
    existing = getattr(project, "_git_history", None)
    if existing is None:
        existing = History(project)
        setattr(project, "_git_history", existing)
    return existing
