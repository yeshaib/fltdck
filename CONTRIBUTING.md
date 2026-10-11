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
