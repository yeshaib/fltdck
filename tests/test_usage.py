import json
from datetime import datetime, timezone

from fltdck.usage import UsageIndex, extract

NOW = datetime.now(timezone.utc).isoformat()


def line(mid, out=10, text="PRIVATE secret text {\"usage\":{\"input_tokens\":999}}", session="11111111-aaaa",
         cwd="/c/app", model="claude-opus-5"):
    return json.dumps({"type": "assistant", "cwd": cwd, "sessionId": session, "timestamp": NOW,
                       "message": {"id": mid, "model": model, "role": "assistant",
                                   "content": [{"type": "text", "text": text}],
                                   "usage": {"input_tokens": 5, "output_tokens": out, "cache_creation_input_tokens": 100,
                                             "cache_read_input_tokens": 1000,
                                             "server_tool_use": {"web_search_requests": 0}}}})


def test_extract_reads_usage_not_content():
    rec = extract(line("msg_1", out=42))
    assert rec["output"] == 42 and rec["input"] == 5 and rec["cache_write"] == 100 and rec["cache_read"] == 1000
    assert rec["model"] == "claude-opus-5" and rec["cwd"] == "/c/app" and rec["id"] == "msg_1"
    assert "PRIVATE" not in json.dumps(rec)
    assert extract(json.dumps({"type": "user", "message": {"content": "hi"}})) is None


def test_incremental_dedupe_and_no_content_in_index(tmp_path):
    proj = tmp_path / "projects" / "-c-app"
    (proj / "sub").mkdir(parents=True)
    f = proj / "s.jsonl"
    f.write_text("\n".join([line("msg_a"), line("msg_a"), line("msg_b", out=5)]) + "\n")   # msg_a written twice
    (proj / "sub" / "agent.jsonl").write_text(line("msg_c", out=1) + "\n")               # subagent file
    idx = UsageIndex(tmp_path / "projects", tmp_path / "usage.json")
    st = idx.update()
    assert st["messages"] == 3                                                           # a, b, c (a once)
    s = idx.sessions["11111111-aaaa"]
    day = next(iter(s["days"].values()))
    assert day["output"] == 16 and s["messages"] == 3
    assert idx.update()["messages"] == 0                                                 # nothing new
    with f.open("a") as fh:
        fh.write(line("msg_d", out=4) + "\n" + line("msg_e", out=100)[:-10])             # partial last line
    assert idx.update()["messages"] == 1                                                 # partial line waits
    assert "PRIVATE" not in (tmp_path / "usage.json").read_text()
    again = UsageIndex(tmp_path / "projects", tmp_path / "usage.json")                  # reload from disk
    assert again.sessions["11111111-aaaa"]["messages"] == 4


def test_summary_groups_by_repo(tmp_path):
    proj = tmp_path / "projects" / "p"
    proj.mkdir(parents=True)
    (proj / "a.jsonl").write_text(line("msg_1", out=10, session="aaaaaaaa-1", cwd="/c/app") + "\n"
                                  + line("msg_2", out=20, session="bbbbbbbb-2", cwd="/c/other") + "\n")
    idx = UsageIndex(tmp_path / "projects", tmp_path / "u.json")
    idx.update()
    s = idx.summary(lambda cwd: (cwd, cwd.rsplit("/", 1)[-1]), {"aaaaaaaa-1": "Named session"})
    assert s["today"] == 2 * (5 + 100) + 30
    assert [r["label"] for r in s["repos"]] == ["other", "app"]
    assert next(x for x in s["sessions"] if x["session"] == "aaaaaaaa-1")["name"] == "Named session"
    assert len(s["daily"]) == 30
