# doc-anchor

**Catch documentation and AI agent instructions that no longer match your code.**

doc-anchor is an offline command-line tool that checks README files, Markdown documentation, and agent instruction files such as `AGENTS.md`, `CLAUDE.md`, and `SKILL.md`. It finds missing files, broken links and anchors, removed package scripts and Make targets, deleted symbols, invalid line references, and environment variables that no longer appear in the project.

An optional lockfile also detects a less obvious problem: code that still exists but **changed after someone last reviewed the documentation describing it**. Commit the lockfile, and CI will tell you which documents need another look.

No dependencies, no API keys, no network access. Documented commands are inspected, never executed.

## Why

Coding agents tend to trust repository instructions even when those instructions are stale. In a [discussion on r/ClaudeCode](http://reddit.com/r/ClaudeCode/comments/1yqofhh/coding_agents_followed_a_stale_claudemd_or/), a reported study found that Claude Code and Codex CLI followed a stale `CLAUDE.md` or `AGENTS.md` over the actual code in 90.1% of measured choices. Another [r/AI_Agents discussion](https://reddit.com/r/AI_Agents/comments/1yvw28m/when_your_agent_trusts_a_doc_thats_out_of_date/) describes internal documentation becoming wrong just 17 days after it was marked verified.

doc-anchor gives both people and agents a fast, deterministic check before the next change is merged.

## Install

Requires Python 3.9 or newer.

```bash
git clone https://github.com/camdenbentley/doc-anchor.git
cd doc-anchor
pip install .
```

Or run directly from the checkout:

```bash
PYTHONPATH=src python3 -m doc_anchor check /path/to/your/repo
```

## Usage

The [demo project](examples/demo) contains intentionally stale instructions:

```console
$ doc-anchor check examples/demo
AGENTS.md:8: error DA004: script 'buld' is not defined in 'package.json'
  possible replacement: build
AGENTS.md:9: error DA004: target 'fmt' is not defined in 'Makefile'
  possible replacement: format
AGENTS.md:19: error DA005: symbol 'validate_job' was not found in 'src/worker.py'
  possible replacement: src/worker.py::validate
AGENTS.md:21: error DA003: path 'src/scheduler.py' does not exist
AGENTS.md:22: error DA003: path 'src/parser.py' does not exist
  possible replacement: src/lib/parser.py
AGENTS.md:24: warning DA002: anchor '#architecture' was not found in 'docs/setup.md'
AGENTS.md:26: error DA007: environment variable 'REDIS_URL' was not found in project files

2 document(s), 18 reference(s): 6 error(s), 1 warning(s)
```

### Check a selection of documents

```bash
doc-anchor check . --agent-only
doc-anchor check . --doc README.md --doc "docs/**/*.md"
doc-anchor list .
```

`list` shows every discovered document and the source files or symbols associated with it.

### Fix moved files

doc-anchor uses local Git history to find renamed files and directories, even when the filename changed. It follows successive renames in the latest 1,000 commits and includes staged renames. If Git history does not identify a destination, it falls back to a unique matching filename elsewhere in the repository or a letter-case correction. `fix` only previews changes unless you pass `--write`. Ambiguous matches are left unchanged. In directories without Git, or when Git is unavailable, the filename-based fallback still works.

```console
$ doc-anchor fix examples/demo
AGENTS.md:22: src/parser.py -> src/lib/parser.py
Preview: 1 fix(es) in 1 document(s). Run again with --write to apply.
```

### Track approved documentation

```bash
# After reviewing your documentation, record the referenced source content.
doc-anchor lock .
git add .doc-anchor.lock.json

# Later checks automatically use the lockfile.
doc-anchor check .

# After updating a document, approve just that document.
doc-anchor accept . --doc AGENTS.md

# Approve everything after a full review.
doc-anchor accept . --all
```

Referencing a specific symbol limits drift alerts to that symbol. For example, changing an unrelated function in a file does not invalidate a reference to `src/app.py::Client.send`. Documented npm, pnpm, yarn, and Bun scripts track only the referenced script, so unrelated `package.json` version changes do not trigger an alert. <!-- doc-anchor: ignore DA003 -->

Try the complete workflow without modifying the example files:

```bash
python3 examples/demo_drift.py
```

This corrects a temporary copy of the demo, locks it, changes one method, and prints:

```text
Changing Worker.run in src/worker.py...

$ doc-anchor check <copy>
AGENTS.md:18: error DA010: 'src/worker.py::Worker.run' changed after approval; document has not changed since approval
docs/setup.md:7: error DA010: 'src/worker.py' changed after approval; document has not changed since approval

2 document(s), 16 reference(s): 2 error(s), 0 warning(s)

$ doc-anchor accept <copy> --doc AGENTS.md
Approved 1 document(s) in .doc-anchor.lock.json

$ doc-anchor check <copy>
docs/setup.md:7: error DA010: 'src/worker.py' changed after approval; document has not changed since approval

2 document(s), 16 reference(s): 1 error(s), 0 warning(s)
```

### Adopt it in an existing project

```bash
doc-anchor baseline .
git add .doc-anchor.baseline.json
doc-anchor check .
```

A baseline hides previously recorded findings while still reporting new ones. Entries are independent of line numbers, so adding unrelated lines does not bring old findings back. Creating another baseline requires `--force`. Review and refresh it periodically to remove resolved entries.

### Get a prompt for a coding agent

```bash
doc-anchor check . --format prompt --fail-on never > review-prompt.txt
```

## What is checked

<!-- The following examples illustrate syntax and do not refer to this repository. -->
<!-- doc-anchor: off -->

| Syntax in Markdown | Check |
|---|---|
| `[Guide](docs/guide.md#install)` | Local file or directory exists; Markdown heading anchor exists. Reference-style links and images are included. |
| `[Worker](src/worker.py#L10-L20)` | The referenced source lines exist. |
| Inline code `src/worker.py`, `src/`, `src/worker.py:12` | The path exists. |
| Inline code `src/worker.py::Worker.run` | The symbol exists. Python uses its syntax tree; JSON uses dotted paths; other languages use textual heuristics. |
| `npm run build`, `pnpm run test`, `yarn run build`, `bun run build` | The script exists in `package.json`. |
| `make test`, `make -C web build` | The Make target exists, including targets from local includes. |
| `python scripts/run.py`, `bash run.sh`, `node app.js`, `./run.sh` | The referenced script exists. |
| `python -m package.module` | The local Python module exists and is runnable. Modules are found at the root, under `src/`, or through a relative `PYTHONPATH=` prefix. |
| `mytool build --output file` | A local console command declared in `pyproject.toml` points to an existing module, and its long options exist. |
| Inline code `env:DATABASE_URL` | The variable name occurs in non-Markdown project files. |

Commands are read from inline code and from fenced blocks labeled `sh`, `bash`, `shell`, `zsh`, `console`, `terminal`, or similar. The checker follows `cd` within each block and understands `git clone` installation sequences. It skips placeholders such as `src/<name>.py` and `src/*.py`.

For local Python scripts, modules, and console commands built with `argparse`, doc-anchor checks long options such as `--output`, including `--output=value`, Boolean optional flags, and abbreviations accepted by argparse. It follows local imports to find options and records those CLI files in the lockfile. External modules are skipped. Option checks are also skipped for dynamic parsers, parsers that accept unknown arguments, and CLIs built with other frameworks. Options are compared across all subcommands of the same CLI, so an option that exists only on a different subcommand is not reported.

To reduce false positives, missing bare filenames such as `settings.yaml` are reported only with `--strict`. Inline paths may also match a unique path suffix, such as `client.py` referring to `src/api/client.py`. Markdown links themselves are resolved exactly. External URLs and links outside the selected root are skipped.

By default all Markdown files are checked, plus Cursor `.mdc` files. Changelogs and common dependency, virtual-environment, and build directories are excluded. Local `.env` files are not read; `.env.example` and similar templates are read.

<!-- doc-anchor: on -->

## Directives

Add HTML comments to a document:

~~~markdown
<!-- doc-anchor: track src/storage.py src/worker.py::Worker src/plugins -->

<!-- doc-anchor: env DATABASE_URL REDIS_URL -->

[Historical link](old.md) <!-- doc-anchor: ignore DA001 -->

<!-- doc-anchor: ignore -->
This next line mentions `src/removed.py`.

<!-- doc-anchor: off -->
Everything in this section is ignored.
<!-- doc-anchor: on -->

<!-- doc-anchor: ignore-file -->
~~~

- `track` attaches a document to additional files, symbols, or all indexed files under a directory. These paths are resolved from the repository root first.
- `env` checks environment variable names.
- `ignore` suppresses the current line, or the following line when the comment stands alone. Omit rule codes to suppress every rule.
- `off` and `on` control a region and also accept optional rule codes.
- `ignore-file` skips the entire document.

## Configuration

Create `.doc-anchor.json` in the repository root:

```json
{
  "include": ["README.md", "AGENTS.md", "docs/**"],
  "exclude": ["docs/archive/**"],
  "disable": ["DA002"],
  "ignore_targets": ["generated/**", "coverage/**"],
  "strict": false,
  "fail_on": "error"
}
```

All keys are optional. Unknown keys are treated as errors.

## Commands and options

| Command | Description |
|---|---|
| `doc-anchor check [ROOT]` | Check documents and, if present, the lockfile. |
| `doc-anchor fix [ROOT]` | Preview unambiguous path fixes. Add `--write` to apply them. |
| `doc-anchor lock [ROOT]` | Create an initial lockfile. Refuses to overwrite an existing one without `--force`. |
| `doc-anchor accept [ROOT] --doc PATH` | Approve selected documents. Use `--all` to approve all scanned documents. |
| `doc-anchor baseline [ROOT]` | Save current findings as a baseline. |
| `doc-anchor list [ROOT]` | List documents and their tracked dependencies. |
| `doc-anchor rules` | List diagnostic codes. |

`ROOT` defaults to the current directory.

Common options:

| Option | Description |
|---|---|
| `--doc PATH` | Select a document, directory, or glob relative to ROOT. Repeatable. |
| `--agent-only` | Check only agent instruction and skill files. |
| `--exclude GLOB` | Exclude matching documents. Repeatable. |
| `--strict` | Warn about missing bare filenames in inline code. |
| `--disable CODE` | Disable a diagnostic rule. Repeatable. |
| `--config FILE` | Use another configuration file. |
| `--lock FILE` | Use another lockfile. |

Check-only options:

| Option | Description |
|---|---|
| `-f, --format FORMAT` | `text` (default), `json`, `markdown`, `sarif`, or `prompt`. |
| `-o, --output FILE` | Write the report to a file. |
| `--fail-on error\|warning\|never` | Choose which findings cause a failing exit status. Default: `error`. |
| `--no-lock` | Ignore the lockfile. |
| `--require-lock` | Exit with an error if there is no lockfile. |
| `--baseline FILE` | Use another baseline file. |
| `--no-baseline` | Show all findings, including baselined ones. |

Locking and accepting refuse to proceed when selected documents contain broken-reference errors. `--force` overrides that behavior.

**Exit codes:** `0` means success, `1` means findings reached the failure threshold, and `2` means an input, configuration, or usage error.

## Rules

| Code | Default severity | Meaning |
|---|---|---|
| DA001 | error | Missing local link target |
| DA002 | warning | Missing heading anchor |
| DA003 | error | Missing file or directory |
| DA004 | error | Missing documented command, script, or Make target |
| DA005 | error | Missing code symbol |
| DA006 | error | Invalid source line reference |
| DA007 | error | Environment variable not found |
| DA008 | warning | Letter-case mismatch in a path |
| DA009 | error | Unknown option for a documented Python command |
| DA010 | error | Referenced source changed since approval |
| DA011 | warning | New dependency is absent from the lockfile |
| DA012 | warning | Lockfile entry is no longer used |

## Continuous integration

```yaml
name: Documentation
on: [push, pull_request]
jobs:
  docs:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install "git+https://github.com/camdenbentley/doc-anchor.git"
      - run: doc-anchor check . --format markdown --output report.md
```


## Limitations

- doc-anchor verifies structural references and detects content changes. It cannot determine whether a prose description is semantically correct.
- Only Python symbols are parsed precisely. For other languages, the tool looks for common definitions or identifier occurrences, and may track the whole file.
- The Markdown reader supports common syntax, not every CommonMark or site-generator extension. Heading anchors approximate GitHub's behavior.
- Workspace-wide package-manager commands are skipped. Dynamic Makefiles may cause unknown Make targets to be skipped.
- Files larger than 2 MiB are not read.

## Related projects

Other projects address parts of this problem, including [sunnydachs/doc-drift](https://github.com/sunnydachs/doc-drift), which compares documented Python examples with code, and [mgkvibez/doc-drift](https://github.com/mgkvibez/doc-drift), which checks documented environment variables and CLI flags. doc-anchor is an independent, freshly written implementation combining general reference checks with approval-based change tracking.

See [CHANGELOG.md](CHANGELOG.md) for release history.

## Contributing

Issues and pull requests are welcome. Add tests for behavior changes and keep the project dependency-free and compatible with Python 3.9.

```bash
python3 -m unittest discover -s tests
doc-anchor check .
```

## License

[MIT](LICENSE) © 2026 Camden Bentley
