import unittest

from helpers import ProjectCase
from doc_anchor.markdown import parse_document, slugify


class MarkdownTests(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(slugify("Hello, World!"), "hello-world")
        self.assertEqual(slugify("Use `run_all()` now"), "use-run_all-now")
        self.assertEqual(slugify("[Setup](a.md) & Café"), "setup--café")

    def test_duplicate_headings(self):
        d = parse_document("a.md", "# Test\n## Test\n## Test-1\n## Test\n")
        self.assertEqual(d.anchors, {"test", "test-1", "test-1-1", "test-2"})

    def test_setext_and_custom_anchors(self):
        d = parse_document("a.md", 'Title\n=====\n\n## Custom {#mine}\n\n<a id="html-id"></a>\n')
        self.assertTrue({"title", "mine", "html-id"} <= d.anchors)

    def test_frontmatter_ignored(self):
        d = parse_document("a.md", "---\nname: [x](missing.md)\n---\n# Real\n")
        self.assertEqual(d.links, [])
        self.assertEqual(d.anchors, {"real"})

    def test_fenced_content_not_links(self):
        d = parse_document("a.md", "```markdown\n[x](missing.md)\n# Fake\n```\n[y](real.md)\n")
        self.assertEqual([l.target for l in d.links], ["real.md"])
        self.assertEqual(d.anchors, set())

    def test_nested_and_different_fences(self):
        text = "````text\n```\n[x](a.md)\n````\n~~~bash\nmake test\n~~~\n"
        d = parse_document("a.md", text)
        self.assertEqual(d.links, [])
        self.assertEqual([s.text for s in d.segments], ["make test"])

    def test_inline_code_masks_links(self):
        d = parse_document("a.md", "`[x](a.md)` and [y](b.md)\n")
        self.assertEqual([l.target for l in d.links], ["b.md"])

    def test_link_syntaxes(self):
        text = (
            '[a](dir/file(1).md "Title")\n'
            '[b](<space name.md>)\n'
            '![c](image.png)\n'
            '[ref]: docs/ref.md\n'
            '[^1]: footnote\n'
        )
        d = parse_document("a.md", text)
        self.assertEqual(
            [l.target for l in d.links],
            ["dir/file(1).md", "space name.md", "image.png", "docs/ref.md"],
        )
        for link in d.links:
            self.assertEqual(d.lines[link.line - 1][link.col:link.col + len(link.target)], link.target)

    def test_prompted_console_ignores_output(self):
        d = parse_document("a.md", "```console\n$ make build\nmake fake output\n$ npm test\n```\n")
        self.assertEqual([s.text for s in d.segments], ["make build", "npm test"])

    def test_continuations_and_heredoc(self):
        text = "```bash\npython \\\n  scripts/a.py\ncat <<'EOF'\nmake imaginary\nEOF\nmake real\n```\n"
        d = parse_document("a.md", text)
        self.assertEqual(d.segments[0].text, "python scripts/a.py")
        self.assertEqual(d.segments[0].line, 2)
        self.assertNotIn("make imaginary", [s.text for s in d.segments])
        self.assertEqual(d.segments[-1].text, "make real")

    def test_comments_hide_content(self):
        d = parse_document("a.md", "<!-- [a](a.md)\n[b](b.md) -->\n[c](c.md)\n")
        self.assertEqual([l.target for l in d.links], ["c.md"])

    def test_suppression_forms(self):
        text = (
            "[a](a) <!-- doc-anchor: ignore DA001 -->\n"
            "<!-- doc-anchor: ignore -->\n"
            "[b](b)\n"
            "<!-- doc-anchor: off -->\n"
            "[c](c)\n"
            "<!-- doc-anchor: on -->\n"
            "[d](d)\n"
        )
        d = parse_document("a.md", text)
        self.assertTrue(d.is_suppressed(1, "DA001"))
        self.assertFalse(d.is_suppressed(1, "DA002"))
        self.assertTrue(d.is_suppressed(3, "DA005"))
        self.assertTrue(d.is_suppressed(5, "DA001"))
        self.assertFalse(d.is_suppressed(7, "DA001"))

    def test_directive_example_in_code_is_ignored(self):
        d = parse_document("a.md", "Use `<!-- doc-anchor: ignore-file -->` to ignore a file.\n")
        self.assertFalse(d.ignore_file)

    def test_invalid_directives(self):
        for comment in ["doc-anchor: bogus", "doc-anchor: track", "doc-anchor:"]:
            with self.subTest(comment=comment):
                with self.assertRaises(ValueError):
                    parse_document("a.md", f"<!-- {comment} -->")

    def test_unclosed_fence(self):
        d = parse_document("a.md", "```sh\nmake test\n")
        self.assertEqual(d.segments[0].text, "make test")
