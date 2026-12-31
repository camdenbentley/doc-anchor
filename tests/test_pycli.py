
from helpers import ProjectCase

from doc_anchor.project import Project

from doc_anchor.scan import Scanner, discover


class PythonCommandTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.write("src/acme/__init__.py")
        self.write("src/acme/__main__.py", "from .cli import main\nmain()\n")
        self.write("src/acme/cli.py", """import argparse

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output", "-o")
    p.add_argument("--color", action=argparse.BooleanOptionalAction)
    sub = p.add_subparsers()
    check = sub.add_parser("check")
    check.add_argument("--strict", action="store_true")
""")
        self.write("pyproject.toml", """[project]
name = "acme"

[project.scripts]
acme = "acme.cli:main"
"acme-admin" = 'acme.cli:main'
external-acme = "external.cli:main"
""")

    def inline(self, command):
        self.write("README.md", "Run " + chr(96) + command + chr(96) + ".\n")
        return self.scan()

    def block(self, command):
        fence = chr(96) * 3
        self.write("README.md", fence + "bash\n" + command + "\n" + fence + "\n")
        return self.scan()

    def test_valid_modules_and_options(self):
        r = self.block(
            "python -m acme --output x --no-color\n"
            "python3 -m acme.cli check --strict --help\n"
            "uv run acme --output=x\n"
            "acme-admin check --str\n"
            "python -m acme -- --anything\n"
            "python -m unittest discover --verbose\n"
            "external-acme --whatever\n"
        )
        self.assertEqual(r.findings, [])
        self.assertIn("src/acme/cli.py", r.dependencies["README.md"])
        self.assertIn("src/acme/__main__.py", r.dependencies["README.md"])

    def test_missing_module_suggests_replacement(self):
        r = self.inline("python -m acme.clii")
        self.assertEqual([(f.code, f.target) for f in r.findings], [("DA004", "acme.clii")])
        self.assertEqual(r.findings[0].suggestions[0], "acme.cli")

    def test_package_without_main(self):
        self.write("src/acme/lib/__init__.py")
        self.inline("python -m acme.lib")
        self.assertEqual(self.codes(), ["DA004"])

    def test_unknown_inline_console_option(self):
        r = self.inline("acme check --strickt")
        self.assertEqual([f.code for f in r.findings], ["DA009"])
        self.assertEqual(r.findings[0].suggestions, ["--strict"])

    def test_scripts_and_pythonpath(self):
        self.write("scripts/run.py", "import argparse\np=argparse.ArgumentParser(allow_abbrev=False)\np.add_argument('--dry-run')\n")
        self.write("lib/custom/__init__.py")
        self.write("lib/custom/job.py", "print('ok')\n")
        r = self.block(
            "python scripts/run.py --dry-run\n"
            "./scripts/run.py --dry\n"
            "PYTHONPATH=lib python -m custom.job\n"
            "PYTHONPATH=lib python -m custom.missing\n"
        )
        self.assertEqual(sorted(f.code for f in r.findings), ["DA004", "DA009"])

    def test_missing_console_target(self):
        self.write("pyproject.toml", "[project.scripts]\nacme = 'acme.removed:main'\n")
        r = self.inline("acme check")
        self.assertEqual([f.code for f in r.findings], ["DA004"])
        self.assertIn("acme.removed", r.findings[0].message)

    def test_monorepo_console_commands(self):
        self.write("web/pyproject.toml", '[project.scripts]\nacme = "webapp:main"\n')
        self.write("web/webapp.py", "import argparse\np=argparse.ArgumentParser()\np.add_argument('--web')\n")
        r = self.block("acme --strict\ncd web\nacme --web\nacme --strict\n")
        self.assertEqual([f.code for f in r.findings], ["DA009"])
        self.assertEqual(r.findings[0].line, 5)

    def test_dynamic_parsers_are_skipped(self):
        cases = [
            "import argparse\np=argparse.ArgumentParser()\nfor x in ['--a']: p.add_argument(x)\n",
            "import argparse\np=argparse.ArgumentParser()\np.parse_known_args()\n",
            "import argparse\np=argparse.ArgumentParser()\np.add_argument('rest', nargs=argparse.REMAINDER)\n",
            "import sys\nprint(sys.argv)\n",
            "this is not python !\n",
        ]
        for source in cases:
            with self.subTest(source=source):
                self.write("src/acme/cli.py", source)
                self.assertEqual(self.inline("acme --unknown").findings, [])

    def test_imported_helper_options(self):
        self.write("src/acme/options.py", "import argparse\ndef add(p):\n p.add_argument('--shared')\n")
        self.write("src/acme/cli.py", "import argparse\nfrom acme import options\np=argparse.ArgumentParser()\noptions.add(p)\n")
        r = self.inline("python -m acme --shared")
        self.assertEqual(r.findings, [])
        self.assertIn("src/acme/options.py", r.dependencies["README.md"])

    def test_disable_ignore_and_lock_drift(self):
        self.inline("python -m acme --removed")
        project = Project(self.root)
        disabled = Scanner(project, disable=["DA009"]).scan(discover(project))
        self.assertEqual(disabled.findings, [])
        self.write("README.md", self.read("README.md").rstrip() + " <!-- doc-anchor: ignore DA009 -->\n")
        self.assertEqual(self.codes(), [])

        self.inline("python -m acme --strict")
        self.assertEqual(self.cli("lock")[0], 0)
        path = "src/acme/cli.py"
        self.write(path, self.read(path).replace("--strict", "--exact"))
        code, data = self.json_cli()
        self.assertEqual(code, 1)
        self.assertEqual(sorted(f["code"] for f in data["findings"]), ["DA009", "DA010"])

    def test_placeholders_and_unknown_directories(self):
        r = self.block("python -m acme.<name>\nacme --<option>\ncd /tmp\npython -m acme.missing\nacme --unknown\n")
        self.assertEqual(r.findings, [])
