"""Command-line interface for doc-anchor."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from . import __version__
from .project import DocAnchorError, Project, matches
from .report import collect_fixes, render
from .scan import CONFIG_NAME, LOCK_NAME, RULES, Report, Scanner, discover
from .state import (
    BASELINE_NAME, add_drift, apply_baseline, atomic_write, baseline_data,
    load_json, load_lock, snapshot, update_lock, write_json,
)

CONFIG_LISTS = {"include", "exclude", "disable", "ignore_targets"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="doc-anchor",
        description="Check Markdown docs and AI agent instructions against the actual repository. Fully offline; never runs documented commands.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def common(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.add_argument("root", nargs="?", default=".", help="repository root (default: current directory)")
        p.add_argument("--doc", action="append", default=[], metavar="PATH",
                       help="check only this document, directory, or glob relative to ROOT; repeatable")
        p.add_argument("--agent-only", action="store_true", help="check only AI agent instruction and skill files")
        p.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="exclude matching documents; repeatable")
        p.add_argument("--strict", action="store_true", help="also warn about missing bare filenames in inline code")
        p.add_argument("--disable", action="append", default=[], metavar="CODE", help="disable a rule; repeatable")
        p.add_argument("--config", metavar="FILE", help=f"configuration file (default: ROOT/{CONFIG_NAME})")
        p.add_argument("--lock", metavar="FILE", help=f"lockfile path (default: ROOT/{LOCK_NAME})")
        return p

    check = common("check", "check documentation for broken references and changed sources")
    check.add_argument("-f", "--format", choices=["text", "json", "markdown", "sarif", "prompt"], default="text")
    check.add_argument("-o", "--output", metavar="FILE", help="write the report to a file instead of stdout")
    check.add_argument("--fail-on", choices=["error", "warning", "never"], help="minimum severity that exits with status 1 (default: error)")
    check.add_argument("--no-lock", action="store_true", help="do not compare against a lockfile")
    check.add_argument("--baseline", metavar="FILE", help=f"baseline file (default: ROOT/{BASELINE_NAME})")
    check.add_argument("--no-baseline", action="store_true", help="show findings hidden by the baseline")
    check.add_argument("--require-lock", action="store_true", help="fail if the lockfile does not exist")

    lock = common("lock", "create the initial approval lockfile")
    lock.add_argument("--force", action="store_true", help="replace an existing lockfile, even if documentation has errors")

    accept = common("accept", "approve selected documents after reviewing their changes")
    accept.add_argument("--all", action="store_true", help="approve all scanned documents; otherwise use --doc PATH")
    accept.add_argument("--force", action="store_true", help="approve even if the selected documents have broken references")

    fix = common("fix", "preview fixes for moved files; use --write to apply them")
    fix.add_argument("--write", action="store_true", help="apply the proposed fixes to documents")

    baseline = common("baseline", "record current findings so later checks report only new ones")
    baseline.add_argument("--baseline", metavar="FILE", help=f"baseline file (default: ROOT/{BASELINE_NAME})")
    baseline.add_argument("--force", action="store_true", help="overwrite an existing baseline")

    common("list", "list the documents and source dependencies that would be checked")
    sub.add_parser("rules", help="list diagnostic rule codes")
    return parser


def read_config(root: Path, custom: Optional[str]) -> Dict:
    path = Path(custom) if custom else root / CONFIG_NAME
    if not custom and not path.exists():
        return {}
    data = load_json(path)
    if not isinstance(data, dict):
        raise DocAnchorError(f"configuration must be a JSON object: {path}")
    unknown = set(data) - CONFIG_LISTS - {"strict", "fail_on"}
    if unknown:
        raise DocAnchorError(f"unknown configuration key(s): {', '.join(sorted(unknown))}")
    for key in CONFIG_LISTS:
        if key in data and (
            not isinstance(data[key], list)
            or not all(isinstance(v, str) and v for v in data[key])
        ):
            raise DocAnchorError(f"configuration '{key}' must be a list of non-empty strings")
    if "strict" in data and not isinstance(data["strict"], bool):
        raise DocAnchorError("configuration 'strict' must be true or false")
    if "fail_on" in data and data["fail_on"] not in ("error", "warning", "never"):
        raise DocAnchorError("configuration 'fail_on' must be error, warning, or never")
    return data


def analyze(args: argparse.Namespace) -> Tuple[Project, Report, Dict, List[str], Path]:
    root = Path(args.root).expanduser().resolve()
    config = read_config(root, args.config)
    # Exclusions affect documents only; excluded documents can still be valid link targets.
    project = Project(root)
    excludes = list(config.get("exclude", [])) + list(args.exclude)
    docs = discover(
        project,
        selected=args.doc or None,
        agent_only=args.agent_only,
        include=config.get("include") or None,
        exclude=excludes,
    )
    disable = list(config.get("disable", [])) + list(args.disable)
    scanner = Scanner(
        project,
        strict=bool(args.strict or config.get("strict", False)),
        disable=disable,
        ignore_targets=config.get("ignore_targets", []),
    )
    report = scanner.scan(docs)
    lock_path = Path(args.lock) if args.lock else root / LOCK_NAME
    return project, report, config, disable, lock_path


def full_scan(args: argparse.Namespace, config: Dict) -> bool:
    return not (args.doc or args.agent_only or args.exclude or config.get("exclude") or config.get("include"))


def error_count(report: Report) -> int:
    return sum(1 for f in report.findings if f.severity == "error")


def protect_output(path: Path, project: Project, report: Report, extra: Sequence[Path] = ()) -> None:
    resolved = path.resolve()
    protected = { (project.root / d).resolve() for d in report.documents }
    for deps in report.dependencies.values():
        protected.update((project.root / k.split("::", 1)[0]).resolve() for k in deps)
    protected.update(p.resolve() for p in extra)
    if resolved in protected:
        raise DocAnchorError(f"refusing to overwrite an input file: {path}")


def run(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help(sys.stderr)
        return 2
    if args.command == "rules":
        for code, (severity, description) in RULES.items():
            print(f"{code}  {severity:<7}  {description}")
        return 0

    project, report, config, disable, lock_path = analyze(args)

    if args.command == "list":
        for doc in report.documents:
            print(doc)
            for dep in sorted(report.dependencies.get(doc, {})):
                print(f"  -> {dep}")
        return 0

    if args.command == "check":
        if args.no_lock and (args.lock or args.require_lock):
            raise DocAnchorError("--no-lock cannot be combined with --lock or --require-lock")
        if args.no_baseline and args.baseline:
            raise DocAnchorError("--no-baseline cannot be combined with --baseline")
        if not args.no_lock:
            if lock_path.exists() or args.lock or args.require_lock:
                lock = load_lock(lock_path)
                add_drift(project, report, lock, full_scan(args, config), disable)
        baseline_path = Path(args.baseline) if args.baseline else project.root / BASELINE_NAME
        if not args.no_baseline and (args.baseline or baseline_path.exists()):
            apply_baseline(report, baseline_path)
        output = render(report, args.format)
        if args.output:
            out = Path(args.output)
            protect_output(out, project, report, [lock_path, baseline_path, Path(args.config) if args.config else project.root / CONFIG_NAME])
            atomic_write(out, output)
        else:
            sys.stdout.write(output)
        fail_on = args.fail_on or config.get("fail_on", "error")
        if fail_on == "never":
            return 0
        if fail_on == "warning":
            return 1 if report.findings else 0
        return 1 if error_count(report) else 0

    if args.command == "lock":
        if lock_path.exists() and not args.force:
            raise DocAnchorError(
                f"lockfile already exists: {lock_path}; use 'doc-anchor accept --doc PATH' or 'accept --all'"
            )
        protect_output(lock_path, project, report, [Path(args.config) if args.config else project.root / CONFIG_NAME])
        if error_count(report) and not args.force:
            raise DocAnchorError(
                f"cannot create lock: {error_count(report)} documentation error(s); run 'doc-anchor check' to review them, or use --force"
            )
        write_json(lock_path, snapshot(project, report))
        count = sum(len(v) for v in report.dependencies.values())
        print(f"Locked {len(report.documents)} document(s) and {count} source reference(s) in {lock_path.name}")
        return 0

    if args.command == "accept":
        if args.all and (args.doc or args.agent_only):
            raise DocAnchorError("--all cannot be combined with --doc or --agent-only")
        if not args.all and not args.doc:
            raise DocAnchorError("specify --doc PATH or --all")
        existing = load_lock(lock_path)
        if error_count(report) and not args.force:
            raise DocAnchorError(
                f"cannot approve: {error_count(report)} documentation error(s); fix them or use --force"
            )
        if args.all:
            if args.exclude or config.get("exclude") or config.get("include"):
                # Preserve approvals for documents excluded from this scan only if they still exist.
                updated = update_lock(existing, project, report, remove_missing=True)
            else:
                updated = snapshot(project, report)
        else:
            updated = update_lock(existing, project, report)
        write_json(lock_path, updated)
        print(f"Approved {len(report.documents)} document(s) in {lock_path.name}")
        return 0

    if args.command == "fix":
        changes, applied = collect_fixes(project, report)
        for line in applied:
            print(line)
        if args.write:
            for doc, content in changes.items():
                atomic_write(project.root / doc, content)
        suffix = "Applied" if args.write else "Preview:"
        print(f"{suffix} {len(applied)} fix(es) in {len(changes)} document(s)." +
              ("" if args.write or not applied else " Run again with --write to apply."))
        return 0

    if args.command == "baseline":
        baseline_path = Path(args.baseline) if args.baseline else project.root / BASELINE_NAME
        if baseline_path.exists() and not args.force:
            raise DocAnchorError(f"baseline already exists: {baseline_path}; use --force to overwrite")
        protect_output(baseline_path, project, report, [lock_path, Path(args.config) if args.config else project.root / CONFIG_NAME])
        if lock_path.exists():
            add_drift(project, report, load_lock(lock_path), full_scan(args, config), disable)
        write_json(baseline_path, baseline_data(report))
        print(f"Recorded {len(report.findings)} finding(s) in {baseline_path.name}")
        return 0

    raise DocAnchorError(f"unknown command: {args.command}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        return run(argv)
    except DocAnchorError as exc:
        print(f"doc-anchor: error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 0
    except KeyboardInterrupt:
        return 130
