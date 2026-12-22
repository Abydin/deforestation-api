# Contributing

Bug reports, ground-truth checks and pull requests are welcome.

## Ground rules

- Keep the project global. Do not narrow it to one crop or country.
- Do not add data layers without checking the licence. Record what you read in `DATA-LICENCES.md`.
- No secrets in commits. `.env` stays local.
- Licence grant. By sending a pull request you license your contribution under AGPL-3.0-only, the same as the rest of the code, and you also grant the maintainer the right to use it under other terms. You confirm you have the right to do both. Until this grant is in force for a contribution, outside code is declined or rewritten by the maintainer.

## How to contribute

1. Open an issue first for anything larger than a small fix, so we agree on the approach.
2. Fork the repository and branch from `main`.
   Running your own copy rather than contributing? See [Fork and run your own](README.md#fork-and-run-your-own).
3. Set up: `python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt`.
4. Make the change. Add or update a test for new behaviour.
5. Run `python -m pytest`. It must pass.
6. Open a pull request against `main` and fill in the template. Keep it to one change.

## How changes land

- `main` is protected. Nothing is pushed to it directly by contributors: every change goes through a pull request.
- A pull request needs both CI checks to pass (`test`: the unit tests; `smoke`: one real check against the live satellite data) and an approving review from the maintainer.
- Merging to `main` deploys the public instance automatically once its CI checks pass, so keep changes small and tested.
- Review is by one volunteer in spare time. A reply may take days. Small, focused pull requests are merged faster.

## Releasing the engine

The engine (`deforestation_engine`) ships as a wheel attached to a GitHub Release. Maintainers only:

1. Bump `__version__` in `deforestation_engine/__init__.py` and merge it to `main`.
2. Tag the merge commit `engine-vX.Y.Z` (the same version) and push the tag.
3. `.github/workflows/release-engine.yml` runs. It fails if the tag and `__version__` differ, builds the wheel, writes `<wheel>.sha256` (also shown in the job summary), checks the wheel installs and imports in a fresh venv, then creates the release with the wheel and checksum attached. The release notes carry the sha256 and the install line.

The wheel holds the Python package and its two JSON index files only, not `web/`. A downstream project pins it by URL and hash in its requirements file, `deforestation-engine @ <release asset URL> --hash=sha256:<sha256>`, and installs with `pip install --require-hashes -r requirements.txt` (every dependency in that file needs a hash too).

## Style

- Match the code around your change. Plain, readable Python, no new dependency without a reason in the pull request.
- Write commit messages and docs in plain language.

## Conduct

Be respectful and constructive. Harassment or abuse gets you blocked.

## Security issues

See [SECURITY.md](SECURITY.md). Do not file them as public issues.
