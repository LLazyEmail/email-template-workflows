# README table-of-contents check

`scripts/check-readme-toc.mjs` compares the README **Table of Contents** with the document's `##` and `###` headings. It is zero-dependency Node.js (Node >= 20) and runs in CI through `.github/workflows/readme-toc-check.yml`.

## Usage

Run from the repo root:

```bash
node scripts/check-readme-toc.mjs            # report-only, always exits 0
node scripts/check-readme-toc.mjs --strict   # exit 1 when problems are found
node scripts/check-readme-toc.mjs path/to/other.md
node --test tests/readme-toc/                # unit tests
```

## What it reports

- TOC entries whose `#anchor` does not match any heading
- `##` / `###` headings (except "Table of Contents" itself) that are missing from the TOC
- TOC entries listed more than once
- TOC entries that are out of document order
- TOC text that differs from the heading text
- Other in-page links (`[text](#anchor)`) that point at no heading

Headings and links inside fenced code blocks are ignored. Anchors are computed with GitHub's rules: lowercase, punctuation removed (so `&` and `/` between spaces leave `--`), spaces turned into hyphens, and repeated headings suffixed `-1`, `-2`, ...

## Report-only by default

Like similar checks in sibling repositories, the check does not fail CI by default. Once the README TOC is complete and stable, the workflow can switch to `--strict` to block new TOC drift.
