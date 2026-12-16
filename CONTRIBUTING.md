# Contributing to RepoFlux

Thank you for your interest in contributing to **RepoFlux**!

## Development Principles

- **Lightweight & Termux-first:** Keep runtime dependencies minimal and compatible with Android Termux ARM64 without root access or heavy native compilation.
- **No AI bloat or fake data:** RepoFlux does not generate scripts, captions, hashtags, voiceovers, or synthetic thumbnails, and never fabricates GitHub statistics.
- **Security by default:** Never commit real credentials, never execute discovered repository code, never run `shell=True`, always use parameterized SQL, and never download/execute unverified remote scripts.
- **Honest verification:** Clearly state which platforms you actually tested. Do not claim real Android Termux device testing unless performed.

## Setting Up Locally

```bash
git clone https://github.com/mrdineshpathro/RepoFlux.git
cd RepoFlux
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e ".[dev]"
```

## Running Checks

```bash
ruff check repoflux tests
ruff format --check repoflux tests
pytest -v
bandit -c pyproject.toml -r repoflux
bash -n scripts/*.sh
```

## Submitting a Pull Request

1. Fork the repository and create a descriptive feature branch from `main`.
2. Keep changes focused and modular.
3. Add or update unit/integration tests with mocked external APIs.
4. Update documentation when changing CLI commands, configuration keys, or security behavior.
5. Open a pull request using the repository template and double-check that no `.env`, `.db`, log, or screenshot files are included.
