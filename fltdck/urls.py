"""Normalize git remote URLs to a GitHub `owner/repo` key."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

GITHUB_HOSTS = {"github.com", "www.github.com", "ssh.github.com"}

# scp-like syntax: [user@]host:path  (no scheme, no slash before the colon)
_SCP_RE = re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>.+)$")


def normalize_remote(url: str | None) -> str | None:
    """Return lowercase 'owner/repo' for a github.com remote URL, else None.

    Handles:
      git@github.com:owner/repo.git
      ssh://git@github.com/owner/repo.git, ssh://git@ssh.github.com:443/owner/repo
      https://github.com/owner/repo(.git)(/), https://user:tok@github.com/owner/repo
      git://github.com/owner/repo.git
    """
    if not url:
        return None
    url = url.strip()

    if "://" in url:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        path = parts.path
    else:
        m = _SCP_RE.match(url)
        if not m:
            return None
        host = m.group("host").lower()
        path = m.group("path")

    if host not in GITHUB_HOSTS:
        return None

    segments = [s for s in path.split("/") if s]
    if len(segments) < 2:
        return None
    owner, repo = segments[0], segments[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    return f"{owner}/{repo}".lower()


def repo_key(name_with_owner: str) -> str:
    return name_with_owner.strip().lower()
