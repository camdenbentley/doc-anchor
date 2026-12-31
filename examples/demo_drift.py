"""Demonstrate approval locks using a corrected temporary copy of examples/demo."""

import shutil
import tempfile
from pathlib import Path

try:
    from doc_anchor.cli import main
except ImportError:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from doc_anchor.cli import main


def replace(path, replacements):
    text = path.read_text(encoding="utf-8")
    for old, new in replacements:
        if old not in text:
            raise SystemExit(f"expected text not found in {path.name}: {old}")
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")


def run(*args):
    print("$ doc-anchor " + args[0] + " <copy>" + "".join(" " + a for a in args[1:]), flush=True)
    main([args[0], str(ROOT), *args[1:]])
    print(flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        ROOT = Path(tmp) / "demo"
        shutil.copytree(Path(__file__).resolve().parent / "demo", ROOT)
        main(["fix", str(ROOT), "--write"])
        tick = chr(96)
        replace(ROOT / "AGENTS.md", [
            ("npm run buld", "npm run build"),
            ("make fmt", "make format"),
            ("validate_job", "validate"),
            (f"- The old scheduler was removed, but this line still mentions {tick}src/scheduler.py{tick}.\n", ""),
            ("#architecture", "#installation"),
            (" REDIS_URL", ""),
        ])
        print(flush=True)
        run("lock")
        print("Changing Worker.run in src/worker.py...\n", flush=True)
        replace(ROOT / "src/worker.py", [("job needs an id", "missing job identifier")])
        run("check")
        run("accept", "--doc", "AGENTS.md")
        run("check")
