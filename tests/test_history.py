import os
import shutil
import subprocess
import unittest
from unittest import mock

from helpers import ProjectCase

from doc_anchor.history import History
from doc_anchor.project import Project


@unittest.skipUnless(shutil.which("git"), "Git is required")
class HistoryTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "change")

    def move(self, old, new):
        (self.root / new).parent.mkdir(parents=True, exist_ok=True)
        self.git("mv", old, new)

    def test_renamed_file_link_preview_and_write(self):
        self.write("docs/old guide.md", "# Setup\n")
        self.write("docs/index.md", "[Setup](old%20guide.md#setup)\n")
        self.git("add", ".")
        self.git("commit", "-qm", "init")
        self.move("docs/old guide.md", "docs/new guide.md")
        code, out, err = self.cli("fix")
        self.assertEqual(code, 0, err)
        self.assertIn("new%20guide.md", out)
        self.assertIn("old%20guide.md", self.read("docs/index.md"))
        code, out, err = self.cli("fix", "--write")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read("docs/index.md"), "[Setup](new%20guide.md#setup)\n")
        self.assertEqual(self.codes(), [])

    def test_rename_chain_and_directory(self):
        self.write("src/old/a.py", "def run():\n    return 1\n")
        self.write("src/old/b.py", "VALUE = 2\n")
        self.commit()
        self.move("src/old", "src/middle")
        self.commit()
        self.move("src/middle", "src/current")
        self.commit()
        tick = chr(96)
        self.write("README.md", f"{tick}src/old/{tick}\n\n{tick}src/old/a.py::run{tick}\n")
        report = self.scan()
        self.assertEqual([f.edit.new for f in report.findings], ["src/current/", "src/current/a.py"])
        self.assertEqual(self.cli("fix", "--write")[0], 0)
        self.assertEqual(self.codes(), [])

    def test_history_precedes_same_filename(self):
        self.write("src/old.py", "original content\n")
        self.write("other/old.py", "unrelated content\n")
        self.write("third/old.py", "another unrelated file\n")
        self.commit()
        self.move("src/old.py", "src/renamed.py")
        self.commit()
        self.move("src/renamed.py", "src/final.py")
        self.commit()
        # Restore no files; the old name is different from the final name.
        tick = chr(96)
        self.write("README.md", f"{tick}src/old.py{tick}\n")
        report = self.scan()
        self.assertEqual(report.findings[0].edit.new, "src/final.py")

    def test_most_recent_use_of_recreated_path(self):
        self.write("a.txt", "first file with original content\n")
        self.commit()
        self.move("a.txt", "first.txt")
        self.commit()
        self.write("a.txt", "completely different second file\n123456789\n")
        self.commit()
        self.move("a.txt", "second.txt")
        self.commit()
        self.assertEqual(History(Project(self.root)).renamed("a.txt"), "second.txt")

    def test_deleted_destination_is_not_suggested(self):
        self.write("a.txt", "unique content for deletion\n")
        self.commit()
        self.move("a.txt", "b.txt")
        self.commit()
        self.git("rm", "-q", "b.txt")
        self.commit()
        self.assertIsNone(History(Project(self.root)).renamed("a.txt"))

    def test_split_directory_is_not_automatically_fixed(self):
        self.write("bundle/a.txt", "alpha content\n")
        self.write("bundle/b.txt", "beta content\n")
        self.commit()
        self.move("bundle/a.txt", "left/a.txt")
        self.move("bundle/b.txt", "right/b.txt")
        self.commit()
        os.rmdir(self.root / "bundle")
        tick = chr(96)
        self.write("README.md", "[Bundle](bundle/)\n")
        report = self.scan()
        self.assertEqual(len(report.findings), 1)
        self.assertIsNone(report.findings[0].edit)

    def test_subdirectory_root(self):
        self.write("sub/old.txt", "content inside subdirectory\n")
        self.commit()
        self.move("sub/old.txt", "sub/new.txt")
        self.commit()
        self.assertEqual(History(Project(self.root / "sub")).renamed("old.txt"), "new.txt")
        self.move("sub/new.txt", "outside.txt")
        self.commit()
        self.assertIsNone(History(Project(self.root / "sub")).renamed("new.txt"))

    def test_lazy_history_and_unavailable_git(self):
        self.write("README.md", "[Existing](existing.md)\n")
        self.write("existing.md", "# Existing\n")
        with mock.patch.object(History, "git", side_effect=AssertionError("unnecessary Git call")):
            self.assertEqual(self.scan().findings, [])
        self.write("archive/worker.py")
        self.write("README.md", "[Worker](src/worker.py)\n")
        with mock.patch("doc_anchor.history.subprocess.run", side_effect=FileNotFoundError):
            report = self.scan()
        self.assertEqual(report.findings[0].edit.new, "archive/worker.py")

    def test_repository_without_commits(self):
        self.assertIsNone(History(Project(self.root)).renamed("missing.md"))
