"""The update of the web UI itself (maa_webui/upgrade.py, DESIGN 13), run as its transient unit would run it, against
real Git repositories (a bare origin with release tags and a checkout), fake systemctl units whose services answer with
the version their checkout has, and a Python that installs nothing: the fast-forward, requirements changed or not, unit
files rewritten from changed templates, and going back when the new version does not start, does not come up, or when
the checkout has changes, commits of its own or a tag of another version."""

from __future__ import annotations

import fcntl
import json
import os
import shlex
import shutil
import sys
import time
import unittest
from unittest import mock

from release_support import UNITS, Project, calls, git, git_environment, stop_fake_services, unit_fakes
from support import TempDirMixin, free_port

from maa_webui import upgrade
from maa_webui.release import PROGRESS_NAME, UPDATE_LOG_NAME
from maa_webui.selfupdate import render_unit


class UpgradeTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        patcher = mock.patch.dict(os.environ, git_environment(self.tmp))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.project = Project(self.tmp).create("0.2.0")
        self.root = self.project.checkout.resolve()
        self.shared = self.tmp / "shared"
        self.shared.mkdir()
        self.lock = self.tmp / "maa.lock"
        # Untracked files the update must leave as they are: settings, an instance, data.
        self.ports = {"main": free_port(), "second": free_port(), "gateway": free_port()}
        (self.root / "local.env").write_text(f"MAA_WEBUI_PORT={self.ports['main']}\n", encoding="utf-8")
        (self.root / "instances" / "second").mkdir(parents=True)
        (self.root / "instances" / "second" / "local.env").write_text(f"MAA_WEBUI_PORT={self.ports['second']}\n", encoding="utf-8")
        (self.root / "gateway.env").write_text(f"MAA_WEBUI_GATEWAY_PORT={self.ports['gateway']}\n", encoding="utf-8")
        (self.root / "data").mkdir()
        (self.root / "data" / "config.json").write_text('{"version": 1}\n', encoding="utf-8")
        self.untracked = {name: (self.root / name).read_bytes() for name in ("local.env", "instances/second/local.env", "gateway.env", "data/config.json")}
        # The installed units, as the install scripts wrote them, and one of another checkout.
        self.units_dir = self.tmp / "units"
        self.units_dir.mkdir()
        for unit in UNITS:
            (self.units_dir / unit).write_text(render_unit((self.root / "systemd" / f"{unit}.template").read_text(encoding="utf-8"), self.root), encoding="utf-8")
            (self.units_dir / unit).chmod(0o644)
        self.state = self.tmp / "units-state.json"
        self.calls = self.tmp / "units.jsonl"
        units = {
            "maa-webui.service": {"active": True, "workdir": str(self.root), "port": self.ports["main"], "kind": "instance", "pid": None},
            "maa-webui@second.service": {"active": True, "workdir": str(self.root), "port": self.ports["second"], "kind": "instance", "pid": None},
            "maa-webui-gateway.service": {"active": True, "workdir": str(self.root), "port": self.ports["gateway"], "kind": "gateway", "pid": None},
            "maa-webui@elsewhere.service": {"active": True, "workdir": str(self.tmp / "another-checkout"), "port": free_port(), "kind": "instance", "pid": None},
            "maa-webui@stopped.service": {"active": False, "workdir": str(self.root), "port": free_port(), "kind": "instance", "pid": None},
        }
        self.state.write_text(json.dumps({"units": units}), encoding="utf-8")
        self.addCleanup(stop_fake_services, self.state)
        _, self.systemctl = unit_fakes(self.tmp / "bin", self.state, self.calls)
        # A Python that runs everything but pip, which it only records (never the real environment's).
        self.pip_log = self.tmp / "pip.jsonl"
        self.python = self.tmp / "bin" / "python"
        self.python.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then\n'
            f'  printf "%s\\n" "$*" >> {shlex.quote(str(self.pip_log))}\n'
            '  if [ -n "$FAKE_PIP_FAIL" ]; then echo "ERROR: no matching distribution" ; exit 1; fi\n'
            "  exit 0\n"
            "fi\n"
            f'exec {shlex.quote(sys.executable)} "$@"\n',
            encoding="utf-8",
        )
        self.python.chmod(0o755)

    def run_upgrade(self, version: str = "0.3.0", wait: float = 20.0) -> int:
        argv = ["--root", str(self.root), "--tag", f"v{version}", "--version", version, "--from-version", "0.2.0", "--shared", str(self.shared), "--lock", str(self.lock), "--systemctl", self.systemctl, "--python", str(self.python), "--unit-dir", str(self.units_dir), "--wait", str(wait)]
        return upgrade.main(argv)

    def progress(self) -> dict:
        return json.loads((self.shared / PROGRESS_NAME).read_text(encoding="utf-8"))

    def steps(self) -> dict[str, str]:
        return {step["name"]: step["state"] for step in self.progress()["steps"]}

    def restarted(self) -> list[list[str]]:
        return [call["argv"][2:] for call in calls(self.calls) if call["argv"][1:2] == ["restart"]]

    def assert_untracked_kept(self) -> None:
        for name, data in self.untracked.items():
            self.assertEqual((self.root / name).read_bytes(), data, name)

    def test_fast_forward_restarts_the_units_of_this_checkout(self) -> None:
        released = self.project.release("0.3.0")
        self.assertEqual(self.run_upgrade(), 0)
        self.assertEqual((self.project.head(), self.project.version()), (released, "0.3.0"))
        progress = self.progress()
        self.assertEqual((progress["status"], progress["reason"], progress["to"]), ("done", None, "0.3.0"))
        self.assertEqual(self.steps(), {"fetch": "done", "verify": "done", "merge": "done", "requirements": "skipped", "check": "done", "units": "skipped", "restart": "done", "wait": "done"})
        # Only the active units of this checkout, all at once; not another checkout's, not a stopped one.
        self.assertEqual(self.restarted(), [["maa-webui.service", "maa-webui@second.service", "maa-webui-gateway.service"]])
        self.assertFalse(self.pip_log.exists())
        self.assert_untracked_kept()
        log = (self.shared / UPDATE_LOG_NAME).read_text(encoding="utf-8")
        self.assertIn("requirements.txt has not changed", log)
        self.assertIn("maa-webui-gateway.service: answers with 0.3.0", log)
        # The lock is free again.
        fd = os.open(self.lock, os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(fd)

    def test_changed_requirements_are_installed(self) -> None:
        self.project.release("0.3.0", files={"requirements.txt": "starlette>=1.10\nhttpx>=0.27\n"})
        self.assertEqual(self.run_upgrade(), 0)
        self.assertEqual(self.steps()["requirements"], "done")
        self.assertEqual(self.pip_log.read_text(encoding="utf-8").splitlines(), ["-m pip install --quiet --disable-pip-version-check -r requirements.txt"])

    def test_changed_templates_rewrite_the_installed_units(self) -> None:
        template = (self.root / "systemd" / "maa-webui.service.template").read_text(encoding="utf-8").replace("TimeoutStopSec=45", "TimeoutStopSec=50")
        self.project.release("0.3.0", files={"systemd/maa-webui.service.template": template})
        before = {unit: (self.units_dir / unit).read_bytes() for unit in UNITS}
        self.assertEqual(self.run_upgrade(), 0)
        self.assertEqual(self.steps()["units"], "done")
        self.assertEqual((self.units_dir / "maa-webui.service").read_text(encoding="utf-8"), render_unit(template, self.root))
        self.assertEqual((self.units_dir / "maa-webui.service").stat().st_mode & 0o777, 0o644)
        for unit in UNITS[1:]:
            self.assertEqual((self.units_dir / unit).read_bytes(), before[unit])
        self.assertIn(["--user", "daemon-reload"], [call["argv"] for call in calls(self.calls)])

    def test_a_new_version_that_does_not_start_goes_back(self) -> None:
        template = (self.root / "systemd" / "maa-webui.service.template").read_text(encoding="utf-8").replace("RestartSec=5", "RestartSec=7")
        self.project.release("0.3.0", files={"maa_webui/__main__.py": "import a_module_that_is_not_there\n", "requirements.txt": "starlette>=2\n", "systemd/maa-webui.service.template": template})
        old_head, old_unit = self.project.head(), (self.units_dir / "maa-webui.service").read_bytes()
        self.assertEqual(self.run_upgrade(), 1)
        progress = self.progress()
        self.assertEqual((progress["status"], progress["rolled_back"], progress["rollback_problems"]), ("failed", True, []))
        self.assertIn("the new version does not start", progress["reason"])
        self.assertIn("ModuleNotFoundError", progress["reason"])
        self.assertEqual((self.project.head(), self.project.version()), (old_head, "0.2.0"))
        # The old requirements once more, since the new ones had been installed; no unit was rewritten or restarted.
        self.assertEqual(len(self.pip_log.read_text(encoding="utf-8").splitlines()), 2)
        self.assertEqual((self.root / "requirements.txt").read_text(encoding="utf-8"), "starlette>=1.10\n")
        self.assertEqual((self.units_dir / "maa-webui.service").read_bytes(), old_unit)
        self.assertEqual(self.restarted(), [])
        self.assertEqual(self.steps()["check"], "failed")
        self.assertEqual(git(self.root, "status", "--porcelain", "--untracked-files=no"), "")
        self.assert_untracked_kept()

    def test_a_service_that_does_not_come_up_goes_back_and_restarts_the_old_code(self) -> None:
        template = (self.root / "systemd" / "maa-webui.service.template").read_text(encoding="utf-8").replace("RestartSec=5", "RestartSec=7")
        self.project.release("0.3.0", files={"maa_webui/NO_START": "", "systemd/maa-webui.service.template": template})
        old_head, old_unit = self.project.head(), (self.units_dir / "maa-webui.service").read_bytes()
        begun = time.monotonic()
        self.assertEqual(self.run_upgrade(wait=90.0), 1)
        self.assertLess(time.monotonic() - begun, 45, "a service that keeps crashing is not waited for to the end")
        progress = self.progress()
        self.assertEqual((progress["status"], progress["rolled_back"], progress["rollback_problems"]), ("failed", True, []))
        self.assertIn("did not start with 0.3.0", progress["reason"])
        self.assertIn("keeps crashing", (self.shared / UPDATE_LOG_NAME).read_text(encoding="utf-8"))
        self.assertEqual((self.project.head(), self.project.version()), (old_head, "0.2.0"))
        self.assertFalse((self.root / "maa_webui" / "NO_START").exists())
        self.assertEqual((self.units_dir / "maa-webui.service").read_bytes(), old_unit)
        self.assertEqual(len(self.restarted()), 2)  # the new code, then the old again, which answers with 0.2.0
        self.assertIn("maa-webui.service: answers with 0.2.0", (self.shared / UPDATE_LOG_NAME).read_text(encoding="utf-8"))
        self.assert_untracked_kept()

    def test_a_service_that_runs_but_does_not_answer_goes_back_after_the_wait(self) -> None:
        self.project.release("0.3.0", files={"maa_webui/NO_ANSWER": ""})
        old_head = self.project.head()
        self.assertEqual(self.run_upgrade(wait=3.0), 1)
        progress = self.progress()
        self.assertEqual((progress["status"], progress["rolled_back"], progress["rollback_problems"]), ("failed", True, []))
        self.assertIn("did not start with 0.3.0", progress["reason"])
        self.assertEqual((self.project.head(), self.project.version()), (old_head, "0.2.0"))

    def test_refusals_change_nothing(self) -> None:
        cases = {
            "dirty": "tracked files have local changes",
            "unreleased": "HEAD has commits that are not in v0.3.0",
            "mismatch": "v0.3.0 says it is version 0.2.9, not 0.3.0",
            "no tag": "cannot fetch v0.3.0 from origin",
        }
        for case, reason in cases.items():
            with self.subTest(case=case):
                self.tearDown_project()
                if case == "mismatch":
                    self.project.release("0.3.0", says="0.2.9")
                elif case == "no tag":
                    self.project.release("0.3.0", push_tag=False)
                else:
                    self.project.release("0.3.0")
                if case == "dirty":
                    (self.root / "requirements.txt").write_text("changed\n", encoding="utf-8")
                if case == "unreleased":
                    (self.root / "mine.txt").write_text("mine\n", encoding="utf-8")
                    git(self.root, "add", "mine.txt")
                    git(self.root, "commit", "--quiet", "-m", "mine")
                head = self.project.head()
                self.assertEqual(self.run_upgrade(), 1)
                progress = self.progress()
                self.assertIn(reason, progress["reason"])
                self.assertFalse(progress["rolled_back"])
                self.assertEqual(self.project.head(), head)
                self.assertEqual(self.restarted(), [])
                self.assertFalse(self.pip_log.exists())

    def tearDown_project(self) -> None:
        """A fresh project for each case of a loop."""
        stop_fake_services(self.state)
        self.calls.unlink(missing_ok=True)
        (self.shared / PROGRESS_NAME).unlink(missing_ok=True)
        if self.project.origin.exists():
            for path in (self.project.origin, self.project.work, self.project.checkout):
                shutil.rmtree(path)
        self.project = Project(self.tmp).create("0.2.0")
        self.root = self.project.checkout.resolve()

    def test_another_instance_holding_the_lock_changes_nothing(self) -> None:
        self.project.release("0.3.0")
        head = self.project.head()
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_SH)  # a run of another instance
        try:
            self.assertEqual(self.run_upgrade(), 1)
        finally:
            os.close(fd)
        self.assertIn("nothing was changed", self.progress()["reason"])
        self.assertEqual(self.project.head(), head)
        self.assertEqual(calls(self.calls), [])

    def test_without_a_running_unit_nothing_changes(self) -> None:
        self.project.release("0.3.0")
        head = self.project.head()
        state = json.loads(self.state.read_text(encoding="utf-8"))
        for unit in state["units"].values():
            if unit["workdir"] == str(self.root):
                unit["active"] = False
        self.state.write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.run_upgrade(), 1)
        self.assertEqual(self.progress()["reason"], "no unit of the web UI of this checkout is running; nothing was changed")
        self.assertEqual(self.project.head(), head)


if __name__ == "__main__":
    unittest.main()
