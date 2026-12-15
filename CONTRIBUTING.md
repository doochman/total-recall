# Contributing to Total Recall

Thanks for your interest — Total Recall is a small project with an ambitious surface, and outside contributions have an outsized effect.

## TL;DR

1. **File an issue first** for anything larger than a typo. We'll tell you fast if it fits.
2. **Fork, branch, PR** against `main`. Keep PRs focused and under ~400 lines when possible.
3. **All tests pass, ruff is clean, mypy is clean.** CI enforces this.
4. **Sign off each commit** (`git commit -s`): the Developer Certificate of Origin, [DCO.md](DCO.md). A check says which commit is missing it.
5. **Be kind.** See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

---

## Setup

```bash
git clone https://github.com/doochman/total-recall.git
cd total-recall
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q                # 231 tests, ~15 s
ruff check src/ tests/ tools/ benchmarks/
```

Optional extras:

```bash
pip install -e ".[dev,neural]"   # + sentence-transformers (slower first run, downloads model)
pip install -e ".[dev,hive]"     # + fastapi/uvicorn for team-mode work
pip install -e ".[dev,all]"      # everything
```

---

## What we're looking for

**High-value contributions:**

- Bug fixes with a failing test
- Performance improvements with a before/after benchmark (`benchmarks/bench.py` is the reference)
- New `Embedder` / `Index` / `Codec` / `Scorer` implementations behind a new optional extra
- MCP client integration guides (Cursor, Cline, Continue, Zed, etc.)
- Documentation improvements — especially real-world usage examples

**Please open an issue before starting on:**

- New public API surface (adding a method to `MemoryStore`, adding a new MCP tool)
- Anything that touches the five core interfaces in `src/total_recall/interfaces/`
- New heavyweight dependencies (we're proud of our two-dep core)
- Anything that changes on-disk schema without a migration

**We generally don't accept:**

- Whitespace-only or auto-formatter reshuffles
- Renaming things for taste
- Adding a new async framework, new logger, new config library
- Adding features gated by an env var "just in case" — YAGNI wins
- "Refactors" without a specific defect or performance win

---

## PR checklist

Before you open a PR:

- [ ] Ran `pytest -q` — all 231+ tests pass
- [ ] Ran `ruff check src/ tests/ tools/ benchmarks/`: clean
- [ ] Ran `mypy src/total_recall/` — clean on files you touched
- [ ] Added tests for new behaviour (aim: cover the happy path *and* one failure mode)
- [ ] Updated `CHANGELOG.md` under `## Unreleased`
- [ ] Updated docs in `docs/` if you changed a CLI command, an MCP tool, or the pipeline shape
- [ ] Kept the PR under ~400 lines of net change (split larger work)
- [ ] Every commit is signed off (`git commit -s`, see DCO.md)

---

## Developer Certificate of Origin (DCO)

Total Recall is licensed under Apache 2.0, and contributions come in under the same license. Instead of a contributor
agreement there is the Developer Certificate of Origin: by adding `Signed-off-by: Your Name <email>` to each commit
(`git commit -s` does it), you certify that you wrote the change or otherwise have the right to submit it under the
project's license. You keep your copyright. The full text is in [DCO.md](DCO.md); `.github/workflows/dco.yml` checks it on
every pull request.

---

## Coding conventions

- **Python 3.10+** — use modern typing (`list[int]`, `X | None`, `from __future__ import annotations`)
- **No `Any` in public APIs.** In internals, only where it's genuinely unavoidable.
- **No third-party package in `total_recall`'s public API.** Users import from `total_recall`, never from a dependency of ours (see [ARCHITECTURE.md]).
- **Interfaces are `Protocol`s**, not ABCs. Duck-typed by design.
- **Docstrings** on public functions, one-liner is fine.
- **Imports**: stdlib → third-party → local, alphabetised, no `*` imports.
- **File size**: prefer many small files over one giant one. If a file crosses ~500 lines, ask whether it should split.

---

## Test conventions

- One test file per source module: `tests/test_<module>.py`
- Prefer plain `assert` over `unittest.assertX`
- Use tmp paths (`tmp_path` fixture) — never write to `~/.total_recall.db` in tests
- Slow tests get `@pytest.mark.slow` and are skipped in normal runs
- If you fix a bug: add the regression test in the same PR

---

## Documentation

- User-facing docs live in `docs/`
- API reference is generated from docstrings — write them
- MCP tool docs live in `docs/api/mcp-tools.md` and follow a strict template (name → args → returns → example)
- If your PR changes user-visible behaviour, docs update is part of the PR, not a follow-up

---

## Release process

Maintainers only. Documented in `docs/RELEASING.md`.

---

## Reporting security issues

**Do not open a public issue.** Report it privately: [Report a vulnerability](https://github.com/doochman/total-recall/security/advisories/new). See [SECURITY.md](SECURITY.md).

---

## Getting help

- **Questions**: GitHub Discussions
- **Bugs**: GitHub Issues
- **Chat**: Discord (link in README)

Welcome aboard.
