"""Fail if anything personal or secret is about to be published.

Checks every file git would commit (tracked + untracked, minus .gitignore) for:
- private files: .cache/, config.yaml (only config.example.yaml belongs in the repo), *.log
- this machine's hostname, the current user's login and home path
- token shapes: GitHub (ghp_/gho_/github_pat_), Anthropic (sk-ant-), Telegram bot tokens, private keys
Run: uv run python scripts/check_private_data.py   (CI runs it too)
"""
import getpass
import re
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SELF = Path(__file__).resolve()

TOKEN_PATTERNS = {
    "GitHub token": r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{40,}",
    "Anthropic key": r"\bsk-ant-[A-Za-z0-9_-]{20,}",
    "Telegram bot token": r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b",
    "private key": r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----",
}
PRIVATE_FILES = [r"^\.cache/", r"(^|/)config\.yaml$", r"\.log$", r"(^|/)telegram\.json$", r"(^|/)peers\.json$"]


def files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return [f for f in out.splitlines() if f]


def personal_strings() -> dict[str, str]:
    found = {}
    host = socket.gethostname().split(".")[0]
    if len(host) >= 4 and host.lower() not in ("localhost", "runner"):
        found["hostname"] = host
    try:
        import subprocess as sp
        local = sp.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True).stdout.strip()
        if len(local) >= 4:
            found["bonjour name"] = local
    except OSError:
        pass
    user = getpass.getuser()
    if len(user) >= 4 and user not in ("runner", "root", "alex"):
        found["username"] = user
        found["home path"] = str(Path.home())
    return found


def main() -> int:
    problems = []
    personal = personal_strings()
    for f in files():
        if any(re.search(p, f) for p in PRIVATE_FILES):
            problems.append(f"{f}: private file must not be committed")
            continue
        path = ROOT / f
        if path.resolve() == SELF or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for label, pat in TOKEN_PATTERNS.items():
            if re.search(pat, text):
                problems.append(f"{f}: looks like a {label}")
        low = text.lower()
        # The repo owner's login legitimately appears in GitHub URLs (github.com/<owner>/fltdck).
        low = re.sub(r"(github\.com/|[\w.-]+\.github\.io)[\w.-]+", "", low)
        low = re.sub(r"[\w.-]+/fltdck\b", "", low)   # and in the repo slug (<owner>/fltdck), e.g. for the GitHub API
        for label, value in personal.items():
            if value.lower() in low:
                problems.append(f"{f}: contains this machine's {label} ({value})")
    if problems:
        print("Private data check FAILED:\n  " + "\n  ".join(problems))
        return 1
    print(f"Private data check passed ({len(files())} files).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
