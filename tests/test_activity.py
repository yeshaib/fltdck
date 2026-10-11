from datetime import datetime, timedelta

from fltdck.activity import build


def iso(days_ago: int) -> str:
    return (datetime.now().astimezone() - timedelta(days=days_ago)).replace(hour=12).isoformat()


def row(key, paths=()):
    return {"key": key, "clones": [{"path": p} for p in paths]}


def test_dedupes_by_sha_across_github_and_local():
    rows = [row("me/a", ["/c/a"])]
    gh = {"me/a": [("s1", iso(0)), ("s2", iso(1))]}
    local = {"/c/a": [("s1", iso(0)), ("s3", iso(0))]}  # s1 pushed, s3 unpushed
    a = build(rows, gh, local)
    assert a["today"] == 2 and a["week"] == 3
    assert [(r["key"], r["d7"], r["d30"]) for r in a["repos"]] == [("me/a", 3, 3)]


def test_fork_and_parent_share_commits_count_once():
    rows = [row("me/lib"), row("org/lib")]
    gh = {"me/lib": [("x", iso(2))], "org/lib": [("x", iso(2))]}
    assert build(rows, gh, {})["week"] == 1


def test_streak_allows_empty_today():
    rows = [row("me/a")]
    gh = {"me/a": [("a", iso(1)), ("b", iso(2)), ("c", iso(3)), ("d", iso(5))]}
    assert build(rows, gh, {})["streak"] == 3
    gh["me/a"].append(("e", iso(0)))
    assert build(rows, gh, {})["streak"] == 4


def test_series_shape_and_github_unavailable():
    a = build([row("local:/x", ["/x"])], None, {"/x": [("z", iso(40))]}, days=91)
    assert len(a["days"]) == 91 and sum(d["n"] for d in a["days"]) == 1
    assert a["month"] == 0 and a["sources"]["github"] is False
