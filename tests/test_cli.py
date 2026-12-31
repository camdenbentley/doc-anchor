import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from helpers import ProjectCase
from doc_anchor.cli import main


class LockTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.write("src/app.py", "def run():\n    return 1\n\ndef other():\n    return 2\n")
        self.write("src/config.json", '{"port": 1}\n')
        self.write("AGENTS.md", "Run `src/app.py::run`.\n")
        self.write("README.md", "Config: `src/config.json`\n")

    def lock(self):
        result = self.cli("lock")
        self.assertEqual(result[0], 0, result[2])

    def test_lock_and_unchanged(self):
        self.lock()
        code, data = self.json_cli()
        self.assertEqual(code, 0)
        self.assertEqual(data["findings"], [])

    def test_changed_symbol_detected(self):
        self.lock()
        self.write("src/app.py", self.read("src/app.py").replace("return 1", "return 10"))
        code, data = self.json_cli()
        self.assertEqual(code, 1)
        f = data["findings"][0]
        self.assertEqual(f["code"], "DA010")
        self.assertEqual(f["doc"], "AGENTS.md")
        self.assertIn("has not changed", f["message"])

    def test_unrelated_symbol_change_ignored(self):
        self.lock()
        self.write("src/app.py", self.read("src/app.py").replace("return 2", "return 20"))
        self.assertEqual(self.cli("check")[0], 0)

    def test_line_endings_do_not_trigger_drift(self):
        self.lock()
        self.write("src/app.py", self.read("src/app.py").replace("\n", "\r\n"))
        self.assertEqual(self.cli("check")[0], 0)

    def test_acceptance_is_selective(self):
        self.lock()
        self.write("src/app.py", "def run():\n    return 3\n")
        self.write("src/config.json", '{"port": 2}\n')
        code, _, err = self.cli("accept", "--doc", "AGENTS.md")
        self.assertEqual(code, 0, err)
        _, data = self.json_cli()
        self.assertEqual([f["doc"] for f in data["findings"]], ["README.md"])
        self.assertEqual(self.cli("accept", "--all")[0], 0)
        self.assertEqual(self.cli("check")[0], 0)

    def test_lock_refuses_overwrite(self):
        self.lock()
        before = self.read(".doc-anchor.lock.json")
        self.write("src/config.json", "{}")
        self.assertEqual(self.cli("lock")[0], 2)
        self.assertEqual(before, self.read(".doc-anchor.lock.json"))
        self.assertEqual(self.cli("lock", "--force")[0], 0)

    def test_lock_refuses_broken_docs(self):
        self.write("README.md", "[bad](missing.md)\n")
        self.assertEqual(self.cli("lock")[0], 2)
        self.assertFalse((self.root / ".doc-anchor.lock.json").exists())
        self.assertEqual(self.cli("lock", "--force")[0], 0)

    def test_accept_refuses_broken_docs(self):
        self.lock()
        (self.root / "src/config.json").unlink()
        self.assertEqual(self.cli("accept", "--all")[0], 2)

    def test_new_and_removed_dependencies(self):
        self.lock()
        self.write("README.md", "Now `src/app.py`\n")
        self.write("NEW.md", "See `src/config.json`\n")
        _, data = self.json_cli()
        pairs = sorted((f["doc"], f["code"]) for f in data["findings"])
        self.assertEqual(pairs, [("NEW.md", "DA011"), ("README.md", "DA011"), ("README.md", "DA012")])

    def test_deleted_document(self):
        self.lock()
        (self.root / "README.md").unlink()
        _, data = self.json_cli()
        self.assertEqual([f["code"] for f in data["findings"]], ["DA012"])
        _, partial = self.json_cli("--doc", "AGENTS.md")
        self.assertEqual(partial["findings"], [])
        self.assertEqual(self.cli("accept", "--all")[0], 0)
        self.assertNotIn("README.md", json.loads(self.read(".doc-anchor.lock.json"))["documents"])

    def test_disable_lock(self):
        self.lock()
        self.write("src/config.json", "{}")
        self.assertEqual(self.cli("check", "--no-lock")[0], 0)
        self.assertEqual(self.cli("check", "--no-lock", "--require-lock")[0], 2)

    def test_required_and_invalid_lock(self):
        self.assertEqual(self.cli("check", "--require-lock")[0], 2)
        self.write(".doc-anchor.lock.json", '{"version": 2}')
        self.assertEqual(self.cli("check")[0], 2)
        self.write(".doc-anchor.lock.json", '{"version": 1, "documents": {"a": 3}}')
        self.assertEqual(self.cli("check")[0], 2)

    def test_accept_requires_selection(self):
        self.lock()
        self.assertEqual(self.cli("accept")[0], 2)
        self.assertEqual(self.cli("accept", "--all", "--doc", "README.md")[0], 2)

    def test_package_lock_tracks_only_documented_script(self):
        self.write("package.json", json.dumps({"version": "1", "scripts": {"build": "a"}}))
        self.write("README.md", "`npm run build`\n")
        self.lock()
        self.write("package.json", json.dumps({"version": "2", "scripts": {"build": "a"}}))
        self.assertEqual(self.cli("check")[0], 0)
        self.write("package.json", json.dumps({"version": "2", "scripts": {"build": "b"}}))
        self.assertEqual(self.cli("check")[0], 1)

    def test_edited_document_message(self):
        self.lock()
        self.write("src/config.json", "{}")
        self.write("README.md", self.read("README.md") + "Updated.\n")
        _, data = self.json_cli()
        self.assertIn("also edited", data["findings"][0]["message"])


