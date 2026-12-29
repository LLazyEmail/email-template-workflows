# Copilot instructions

Read `AGENTS.md` at the repository root before changing anything. It is the full guide.

Short version:

- This repository is one GitHub composite Action (`action.yml`) backed by shell scripts in `scripts/` and tests in `tests/`. There is no compiled code and no build step.
- `action.yml` is the source of truth for inputs, outputs and defaults. When it changes, update `README.md`, `llms.txt`, `AGENTS.md` and add a `.changelog/` entry in the same commit (do not hand-edit `CHANGELOG.md`).
- **Always add a `.changelog/` fragment** on every PR (or label it `skip-changelog` / `no-changelog`). CI fails without one. See `docs/ai-agent-rules.md` section 6b.
- Run `bash tests/render.test.sh`, `bash tests/detect-package-manager.test.sh`, `node tests/pr-comment.test.js` and `python3 tests/check-action.py` before committing. Keep shell compatible with bash 3.2 and Git Bash.
- Pin every `uses:` to a full commit SHA with a version comment.
- Keep the pull request comment markers stable: the hidden `<!-- render-static-artifacts -->` marker (keyed runs use `<!-- render-static-artifacts:KEY -->`), the legacy `<!-- email-template-workflows -->` markers and the legacy `### Rendered emails` heading. The default v3 heading is `### Rendered files` (`### Rendered <product-name>`).
- Consumers pin `LLazyEmail/email-template-workflows@v3`, never `@main`. v3 defaults to `product-name: files`, `size-limit-kb: 0` and `artifact-name: rendered`.
- Releases are automated from `.changelog/` fragments: merging the release PR triggers `.github/workflows/tag-release.yml`, which creates the tag, publishes the GitHub Release and moves the floating major tag.
- `fixtures/consumer` and `.github/workflows/fixture-render.yml` test the Action with `uses: ./`.
