## Project rules

- Read `packages/<package>/AGENTS.md` before changing anything in that package.
- You can use `uv run`, `uv sync`, `uv add`, `uv remove` and `uv lock`. `cd`
  into the package directory first; there is no project at the repository root.
- Run the tests you touched from the package directory with
  `uv run --locked pytest -q --tb=short src/<package>/tests/<file>`.
- Run pre-commit from the repository root with
  `uv run --project packages/spectra_inspector --locked pre-commit run --all-files`.
  It fixes some files in place: commit those fixes.
- After changing anything the server returns, regenerate the frontend models
  (see "Repository layout" above) and commit the result.
- If you add a dependency, use `uv add <pkg>` (or `uv add --group test <pkg>`)
  in the package that needs it, commit its `pyproject.toml` and `uv.lock`
  together, and give the reason in the handoff.
- There is no EDAX data in your worktree. Never look for it elsewhere; use the
  fakes and fixtures the existing tests use. If the issue cannot be done without
  real data, report it as blocked.
- Do not start the app, docker or a browser. Where the frontend `AGENTS.md` asks
  for a browser check, cover what you can with tests and list the check, with
  steps, under "Notes for review".
- To check how a package works, read its source under
  `packages/<package>/.venv/`.
