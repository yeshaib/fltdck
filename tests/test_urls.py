import pytest

from fltdck.urls import normalize_remote


@pytest.mark.parametrize("url", [
    "git@github.com:Owner/Repo.git",
    "git@github.com:owner/repo",
    "https://github.com/owner/repo",
    "https://github.com/owner/repo.git",
    "https://github.com/owner/repo/",
    "https://github.com/Owner/Repo.git/",
    "http://github.com/owner/repo",
    "https://user:token@github.com/owner/repo.git",
    "https://www.github.com/owner/repo",
    "ssh://git@github.com/owner/repo.git",
    "ssh://git@ssh.github.com:443/owner/repo.git",
    "git://github.com/owner/repo.git",
    "  https://github.com/owner/repo.git\n",
    "https://github.com/owner/repo/tree/main",
])
def test_github_variants(url):
    assert normalize_remote(url) == "owner/repo"


def test_dots_in_repo_name_kept():
    assert normalize_remote("git@github.com:owner/my.site.git") == "owner/my.site"
    assert normalize_remote("https://github.com/owner/my.site") == "owner/my.site"


@pytest.mark.parametrize("url", [
    None,
    "",
    "git@gitlab.com:owner/repo.git",
    "https://bitbucket.org/owner/repo",
    "https://github.example.com/owner/repo",
    "/Users/me/local/repo.git",
    "../other-repo",
    "file:///tmp/repo.git",
    "https://github.com/owner",
    "git@github.com:owner",
])
def test_non_github(url):
    assert normalize_remote(url) is None
