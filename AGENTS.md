# Project agent memory

Project-intrinsic knowledge that should travel with the code: build, test, release, architecture, and sharp edges. Add here only a rule an agent needs across the project; a detail of one function, file or feature goes in its docstring or a code comment.

## Build, test, release

- CI (`.github/workflows/ci.yml`) runs `lint` (ruff + mypy), `test` (Python 3.11-3.14 matrix), `tests` (the one check that stands for the whole matrix in `main`'s rule set), `build` (`uv build` + `twine check`). Ruff, mypy and twine are deliberately not dev dependencies - `uv sync` won't install them; CI runs each ephemerally via `uv run --with <tool> <tool> ...`. Do the same locally.
- `lint` runs `ruff check` and `mypy` on `teslemetry_stream/` only. `tests/` is not linted and already has ruff errors, and `ruff format` is not enforced (the package is not format-clean). Run `ruff check` on the package plus the test files you touched; do not reformat untouched code.
- `tests/` files are plain scripts (`if __name__ == "__main__"`), not pytest-based: many `test_*` functions take a `results` argument, so pytest errors on them. Run each directly: `uv run python tests/test_config_events.py`.
- Merging a version-bump PR publishes it. The PR changes `version` in `pyproject.toml` and in the `teslemetry-stream` entry of `uv.lock` - nothing else (there is no changelog). When `main` holds a version with no `vX.Y.Z` tag, `.github/workflows/release.yml` runs lint, the full test matrix and the build, publishes to PyPI by trusted-publishing OIDC, then creates the tag and the GitHub release. The `pypi` environment has no required reviewers: the merge is the publish approval. Never push a version tag by hand; a tagged version is never published.
  - If that run fails before anything reaches PyPI, re-run its failed jobs, or fix the cause on `main`: the next push releases the version. With nothing to push, start a run by hand: `gh workflow run release.yml --ref main`.
  - If the version is on PyPI with no tag and `main` is still at the commit that run used, finish it with `gh workflow run release.yml --ref main -f published_commit=<full sha>`: it skips the files PyPI has. Never name a commit PyPI's files were not built from: it would be tagged but never published.
  - If `main` has moved on, check that PyPI has both the wheel and the sdist. If so, download both and run `gh release create vX.Y.Z <wheel> <sdist> --target <commit> --generate-notes` with the commit that run used; if not, bump to a new patch version.
  - The workflow's actions, uv, setuptools and twine are exact versions, updated by hand: each action by full commit SHA with its version in a comment, uv and twine in `release.yml`, setuptools in `[tool.uv]` in `pyproject.toml` (re-run `uv lock` after changing it). Pin `pypa/gh-action-pypi-publish` only to a commit that has a `ghcr.io/pypa/gh-action-pypi-publish:<sha>` image - the action pulls its container by that ref.
  - The workflow **must stay a top-level workflow**, never a `workflow_call` reusable one: PyPI's trusted publisher is bound to the `release.yml` + `pypi` environment identity, and a reusable workflow signs PEP 740 attestations under the *caller's* identity, which that publisher rejects.

## Fields (`const.py`, `vehicle.py`)

- **Adding a streamable field**: give it a `Signal` entry in `const.py` in alphabetical order by constant name, but *append* its `listen_<Field>` method to the **end** of `TeslemetryStreamVehicle` in `vehicle.py` - that method order is chronological-by-addition, not sorted. Pick `make_int`/`make_float`/`make_bool`/`make_dict` by matching the closest existing field of the same shape; there is no per-field firmware-version metadata anywhere in the library, so omit it.

## Stream stand-ins and examples

- `TeslemetryStream` has no `__aenter__`/`__aexit__` - do not write `async with TeslemetryStream(...)` in the README or examples.
- Any stream stand-in (test doubles included) must implement `async_add_listener(callback, filters, internal=False)` and `async_add_connection_listener(callback)`.

## Maintaining this file

Keep this file for knowledge useful to almost every future agent session in this project.
Do not repeat what the codebase already shows; point to the authoritative file or command instead.
Prefer rewriting or pruning existing entries over appending new ones.
When updating this file, preserve this bar for all agents and keep entries concise.
