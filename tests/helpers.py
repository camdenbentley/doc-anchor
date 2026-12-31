import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from doc_anchor.cli import main
from doc_anchor.project import Project
from doc_anchor.scan import Scanner, discover


class ProjectCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, path, content=""):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            with open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(content)
        return p

    def read(self, path):
        with open(self.root / path, "r", encoding="utf-8", newline="") as fh:
            return fh.read()

    def scan(self, strict=False, **kwargs):
        project = Project(self.root)
        docs = discover(project, selected=kwargs.pop("selected", None), **kwargs)
        return Scanner(project, strict=strict).scan(docs)

    def codes(self, strict=False):
        return [f.code for f in self.scan(strict=strict).findings]

    def cli(self, command, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([command, str(self.root), *args])
        return code, out.getvalue(), err.getvalue()

    def json_cli(self, *args):
        code, out, err = self.cli("check", "--format", "json", *args)
        self.assertNotEqual(code, 2, err)
        return code, json.loads(out)
