import json
import os

from helpers import ProjectCase
from doc_anchor.project import DocAnchorError, matches, normalize
from doc_anchor.scan import split_shell


class LinkTests(ProjectCase):
    def test_valid_relative_root_and_encoded_links(self):
        self.write("docs/a b.md", "# Target\n")
        self.write("docs/guide.md", "# Local\n[x](#local)\n")
        self.write("README.md", "[a](docs/a%20b.md#target)\n[b](/docs/guide.md)\n[c](docs/)\n")
        self.assertEqual(self.codes(), [])

    def test_missing_link(self):
        self.write("README.md", "[missing](docs/nope.md)\n")
        f = self.scan().findings[0]
        self.assertEqual((f.code, f.line, f.target), ("DA001", 1, "docs/nope.md"))

    def test_external_and_outside_links_skipped(self):
        self.write("README.md", "[a](https://example.com)\n[b](mailto:a@example.com)\n[c](//example.com/x)\n[d](../outside.md)\n")
        r = self.scan()
        self.assertEqual(r.findings, [])
        self.assertEqual(r.references, 0)

    def test_missing_anchor_suggests_close_match(self):
        self.write("README.md", "# Installation\n[x](#instalation)\n")
        f = self.scan().findings[0]
        self.assertEqual(f.code, "DA002")
        self.assertEqual(f.severity, "warning")
        self.assertIn("#installation", f.suggestions)

    def test_cross_document_anchor(self):
        self.write("README.md", "[x](other.md#missing)\n")
        self.write("other.md", "# Present\n")
        self.assertEqual(self.codes(), ["DA002"])

    def test_extensionless_markdown_link(self):
        self.write("README.md", "[x](guide#hello)\n")
        self.write("guide.md", "# Hello\n")
        self.assertEqual(self.codes(), [])

    def test_source_line_links(self):
        self.write("app.py", "a = 1\nb = 2\n")
        self.write("README.md", "[ok](app.py#L1-L2)\n[bad](app.py#L9)\n")
        self.assertEqual(self.codes(), ["DA006"])

    def test_case_mismatch(self):
        self.write("src/App.py", "x = 1\n")
        self.write("README.md", "[x](src/app.py)\n")
        f = self.scan().findings[0]
        self.assertEqual(f.code, "DA008")
        self.assertEqual(f.suggestions, ["src/App.py"])

    def test_symlink_outside_root_is_not_followed(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as outside:
            secret = Path(outside) / "outside.py"
            secret.write_text("secret = 1\n")
            os.symlink(secret, self.root / "linked.py")
            self.write("README.md", "[x](linked.py)\n")
            self.assertEqual(self.codes(), ["DA001"])


class InlineTests(ProjectCase):
    def test_existing_and_missing_paths(self):
        self.write("src/app.py", "x = 1\n")
        self.write("README.md", "See `src/app.py`, `src/missing.py` and `src/`.\n")
        r = self.scan()
        self.assertEqual([f.target for f in r.findings], ["src/missing.py"])
        self.assertEqual(list(r.dependencies["README.md"]), ["src/app.py"])

    def test_relative_to_document(self):
        self.write("docs/example.py", "x=1\n")
        self.write("docs/README.md", "`example.py` and `./example.py`\n")
        self.assertEqual(self.codes(), [])

    def test_suffix_matching(self):
        self.write("packages/ui/src/button.ts", "export const button = 1;\n")
        self.write("README.md", "`src/button.ts`\n")
        r = self.scan()
        self.assertEqual(r.findings, [])
        self.assertIn("packages/ui/src/button.ts", r.dependencies["README.md"])

    def test_non_paths_ignored(self):
        self.write("README.md", " ".join("`" + x + "`" for x in [
            "and/or", "application/json", "https://example.com/a.py", "/api/users",
            "src/<name>.py", "src/*.py", "~/config.py", "@scope/pkg", "Node.js",
            "github.com/org/repo", ".md", "function(x)", "v1.2.3",
        ]) + "\n")
        self.assertEqual(self.codes(), [])

    def test_bare_filename_strict_mode(self):
        self.write("README.md", "Create `settings.yaml`.\n")
        self.assertEqual(self.codes(), [])
        r = self.scan(strict=True)
        self.assertEqual([(f.code, f.severity) for f in r.findings], [("DA003", "warning")])

    def test_line_suffixes(self):
        self.write("app.py", "one\ntwo\nthree\n")
        self.write("README.md", "`app.py:2` `app.py:1-3` `app.py:8` `app.py:3-1` `app.py:0`\n")
        self.assertEqual(self.codes(), ["DA006"] * 3)

    def test_python_symbols(self):
        self.write("app.py", (
            "from os import path\n"
            "LIMIT = 3\n\n"
            "@decorate\n"
            "class Client:\n"
            "    def __init__(self):\n"
            "        self.name = 'x'\n\n"
            "    async def send(self):\n"
            "        return 1\n\n"
            "if True:\n"
            "    def conditional(): pass\n"
        ))
        refs = ["path", "LIMIT", "Client", "Client.name", "Client.send", "conditional"]
        self.write("README.md", "\n".join(f"`app.py::{r}`" for r in refs) + "\n")
        r = self.scan()
        self.assertEqual(r.findings, [])
        self.assertEqual(len(r.dependencies["README.md"]), len(refs))

    def test_missing_symbol_suggestion(self):
        self.write("app.py", "def start():\n    pass\n")
        self.write("README.md", "`app.py::starts`\n")
        f = self.scan().findings[0]
        self.assertEqual(f.code, "DA005")
        self.assertEqual(f.suggestions, ["app.py::start"])

    def test_other_language_symbols(self):
        self.write("web/app.ts", "export function load() {\n  return 1;\n}\n")
        self.write("main.go", "package main\nfunc Start() {\n}\n")
        self.write("data.json", '{"server": {"port": 80}}')
        self.write("README.md", "`web/app.ts::load` `main.go::Start` `data.json::server.port` `web/app.ts::missing` `data.json::server.host`\n")
        self.assertEqual(sorted(f.target for f in self.scan().findings), ["data.json::server.host", "web/app.ts::missing"])

    def test_invalid_python_is_warning(self):
        self.write("app.py", "def broken(:\n")
        self.write("README.md", "`app.py::broken`\n")
        f = self.scan().findings[0]
        self.assertEqual((f.code, f.severity), ("DA005", "warning"))

    def test_explicit_tracking(self):
        self.write("src/a.py", "a=1\n")
        self.write("src/b.py", "b=1\n")
        self.write("notes.md", "# Notes\n")
        self.write("README.md", "<!-- doc-anchor: track src notes.md missing.txt -->\n")
        r = self.scan()
        self.assertEqual(sorted(r.dependencies["README.md"]), ["notes.md", "src/a.py", "src/b.py"])
        self.assertEqual([f.target for f in r.findings], ["missing.txt"])

    def test_environment_variables(self):
        self.write("README.md", "<!-- doc-anchor: env DB_URL MISSING_URL PRIVATE_ONLY -->\n`env:DB_URL`\n")
        self.write(".env.example", "DB_URL=\n")
        self.write(".env", "PRIVATE_ONLY=do-not-read\n")
        self.write("other.md", "MISSING_URL is only mentioned in documentation.\n")
        self.assertEqual(sorted(f.target for f in self.scan().findings), ["MISSING_URL", "PRIVATE_ONLY"])

    def test_duplicate_findings_collapsed(self):
        self.write("README.md", "`src/a.py` and `src/a.py`\n")
        self.assertEqual(len(self.scan().findings), 1)

    def test_ignore_file(self):
        self.write("README.md", "<!-- doc-anchor: ignore-file -->\n[x](missing.md)\n")
        self.assertEqual(self.codes(), [])

    def test_document_links_not_auto_locked(self):
        self.write("README.md", "[x](other.md)\n")
        self.write("other.md", "# Other\n")
        self.assertEqual(self.scan().dependencies["README.md"], {})


class CommandTests(ProjectCase):
    def package(self, path="package.json", scripts=None):
        self.write(path, json.dumps({"scripts": scripts if scripts is not None else {"build": "tsc", "test": "jest"}}))

    def block(self, body, path="README.md"):
        self.write(path, "```bash\n" + body + "\n```\n")

    def test_package_managers(self):
        self.package()
        self.block("npm run build\npnpm run build\nyarn run build\nbun run build\nnpm test\nnpm run missing")
        self.assertEqual([f.target for f in self.scan().findings], ["npm run missing"])

    def test_cd_changes_directory_only_within_block(self):
        self.package()
        self.package("web/package.json", {"dev": "vite"})
        self.write("README.md", "```sh\ncd web && npm run dev\nnpm run build\n```\n```sh\nnpm run build\n```\n")
        r = self.scan()
        self.assertEqual([(f.line, f.target) for f in r.findings], [(3, "npm run build")])

    def test_directory_flags(self):
        self.package("web/package.json", {"dev": "vite"})
        self.block("npm --prefix web run dev\npnpm -C web run dev\nnpm run dev --prefix web")
        self.assertEqual(self.codes(), [])

    def test_missing_prefix_directory(self):
        self.package()
        self.block("npm --prefix absent run dev")
        r = self.scan()
        self.assertEqual([(f.code, f.severity) for f in r.findings], [("DA004", "warning")])

    def test_workspace_and_optional_commands_skipped(self):
        self.package()
        self.block("npm run nope --workspace web\npnpm --filter web run nope\nnpm run nope --if-present\nnpm install something")
        self.assertEqual(self.codes(), [])

    def test_shorthand_builtins_skipped(self):
        self.package()
        self.block("yarn add left-pad\npnpm install\nyarn build\nbun test")
        self.assertEqual(self.codes(), [])

    def test_missing_manifest_warns(self):
        self.block("npm run build")
        r = self.scan()
        self.assertEqual([(f.code, f.severity) for f in r.findings], [("DA004", "warning")])

    def test_invalid_manifest_skipped(self):
        self.write("package.json", "{broken")
        self.block("npm run build")
        self.assertEqual(self.codes(), [])

    def test_subproject_document_fallback(self):
        self.package("services/api/package.json", {"serve": "python app.py"})
        self.write("services/api/README.md", "Run `npm run serve`.\n")
        self.assertEqual(self.codes(), [])

    def test_make_targets_includes_and_patterns(self):
        self.write("Makefile", "CC := gcc\ninclude rules.mk\n.PHONY: build\nbuild test:\n\techo ok\n%.out: %.in\n\techo\n")
        self.write("rules.mk", "lint:\n\techo lint\n")
        self.block("make build\nmake -j 4 test CC=clang\nmake lint\nmake result.out\nmake CC")
        self.assertEqual([f.target for f in self.scan().findings], ["make CC"])

    def test_make_directory_and_file(self):
        self.write("tools/Tasks.mk", "clean:\n\techo clean\n")
        self.write("web/Makefile", "serve:\n\techo serve\n")
        self.block("make -f tools/Tasks.mk clean\nmake -C web serve\nmake -C web missing")
        self.assertEqual([f.target for f in self.scan().findings], ["make missing"])

    def test_dynamic_makefile_skipped(self):
        self.write("Makefile", "$(foreach x,a b,$(eval $(x): ; ))\n$(NAME):\n\techo hi\n")
        self.block("make anything")
        self.assertEqual(self.codes(), [])

    def test_interpreters_and_wrappers(self):
        self.write("scripts/run.py", "print(1)\n")
        self.write("scripts/run.sh", "echo hi\n")
        self.block(
            "python scripts/run.py\n"
            "python3 -u scripts/missing.py\n"
            "uv run python scripts/run.py\n"
            "python -m pytest\n"
            "python -c 'print(1)'\n"
            "bash scripts/run.sh\n"
            "./scripts/run.sh\n"
            "./scripts/nope.sh\n"
            "node -e 'console.log(1)'"
        )
        self.assertEqual([f.target for f in self.scan().findings], ["scripts/missing.py", "./scripts/nope.sh"])

    def test_unknown_directory_suspends_checks(self):
        self.block("cd /tmp\npython missing.py\ncd other")
        self.assertEqual(self.codes(), [])

    def test_missing_cd(self):
        self.block("cd missing\nnpm run build")
        self.assertEqual([f.target for f in self.scan().findings], ["missing"])

    def test_clone_installation_instructions(self):
        self.package()
        self.block("git clone --depth 1 https://example.com/org/project.git\ncd project\nnpm run build\ncd ..")
        # The final cd .. leaves the repository and is allowed without reporting.
        self.assertEqual(self.codes(), [])

    def test_mkdir_creates_temporary_directory(self):
        self.block("mkdir -p generated\ncd generated\npython created.py")
        self.assertEqual(self.codes(), [])

    def test_commands_are_never_executed(self):
        marker = self.root / "executed"
        self.write("run.sh", f"touch {marker}\n")
        self.block("bash run.sh\n./run.sh")
        self.assertEqual(self.codes(), [])
        self.assertFalse(marker.exists())

    def test_inline_command_cd_does_not_persist(self):
        self.package()
        self.write("web/x.txt", "x")
        self.write("README.md", "Use `cd web` and `npm run build`.\n")
        self.assertEqual(self.codes(), [])

    def test_split_shell(self):
        self.assertEqual(split_shell('echo "a && b" && make test; npm test'), [["echo", "a && b"], ["make", "test"], ["npm", "test"]])
        self.assertEqual(split_shell("echo 'unterminated"), [])


class DiscoveryTests(ProjectCase):
    def test_default_discovery_and_agent_filter(self):
        for p in ["README.md", "AGENTS.md", "CHANGELOG.md", ".claude/skills/x/SKILL.md",
                  ".github/copilot-instructions.md", "node_modules/pkg/README.md", ".venv/a.md"]:
            self.write(p, "# Doc\n")
        self.assertEqual(self.scan().documents, [".claude/skills/x/SKILL.md", ".github/copilot-instructions.md", "AGENTS.md", "README.md"])
        self.assertEqual(self.scan(agent_only=True).documents, [".claude/skills/x/SKILL.md", ".github/copilot-instructions.md", "AGENTS.md"])

    def test_explicit_selection(self):
        self.write("README.md", "")
        self.write("CHANGELOG.md", "")
        self.write("docs/a.md", "")
        self.assertEqual(self.scan(selected=["CHANGELOG.md"]).documents, ["CHANGELOG.md"])
        self.assertEqual(self.scan(selected=["docs"]).documents, ["docs/a.md"])
        self.assertEqual(self.scan(selected=["docs/**/*.md"]).documents, ["docs/a.md"])
        with self.assertRaises(DocAnchorError):
            self.scan(selected=["absent.md"])

    def test_globs_and_normalization(self):
        self.assertTrue(matches("docs/a/b.md", ["docs/**"]))
        self.assertTrue(matches("docs/b.md", ["docs/**/*.md"]))
        self.assertFalse(matches("docs/a/b.md", ["docs/*.md"]))
        self.assertTrue(matches("docs/archive/a.md", ["archive"]))
        self.assertEqual(normalize("docs", "../src/a.py"), "src/a.py")
        self.assertIsNone(normalize("", "../a"))
