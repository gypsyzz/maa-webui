"""scripts/install.sh, step 2 and 4 only: sourced into bash with ROOT pointing at a temp project; nothing is downloaded or run."""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

from support import REPO_DIR, TempDirMixin

SCRIPT = REPO_DIR / "scripts" / "install.sh"
STEPS = 'source "$1"; ROOT="$2"; find_maa; ensure_local_env; record_maa_path; printf "MAA=%s\\n" "$MAA"'


class InstallScriptTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "project"
        self.root.mkdir()
        shutil.copy(REPO_DIR / "local.env.example", self.root / "local.env.example")
        self.path_bin = self.tmp / "path bin"
        self.path_bin.mkdir()
        self.path_maa = self.make_exe(self.path_bin / "maa")

    @staticmethod
    def make_exe(path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")  # never executed by these steps
        path.chmod(0o755)
        return path

    def steps(self) -> str:
        env = {key: value for key, value in os.environ.items() if not key.startswith("MAA_")}
        env["PATH"] = f"{self.path_bin}:/usr/bin:/bin"
        result = subprocess.run(["bash", "-c", STEPS, "install-test", str(SCRIPT), str(self.root)], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result.stdout

    def local_env(self) -> str:
        return (self.root / "local.env").read_text(encoding="utf-8")

    def setting_lines(self) -> list[str]:
        return [line for line in self.local_env().splitlines() if line.startswith("MAA_WEBUI_MAA_BIN=")]

    def test_maa_on_path_is_pinned_once(self) -> None:
        output = self.steps()
        self.assertIn("Using maa-cli on PATH", output)
        self.assertIn("Created local.env from local.env.example", output)
        escaped = str(self.path_maa).replace(" ", "\\ ")  # printf %q quoting
        self.assertEqual(self.setting_lines(), [f"MAA_WEBUI_MAA_BIN={escaped}"])
        self.assertTrue(self.local_env().startswith((self.root / "local.env.example").read_text(encoding="utf-8")))
        # A rerun takes it from local.env and adds nothing; the value survives sourcing despite the space in the path.
        output = self.steps()
        self.assertIn(f"Using maa-cli from local.env: {self.path_maa}", output)
        self.assertEqual(len(self.setting_lines()), 1)

    def test_existing_setting_is_left_alone(self) -> None:
        (self.root / "local.env").write_text("MAA_WEBUI_PORT=3001\nMAA_WEBUI_MAA_BIN=\n", encoding="utf-8")
        output = self.steps()
        self.assertIn("Using maa-cli on PATH", output)
        self.assertIn("already has a MAA_WEBUI_MAA_BIN line", output)
        self.assertEqual(self.local_env(), "MAA_WEBUI_PORT=3001\nMAA_WEBUI_MAA_BIN=\n")

    def test_bundled_maa_is_not_pinned(self) -> None:
        bundled = self.make_exe(self.root / "data" / "bin" / "maa")
        output = self.steps()
        self.assertIn(f"MAA={bundled}", output)
        self.assertEqual(self.setting_lines(), [])


if __name__ == "__main__":
    unittest.main()
