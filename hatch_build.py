"""Capture the source revision once and carry it into built distributions."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

BUILD_RECORD = "hit_social_build.json"


def git_build(root):
    env = os.environ.copy()
    for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        env.pop(variable, None)

    def git(*args):
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    try:
        # An exported copy can sit under another checkout without belonging to it.
        git("ls-files", "--error-unmatch", "--", "pyproject.toml", "src/hit/__init__.py")
        commit = git("rev-parse", "--verify", "HEAD^{commit}")
        dirty = bool(git("status", "--porcelain=v1", "--untracked-files=normal", "--", "."))
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}
    return {"commit": commit, "dirty": dirty}


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        self.build_temp = None
        if version == "editable":
            return

        root = Path(self.root)
        record = root / BUILD_RECORD
        if not record.is_file():
            self.build_temp = TemporaryDirectory(prefix="hit-build-")
            record = Path(self.build_temp.name) / BUILD_RECORD
            record.write_text(json.dumps(git_build(root)) + "\n", encoding="utf-8")

        if self.target_name == "sdist":
            build_data["force_include"][str(record)] = BUILD_RECORD
        else:
            build_data["extra_metadata"][str(record)] = BUILD_RECORD

    def finalize(self, version, build_data, artifact_path):
        if self.build_temp is not None:
            self.build_temp.cleanup()