class CliTests(ProjectCase):
    def test_output_formats(self):
        self.write("README.md", "# Title\n[a](missing.md) [b](README.md#wrong)\n")
        code, text, _ = self.cli("check")
        self.assertEqual(code, 1)
        self.assertIn("README.md:2: error DA001", text)
        self.assertIn("1 error(s), 1 warning(s)", text)
        _, md, _ = self.cli("check", "--format", "markdown")
        self.assertIn("| README.md:2 | error | DA001 |", md)
        _, sarif, _ = self.cli("check", "--format", "sarif")
        data = json.loads(sarif)
        self.assertEqual(data["version"], "2.1.0")
        self.assertEqual(len(data["runs"][0]["results"]), 2)
        _, prompt, _ = self.cli("check", "--format", "prompt")
        self.assertIn("Line 2 [DA001, error]", prompt)

    def test_clean_formats(self):
        self.write("README.md", "# Fine\n")
        self.assertIn("No documentation drift found.", self.cli("check", "-f", "markdown")[1])
        self.assertIn("No changes are needed.", self.cli("check", "-f", "prompt")[1])

    def test_fail_thresholds(self):
        self.write("README.md", "[a](#missing)\n")
        self.assertEqual(self.cli("check")[0], 0)
        self.assertEqual(self.cli("check", "--fail-on", "warning")[0], 1)
        self.write("README.md", "[a](missing.md)\n")
        self.assertEqual(self.cli("check", "--fail-on", "never")[0], 0)

    def test_configuration(self):
        self.write(".doc-anchor.json", json.dumps({
            "exclude": ["archive/**"],
            "disable": ["DA002"],
            "ignore_targets": ["generated/**"],
            "fail_on": "warning",
        }))
        self.write("archive/old.md", "[x](missing.md)\n")
        self.write("README.md", "[a](#missing)\n`generated/out.py`\n[x](archive/old.md)\n")
        code, data = self.json_cli()
        self.assertEqual(code, 0)
        self.assertEqual(data["documents"], ["README.md"])
        self.assertEqual(data["findings"], [])

    def test_invalid_configuration(self):
        invalid = [
            [], {"unknown": 1}, {"exclude": "docs"}, {"strict": "yes"},
            {"fail_on": "always"}, {"disable": ["DA999"]},
        ]
        for config in invalid:
            with self.subTest(config=config):
                self.write(".doc-anchor.json", json.dumps(config))
                self.assertEqual(self.cli("check")[0], 2)

    def test_missing_root_and_files(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["check", str(self.root / "absent")]), 2)
        self.assertEqual(self.cli("check", "--config", str(self.root / "none.json"))[0], 2)

    def test_baseline_hides_only_existing_findings(self):
        self.write("README.md", "[a](missing.md)\n")
        self.assertEqual(self.cli("baseline")[0], 0)
        self.assertEqual(self.cli("check")[0], 0)
        self.assertEqual(self.cli("check", "--no-baseline")[0], 1)
        self.assertEqual(self.cli("baseline")[0], 2)
        self.write("README.md", "\n[a](missing.md)\n[b](missing.md)\n")
        code, data = self.json_cli()
        self.assertEqual(code, 1)
        self.assertEqual(len(data["findings"]), 1)
        self.assertEqual(data["summary"]["baselined"], 1)
        self.assertEqual(self.cli("baseline", "--force")[0], 0)

    def test_invalid_baseline(self):
        self.write(".doc-anchor.baseline.json", '{"version":1,"findings":[{}]}')
        self.assertEqual(self.cli("check")[0], 2)

    def test_output_file_and_protection(self):
        self.write("README.md", "# Hi\n")
        out = self.root / "report.json"
        self.assertEqual(self.cli("check", "-f", "json", "-o", str(out))[0], 0)
        self.assertEqual(json.loads(out.read_text())["summary"]["documents"], 1)
        self.assertEqual(self.cli("check", "-o", str(self.root / "README.md"))[0], 2)
        self.assertEqual(self.read("README.md"), "# Hi\n")

    def test_fix_preview_and_write(self):
        self.write("docs/new/guide.md", "# Setup\n")
        self.write("lib/tool.py", "x=1\n")
        original = "\ufeff[Guide](guide.md#setup) and `src/tool.py`\r\nLast line"
        self.write("README.md", original)
        code, out, _ = self.cli("fix")
        self.assertEqual(code, 0)
        self.assertIn("Preview: 2 fix(es)", out)
        self.assertEqual(self.read("README.md"), original)
        self.assertEqual(self.cli("fix", "--write")[0], 0)
        self.assertEqual(self.read("README.md"), "\ufeff[Guide](docs/new/guide.md#setup) and `lib/tool.py`\r\nLast line")
        self.assertEqual(self.cli("check")[0], 0)

    def test_fix_relative_document_and_directories(self):
        self.write("root.py", "")
        self.write("shared/old.md", "# Old\n")
        self.write("docs/README.md", "[x](old.md)\n")
        self.cli("fix", "--write")
        self.assertEqual(self.read("docs/README.md"), "[x](../shared/old.md)\n")

    def test_ambiguous_fix_not_applied(self):
        self.write("a/tool.py", "")
        self.write("b/tool.py", "")
        self.write("README.md", "`src/tool.py`\n")
        _, out, _ = self.cli("fix", "--write")
        self.assertIn("0 fix(es)", out)
        self.assertEqual(self.read("README.md"), "`src/tool.py`\n")

    def test_fix_preserves_permissions(self):
        self.write("lib/tool.py", "")
        p = self.write("README.md", "`src/tool.py`\n")
        os.chmod(p, 0o600)
        self.cli("fix", "--write")
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_list_disable_and_exclude(self):
        self.write("a.py", "")
        self.write("README.md", "`a.py` [x](missing.md)\n")
        self.write("other.md", "")
        _, out, _ = self.cli("list")
        self.assertIn("README.md\n  -> a.py", out)
        self.assertEqual(self.cli("check", "--disable", "DA001")[0], 0)
        _, data = self.json_cli("--exclude", "README.md")
        self.assertEqual(data["documents"], ["other.md"])

    def test_suppression_count(self):
        self.write("README.md", "[x](missing.md) <!-- doc-anchor: ignore DA001 -->\n")
        code, data = self.json_cli()
        self.assertEqual(code, 0)
        self.assertEqual(data["summary"]["suppressed"], 1)

    def test_module_entrypoint(self):
        src = str(Path(__file__).resolve().parents[1] / "src")
        env = dict(os.environ, PYTHONPATH=src)
        p = subprocess.run([sys.executable, "-m", "doc_anchor", "rules"], env=env, text=True, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("DA010", p.stdout)
        p = subprocess.run([sys.executable, "-m", "doc_anchor", "--version"], env=env, text=True, capture_output=True)
        self.assertEqual(p.returncode, 0)
        self.assertIn("0.1.0", p.stdout)
