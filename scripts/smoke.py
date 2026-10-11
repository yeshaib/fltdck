"""Start `fltdck demo` and check the live endpoints. Works on macOS, Linux and Windows (used in CI).

    uv run python scripts/smoke.py
"""
import json
import subprocess
import sys
import time
import urllib.request

PORT = 8799
BASE = f"http://127.0.0.1:{PORT}"
CHECKS = {
    "/": lambda b: b"fltdck" in b,
    "/api/status": lambda b: json.loads(b)["server"]["version"],
    "/api/snapshot": lambda b: len(json.loads(b)["snapshot"]["rows"]) > 5,
    "/api/claude": lambda b: json.loads(b)["available"] is False,        # demo disables Claude reading
    "/api/events?after=0": lambda b: "last_seq" in json.loads(b),
    "/api/digest": lambda b: "need attention" in json.loads(b)["text"],
    "/api/github/activity": lambda b: "watched" in json.loads(b),
    "/api/federation": lambda b: "machines" in json.loads(b),
    "/api/integrations": lambda b: "event_types" in json.loads(b),
}


def get(path: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(BASE + path, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main() -> int:
    proc = subprocess.Popen([sys.executable, "-m", "fltdck", "demo", "--port", str(PORT)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            try:
                if get("/api/status")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            print("server never came up:\n" + proc.stdout.read1(20000).decode(errors="replace") if proc.stdout else "")
            return 1
        failed = 0
        for path, ok in CHECKS.items():
            code, body = get(path)
            good = code == 200 and bool(ok(body))
            failed += not good
            print(f"{'PASS' if good else 'FAIL'}  {path}  ({code})")
        return 1 if failed else 0
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
