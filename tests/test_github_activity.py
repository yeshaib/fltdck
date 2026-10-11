from fltdck.events import EventEngine
from fltdck.github_activity import build_query, parse


def gql(builds=(), reviews=(), mine=()):
    d = {"reviews": {"nodes": list(reviews)}, "mine": {"nodes": list(mine)}}
    for i, (nwo, state, sha) in enumerate(builds):
        d[f"r{i}"] = {"nameWithOwner": nwo, "url": f"https://github.com/{nwo}",
                      "defaultBranchRef": {"name": "main", "target": {
                          "oid": sha, "committedDate": "2026-09-26T00:00:00Z", "messageHeadline": "msg", "url": "u",
                          "statusCheckRollup": None if state is None else {"state": state, "contexts": {"nodes": [
                              {"__typename": "CheckRun", "name": "Build - iOS", "conclusion": state,
                               "status": "COMPLETED", "detailsUrl": "https://ci/1"},
                              {"__typename": "StatusContext", "context": "lint", "state": "SUCCESS", "targetUrl": None}]}}}}}
    return {"data": d}


def pr(url, repo="me/a", **kw):
    return {"number": 1, "title": "Fix", "url": url, "isDraft": False, "createdAt": "", "updatedAt": "",
            "author": {"login": "bob"}, "repository": {"nameWithOwner": repo}, **kw}


def test_query_escapes_names():
    q = build_query(['me/a"b'])
    assert 'name: "a\\"b"' in q and "r0:" in q


def test_parse_builds_and_filters_to_watched():
    act = parse(gql(builds=[("me/a", "FAILURE", "abc"), ("me/b", None, "def")],
                     reviews=[pr("u1"), pr("u2", repo="other/x")]), ["me/a", "me/b"])
    assert act["failing"] == 1 and act["builds"][0]["repo"] == "me/a"
    assert act["builds"][1]["state"] == "NONE"
    assert [c["name"] for c in act["builds"][0]["checks"]] == ["Build - iOS", "lint"]
    assert [p["url"] for p in act["reviews"]] == ["u1"]          # unwatched repo filtered out


def test_events_ci_and_reviews(tmp_path):
    e = EventEngine(tmp_path / "s.json")
    w = ["me/a"]
    assert e.on_github(parse(gql(builds=[("me/a", "SUCCESS", "1")]), w)) == []          # baseline
    out = e.on_github(parse(gql(builds=[("me/a", "FAILURE", "2")], reviews=[pr("u1")]), w))
    assert sorted(x["type"] for x in out) == ["ci.failed", "pr.review_requested"]
    assert "Build - iOS" in next(x for x in out if x["type"] == "ci.failed")["text"]
    assert e.on_github(parse(gql(builds=[("me/a", "FAILURE", "2")], reviews=[pr("u1")]), w)) == []   # no repeats
    again = e.on_github(parse(gql(builds=[("me/a", "FAILURE", "3")]), w))
    assert [x["type"] for x in again] == ["ci.failed"]                                  # new commit still failing
    fixed = e.on_github(parse(gql(builds=[("me/a", "SUCCESS", "4")]), w))
    assert [x["type"] for x in fixed] == ["ci.fixed"]


def test_pr_decision_event_and_restart_persistence(tmp_path):
    w = ["me/a"]
    e = EventEngine(tmp_path / "s.json")
    mine = lambda d: [pr("m1", reviewDecision=d, mergeable="MERGEABLE", commits={"nodes": []})]
    e.on_github(parse(gql(mine=mine("REVIEW_REQUIRED")), w))
    out = e.on_github(parse(gql(mine=mine("APPROVED")), w))
    assert [x["type"] for x in out] == ["pr.reviewed"] and "approved" in out[0]["title"]
    e2 = EventEngine(tmp_path / "s.json")                                              # restart
    assert e2.on_github(parse(gql(mine=mine("APPROVED")), w)) == []


def test_newly_watched_repo_is_baselined(tmp_path):
    e = EventEngine(tmp_path / "s.json")
    e.on_github(parse(gql(builds=[("me/a", "SUCCESS", "1")]), ["me/a"]))
    out = e.on_github(parse(gql(builds=[("me/a", "SUCCESS", "1"), ("me/b", "FAILURE", "9")]), ["me/a", "me/b"]))
    assert out == []
