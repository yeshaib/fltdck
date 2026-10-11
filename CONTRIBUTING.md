# Contributing

```bash
git clone https://github.com/yeshaib/fltdck && cd fltdck
uv sync
uv run pytest                    # Python tests (run on macOS, Linux and Windows in CI)
uv run fltdck demo               # the dashboard on fictional data: http://127.0.0.1:8799
swift test --package-path mac    # macOS app tests
```

- OS-specific behaviour belongs in `fltdck/osplatform.py`; tests fail if it leaks elsewhere, or if text I/O
  doesn't specify UTF-8.
- Test fixtures come from fictional demo data: `uv run python scripts/make_fixtures.py`. Never commit real
  snapshots, paths or tokens; `uv run python scripts/check_private_data.py` runs in CI.
- Keep the web UI dependency-free (vanilla JS in `fltdck/static/index.html`).

## Versions and releases

The version is `<major>.<minor>.<commit count>`, e.g. `0.1.14`: `[tool.fltdck] version` in `pyproject.toml`
holds `0.1`, and every commit adds one. `python3 scripts/project_version.py` prints the current version.
To release, tag the commit with that version (`git tag v0.1.14 && git push --tags`); the release workflow checks
that the tag matches. Bump `[tool.fltdck] version` (e.g. to `0.2`) for a new minor or major line.
