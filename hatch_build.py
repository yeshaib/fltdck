"""Hatch build hook: stamp the git commit into the package (fltdck/_build.json), so an installed fltdck can say
exactly which build it is. Builds outside a git checkout (e.g. from the PyPI sdist) keep what the sdist carried."""

import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        def git(*args):
            r = subprocess.run(["git", "-C", self.root, *args], capture_output=True, text=True, timeout=10)
            return r.stdout.strip() if r.returncode == 0 else ""

        info = {}
        try:
            commit = git("rev-parse", "HEAD")
            if commit:
                info = {"commit": commit, "commit_date": git("log", "-1", "--format=%cI"),
                        "dirty": bool(git("status", "--porcelain", "--untracked-files=no"))}
        except (OSError, subprocess.SubprocessError):
            pass
        if not info:
            shipped = os.path.join(self.root, "fltdck", "_build.json")
            if os.path.exists(shipped):  # building a wheel from an sdist: keep its stamp
                return
        info["built_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out = os.path.join(tempfile.mkdtemp(prefix="fltdck-build-"), "_build.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(info, f)
        build_data["force_include"][out] = "fltdck/_build.json"
