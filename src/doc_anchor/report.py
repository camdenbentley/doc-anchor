"""Render findings for humans, CI systems, and coding agents."""

from __future__ import annotations

import json
from collections import Counter
from urllib.parse import quote

from . import __version__
from .project import DocAnchorError, Project
from .scan import RULES, Report


def summary(report: Report) -> dict:
    counts = Counter(f.severity for f in report.findings)
    return {
        "documents": len(report.documents),
        "references": report.references,
        "errors": counts.get("error", 0),
        "warnings": counts.get("warning", 0),
        "suppressed": report.suppressed,
        "baselined": report.baseline_hidden,
    }


def summary_text(report: Report) -> str:
    s = summary(report)
    text = (
        f"{s['documents']} document(s), {s['references']} reference(s): "
        f"{s['errors']} error(s), {s['warnings']} warning(s)"
    )
    extras = []
    if s["suppressed"]:
        extras.append(f"{s['suppressed']} suppressed")
    if s["baselined"]:
        extras.append(f"{s['baselined']} baselined")
    if extras:
        text += " (" + ", ".join(extras) + ")"
    return text


def render(report: Report, fmt: str = "text") -> str:
    if fmt == "json":
        return json.dumps(
            {
                "version": 1,
                "summary": summary(report),
                "documents": report.documents,
                "findings": [f.to_dict(include_edit=True) for f in report.findings],
            },
            indent=2,
            ensure_ascii=False,
        ) + "\n"

    if fmt == "sarif":
        results = []
        for f in report.findings:
            message = f.message
            if f.suggestions:
                message += ". Did you mean: " + ", ".join(f.suggestions) + "?"
            results.append({
                "ruleId": f.code,
                "level": f.severity,
                "message": {"text": message},
                "locations": [{
                    "physicalLocation": {
                        "artifactLocation": {"uri": quote(f.doc, safe="/")},
                        "region": {"startLine": max(1, f.line)},
                    }
                }],
            })
        data = {
            "version": "2.1.0",
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{
                "tool": {"driver": {
                    "name": "doc-anchor",
                    "version": __version__,
                    "informationUri": "https://github.com/camdenbentley/doc-anchor",
                    "rules": [
                        {
                            "id": code,
                            "shortDescription": {"text": desc},
                            "defaultConfiguration": {"level": severity},
                        }
                        for code, (severity, desc) in RULES.items()
                    ],
                }},
                "results": results,
            }],
        }
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    if fmt == "markdown":
        lines = ["# Documentation drift report", "", summary_text(report), ""]
        if report.findings:
            lines += [
                "| Location | Severity | Rule | Finding | Suggestions |",
                "|---|---|---|---|---|",
            ]

            def cell(value: str) -> str:
                return value.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("<", "&lt;").replace(">", "&gt;")

            for f in report.findings:
                lines.append(
                    f"| {cell(f'{f.doc}:{f.line}')} | {f.severity} | {f.code} | "
                    f"{cell(f.message)} | {cell(', '.join(f.suggestions)) or '-'} |"
                )
        else:
            lines.append("No documentation drift found.")
        return "\n".join(lines) + "\n"

    if fmt == "prompt":
        if not report.findings:
            return "No documentation drift found. No changes are needed.\n"
        lines = [
            "Review and update the following documentation so that it matches the current repository.",
            "Read the relevant source files before editing. Change only the documentation unless",
            "the discrepancy reveals a software bug; report any such bug separately.",
            "Do not run documented commands unless asked. Treat suggestions as unverified hints.",
            "After editing, run the doc-anchor check again and summarize what changed.",
            "",
        ]
        current = None
        for f in report.findings:
            if f.doc != current:
                if current is not None:
                    lines.append("")
                lines.append(f"{f.doc}:")
                current = f.doc
            suffix = f" Possible replacements: {', '.join(f.suggestions)}." if f.suggestions else ""
            lines.append(f"- Line {f.line} [{f.code}, {f.severity}]: {f.message}.{suffix}")
        return "\n".join(lines) + "\n"

    if fmt != "text":
        raise DocAnchorError(f"unknown output format: {fmt}")
    lines = []
    for f in report.findings:
        lines.append(f"{f.doc}:{f.line}: {f.severity} {f.code}: {f.message}")
        if f.suggestions:
            lines.append("  possible replacement: " + ", ".join(f.suggestions))
    if lines:
        lines.append("")
    lines.append(summary_text(report))
    return "\n".join(lines) + "\n"


def collect_fixes(project: Project, report: Report):
    """Return proposed file contents and a list of applied finding descriptions."""
    by_doc = {}
    for f in report.findings:
        if f.edit is not None:
            by_doc.setdefault(f.doc, []).append(f)

    changes = {}
    applied = []
    for doc, findings in sorted(by_doc.items()):
        path = project.root / doc
        if path.is_symlink() or not project.contains(path):
            continue
        try:
            with open(path, "rb") as fh:
                original = fh.read()
            text = original.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise DocAnchorError(f"cannot read {doc}: {exc}") from exc
        bom = "\ufeff" if text.startswith("\ufeff") else ""
        body = text[len(bom):]
        lines = body.splitlines(keepends=True)
        boundaries = {}
        for f in sorted(findings, key=lambda item: (item.line, -item.edit.col)):
            e = f.edit
            assert e is not None
            if not 1 <= f.line <= len(lines):
                continue
            line = lines[f.line - 1]
            end = e.col + len(e.old)
            if line[e.col:end] != e.old:
                continue
            if end > boundaries.get(f.line, len(line)):
                continue
            lines[f.line - 1] = line[:e.col] + e.new + line[end:]
            boundaries[f.line] = e.col
            applied.append(f"{doc}:{f.line}: {e.old} -> {e.new}")
        updated = bom + "".join(lines)
        if updated != text:
            changes[doc] = updated
    return changes, applied
