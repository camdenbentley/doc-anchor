"""Persistent approval locks and baselines for incremental adoption."""

from __future__ import annotations

import json
import os
import posixpath
import tempfile
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .project import DocAnchorError, Project, digest
from .scan import Finding, Report

BASELINE_NAME = ".doc-anchor.baseline.json"


def load_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError as exc:
        raise DocAnchorError(f"file not found: {path}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DocAnchorError(f"cannot read JSON from {path}: {exc}") from exc


def atomic_write(path: Path, text: str) -> None:
    if path.is_symlink():
        raise DocAnchorError(f"refusing to write through a symbolic link: {path}")
    path = Path(path)
    try:
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
        fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise
    except OSError as exc:
        raise DocAnchorError(f"cannot write {path}: {exc}") from exc


def write_json(path: Path, data) -> None:
    atomic_write(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def dependency_hash(project: Project, key: str) -> Optional[str]:
    if "::" in key:
        path, symbol = key.split("::", 1)
        try:
            found = project.symbol(path, symbol)
        except DocAnchorError:
            return None
        return digest(found.text) if found is not None else None
    text = project.read(key)
    return digest(text) if text is not None else None


def snapshot(project: Project, report: Report) -> Dict:
    documents = {}
    for doc in report.documents:
        deps = {}
        for key in sorted(report.dependencies.get(doc, {})):
            h = dependency_hash(project, key)
            if h is not None:
                deps[key] = h
        text = project.read(doc)
        documents[doc] = {"sha256": digest(text or ""), "dependencies": deps}
    return {"version": 1, "documents": documents}


def load_lock(path: Path) -> Dict:
    data = load_json(path)
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("documents"), dict):
        raise DocAnchorError(f"invalid or unsupported lockfile: {path}")
    for doc, entry in data["documents"].items():
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("sha256"), str)
            or not isinstance(entry.get("dependencies"), dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in entry["dependencies"].items())
        ):
            raise DocAnchorError(f"invalid lockfile entry for '{doc}' in {path}")
    return data


def add_drift(
    project: Project,
    report: Report,
    lock: Dict,
    full_scan: bool = True,
    disable: Optional[List[str]] = None,
) -> None:
    disabled = set(disable or [])
    locked = lock["documents"]

    def add(code: str, doc: str, line: int, target: str, message: str) -> None:
        if code in disabled:
            return
        parsed = project.document(doc) if project.is_file(doc) else None
        if parsed and parsed.is_suppressed(line, code):
            report.suppressed += 1
            return
        report.findings.append(Finding(code, doc, line, target, message))

    current = snapshot(project, report)["documents"]
    for doc in report.documents:
        deps = current[doc]["dependencies"]
        lines = report.dependencies.get(doc, {})
        if doc not in locked:
            if deps:
                add("DA011", doc, min(lines.values()), doc,
                    f"document has {len(deps)} tracked {'dependency' if len(deps) == 1 else 'dependencies'} but is not in the lockfile")
            continue
        old = locked[doc]["dependencies"]
        changed_doc = current[doc]["sha256"] != locked[doc]["sha256"]
        status = "document was also edited; review and accept it" if changed_doc else "document has not changed since approval"
        for key in sorted(deps):
            if key not in old:
                add("DA011", doc, lines[key], key, f"new reference to '{key}' is not in the lockfile")
            elif old[key] != deps[key]:
                add("DA010", doc, lines[key], key, f"'{key}' changed after approval; {status}")
        for key in sorted(set(old) - set(deps)):
            add("DA012", doc, 1, key, f"'{key}' is recorded in the lockfile but no longer tracked by this document")

    if full_scan:
        scanned = set(report.documents)
        for doc in sorted(set(locked) - scanned):
            if not project.is_file(doc):
                add("DA012", doc, 1, doc, f"locked document '{doc}' no longer exists")
            else:
                parsed = project.document(doc) if posixpath.splitext(doc)[1].lower() in (".md", ".markdown", ".mdx", ".mdc") else None
                if parsed and parsed.ignore_file:
                    add("DA012", doc, 1, doc, f"locked document '{doc}' is now ignored")
    report.sort()


def update_lock(
    existing: Dict,
    project: Project,
    report: Report,
    remove_missing: bool = False,
) -> Dict:
    result = {"version": 1, "documents": dict(existing["documents"])}
    result["documents"].update(snapshot(project, report)["documents"])
    if remove_missing:
        for doc in list(result["documents"]):
            if not project.is_file(doc):
                del result["documents"][doc]
    return result


def fingerprint(f: Finding) -> Tuple[str, str, str]:
    return f.code, f.doc, f.target


def baseline_data(report: Report) -> Dict:
    counts = Counter(fingerprint(f) for f in report.findings)
    return {
        "version": 1,
        "findings": [
            {"code": c, "doc": d, "target": t, "count": n}
            for (c, d, t), n in sorted(counts.items())
        ],
    }


def apply_baseline(report: Report, path: Path) -> None:
    data = load_json(path)
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("findings"), list):
        raise DocAnchorError(f"invalid or unsupported baseline: {path}")
    counts: Counter = Counter()
    for item in data["findings"]:
        if (
            not isinstance(item, dict)
            or not all(isinstance(item.get(k), str) for k in ("code", "doc", "target"))
            or not isinstance(item.get("count"), int)
            or isinstance(item.get("count"), bool)
            or item["count"] < 1
        ):
            raise DocAnchorError(f"invalid baseline entry in {path}")
        counts[(item["code"], item["doc"], item["target"])] += item["count"]
    remaining = []
    for f in report.findings:
        key = fingerprint(f)
        if counts[key] > 0:
            counts[key] -= 1
            report.baseline_hidden += 1
        else:
            remaining.append(f)
    report.findings = remaining
