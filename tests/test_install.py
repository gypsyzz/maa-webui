"""scripts/install.sh, steps 2, 4 and 5 only: sourced into bash with ROOT pointing at a temp project; nothing is downloaded or run."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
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

    def test_only_on_linux(self) -> None:
        uname = self.path_bin / "uname"
        uname.write_text("#!/bin/sh\necho Darwin\n", encoding="utf-8")
        uname.chmod(0o755)
        root = self.tmp / "other"
        (root / "scripts").mkdir(parents=True)
        for name in ("install.sh", "common.sh"):
            shutil.copy(REPO_DIR / "scripts" / name, root / "scripts" / name)
        for args in ((), ("--yes", "--no-service"), ("--setup",), ("--check",)):
            with self.subTest(args=args):
                result = subprocess.run(["bash", str(root / "scripts" / "install.sh"), *args], env={"PATH": f"{self.path_bin}:/usr/bin:/bin", "HOME": str(self.tmp)}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 1)
                self.assertIn("error: maa-webui runs on Linux only, and this is Darwin.", result.stderr)
                self.assertEqual(sorted(path.name for path in root.iterdir()), ["scripts"])  # nothing was made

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

    def build(self, cc: str) -> subprocess.CompletedProcess[str]:
        # The project's package and hook source, through links; the build lands in the temp project's data/.
        for name in ("maa_webui", "native"):
            link = self.root / name
            if not link.exists():
                link.symlink_to(REPO_DIR / name)
        env = {key: value for key, value in os.environ.items() if not key.startswith("MAA_")}
        env["CC"] = cc
        script = 'source "$1"; ROOT="$2"; PYTHON="$3"; build_hook'
        return subprocess.run(["bash", "-c", script, "install-test", str(SCRIPT), str(self.root), sys.executable], env=env, capture_output=True, text=True, timeout=120)

    def test_hook_without_a_compiler_is_not_an_error(self) -> None:
        result = self.build(str(self.tmp / "no-such-cc"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No C compiler", result.stdout)
        self.assertFalse((self.root / "data" / "lib" / "synthesis_count.so").exists())

    def test_hook_build_failure_is_not_an_error(self) -> None:
        result = self.build("false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("was not built", result.stdout)

    @unittest.skipUnless(shutil.which("cc"), "no C compiler")
    def test_hook_is_built(self) -> None:
        result = self.build("cc")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Built the 合成数量 hook", result.stdout)
        self.assertTrue((self.root / "data" / "lib" / "synthesis_count.so").stat().st_size > 0)

    def test_bundled_maa_is_not_pinned(self) -> None:
        bundled = self.make_exe(self.root / "data" / "bin" / "maa")
        output = self.steps()
        self.assertIn(f"MAA={bundled}", output)
        self.assertEqual(self.setting_lines(), [])


if __name__ == "__main__":
    unittest.main()
