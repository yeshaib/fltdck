from fltdck.join import CLONED, LOCAL_ONLY, NOT_CLONED, build_rows, summarize


def gh(nwo, **kw):
    return {"nameWithOwner": nwo, "isArchived": False, "isFork": False, "isPrivate": False, **kw}


def loc(path, keys=(), remotes=None, dirty=0, behind=None):
    return {
        "path": path, "name": path.rsplit("/", 1)[-1], "github_keys": list(keys),
        "remotes": remotes if remotes is not None else {f"r{i}": k for i, k in enumerate(keys)},
        "dirty": dirty, "behind": behind, "ahead": None,
    }


def by_key(rows):
    return {r["key"]: r for r in rows}


def test_buckets():
    rows = by_key(build_rows(
        [gh("Me/Alpha"), gh("Me/Beta"), gh("Org/Gamma")],
        [
            loc("/c/alpha", ["me/alpha"]),
            loc("/c/scratch", [], remotes={}),
            loc("/c/gl", [], remotes={"origin": "git@gitlab.com:x/y.git"}),
        ],
    ))
    assert rows["me/alpha"]["bucket"] == CLONED
    assert rows["me/beta"]["bucket"] == NOT_CLONED
    assert rows["org/gamma"]["bucket"] == NOT_CLONED
    assert rows["local:/c/scratch"]["bucket"] == LOCAL_ONLY
    assert rows["local:/c/scratch"]["note"] == "No remote"
    assert rows["local:/c/gl"]["note"] == "Remote is not on GitHub"


def test_case_insensitive_match():
    rows = by_key(build_rows([gh("MyUser/MyRepo")], [loc("/c/x", ["myuser/myrepo"])]))
    assert rows["myuser/myrepo"]["bucket"] == CLONED


def test_multiple_clones_grouped():
    rows = by_key(build_rows([gh("me/a")], [loc("/c/a2", ["me/a"]), loc("/c/a1", ["me/a"])]))
    assert [c["path"] for c in rows["me/a"]["clones"]] == ["/c/a1", "/c/a2"]
    assert not any(k.startswith("local:") for k in rows)


def test_lost_access_is_local_only():
    rows = by_key(build_rows([gh("me/a")], [loc("/c/old", ["formerco/secret"])]))
    r = rows["local:/c/old"]
    assert r["bucket"] == LOCAL_ONLY
    assert r["owner"] == "formerco" and r["name"] == "secret"
    assert "not in your repo list" in r["note"]


def test_origin_precedence_no_double_count():
    # A fork clone with origin=my fork and upstream=original, both in my list:
    # counts only under origin (first key), not both.
    rows = by_key(build_rows(
        [gh("me/lib", isFork=True), gh("org/lib")],
        [loc("/c/lib", ["me/lib", "org/lib"])],
    ))
    assert rows["me/lib"]["bucket"] == CLONED
    assert rows["org/lib"]["bucket"] == NOT_CLONED


def test_falls_back_to_non_origin_remote():
    rows = by_key(build_rows([gh("org/lib")], [loc("/c/lib", ["someone/lib", "org/lib"])]))
    assert rows["org/lib"]["bucket"] == CLONED


def test_summary():
    rows = build_rows(
        [gh("me/a"), gh("me/b")],
        [loc("/c/a", ["me/a"], dirty=3, behind=2), loc("/c/n", [], remotes={})],
    )
    s = summarize(rows)
    assert s == {"github_total": 2, "cloned": 1, "not_cloned": 1, "local_only": 1,
                 "local_total": 2, "dirty": 1, "behind": 1, "ahead": 0}
