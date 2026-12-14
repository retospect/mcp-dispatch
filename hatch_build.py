"""Build the rule catalogue only in an isolated wheel staging area."""

import runpy
from pathlib import Path
from tempfile import TemporaryDirectory

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CatalogueHook(BuildHookInterface):
    def initialize(self, version, build_data):
        root = Path(self.root)
        standard = root / "src/mcp_dispatch/standard"
        generator = runpy.run_path(str(standard / "_catalogue.py"))
        files = {
            p.relative_to(root).as_posix(): p.read_bytes()
            for p in standard.glob("*.py")
        }
        data = generator["build"](files, self.metadata.version)
        self.scratch = TemporaryDirectory(prefix="dispatch-rules-")
        path = Path(self.scratch.name) / "rules.json"
        path.write_bytes(data)
        build_data["force_include"][str(path)] = generator["RESOURCE"]

    def finalize(self, version, build_data, artifact_path):
        self.scratch.cleanup()
