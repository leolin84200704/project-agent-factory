#!/usr/bin/env python3
"""Subprocess unit tests for framework/scripts/install-launchd.sh."""

from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import tempfile
import unittest

FACTORY_ROOT = Path(__file__).resolve().parents[3]
INSTALL_SH = FACTORY_ROOT / "framework" / "scripts" / "install-launchd.sh"
PAF_BIN = FACTORY_ROOT / "bin" / "paf"


def _make_fake_launchctl(
    bin_dir: Path,
    log_path: Path,
    *,
    fail_bootstrap: bool = False,
    fail_first_print: bool = False,
    fail_all_verify: bool = False,
) -> Path:
    script = bin_dir / "launchctl"
    body = (
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(log_path)!r})\n"
        "entries = json.loads(log.read_text(encoding='utf-8')) if log.exists() else []\n"
        "entries.append(sys.argv[1:])\n"
        "log.write_text(json.dumps(entries), encoding='utf-8')\n"
        "cmd = sys.argv[1] if len(sys.argv) > 1 else ''\n"
        f"if {fail_bootstrap!r} and cmd == 'bootstrap':\n"
        "    sys.exit(1)\n"
        f"if {fail_all_verify!r} and cmd in ('print', 'list'):\n"
        "    sys.exit(1)\n"
        f"if {fail_first_print!r} and cmd == 'print':\n"
        "    prior_prints = sum(1 for e in entries[:-1] if e and e[0] == 'print')\n"
        "    if prior_prints == 0:\n"
        "        sys.exit(113)\n"
        "sys.exit(0)\n"
    )
    script.write_text(body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


class TestInstallLaunchd(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="paf-install-launchd-test-")
        self.tmp = Path(self._tmp.name)
        self.fake_home = self.tmp / "home"
        self.fake_home.mkdir()
        self.agent_dir = self.tmp / "demo-agent"
        self.agent_dir.mkdir()
        self.fake_bin = self.tmp / "bin"
        self.fake_bin.mkdir()
        self.log_path = self.tmp / "launchctl-calls.json"
        _make_fake_launchctl(self.fake_bin, self.log_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _env(self, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env["HOME"] = str(self.fake_home)
        env["PATH"] = f"{self.fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
        env["PAF_FACTORY_ROOT"] = str(FACTORY_ROOT)
        env.update(extra)
        return env

    def _run(self, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash", str(INSTALL_SH), *args],
            env=self._env(**(extra_env or {})),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_dry_run_outputs_only_dream_plist_without_side_effects(self) -> None:
        proc = self._run(
            "--agent-dir",
            str(self.agent_dir),
            "--dry-run",
            extra_env={"DREAM_HOUR": "21", "DREAM_MINUTE": "45"},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        parsed = plistlib.loads(proc.stdout.encode("utf-8"))
        self.assertEqual(parsed["Label"], "com.demo-agent.dream")
        self.assertEqual(Path(parsed["ProgramArguments"][1]).resolve(), PAF_BIN.resolve())
        self.assertEqual(parsed["ProgramArguments"][2:4], ["dream", "--dir"])
        self.assertEqual(Path(parsed["ProgramArguments"][4]).resolve(), self.agent_dir.resolve())
        self.assertEqual(parsed["StartCalendarInterval"], {"Hour": 21, "Minute": 45})
        self.assertFalse((self.fake_home / "Library" / "LaunchAgents").exists())
        self.assertFalse((self.agent_dir / "logs").exists())
        self.assertFalse(self.log_path.exists())

    def test_install_generates_only_dream_plist_and_uses_modern_launchctl(self) -> None:
        proc = self._run(
            "--agent-dir",
            str(self.agent_dir),
            extra_env={"DREAM_HOUR": "07", "DREAM_MINUTE": "05"},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        launch_dir = self.fake_home / "Library" / "LaunchAgents"
        plists = sorted(p.name for p in launch_dir.glob("*.plist"))
        self.assertEqual(plists, ["com.demo-agent.dream.plist"])

        parsed = plistlib.loads((launch_dir / "com.demo-agent.dream.plist").read_bytes())
        self.assertEqual(parsed["Label"], "com.demo-agent.dream")
        self.assertEqual(parsed["StartCalendarInterval"], {"Hour": 7, "Minute": 5})
        self.assertEqual(parsed["ProgramArguments"][2:4], ["dream", "--dir"])
        self.assertEqual(Path(parsed["ProgramArguments"][1]).resolve(), PAF_BIN.resolve())

        uid = os.getuid()
        domain = f"gui/{uid}"
        calls = json.loads(self.log_path.read_text(encoding="utf-8"))
        self.assertEqual(calls[0], ["bootout", f"{domain}/com.demo-agent.dream"])
        self.assertEqual(calls[1], ["enable", f"{domain}/com.demo-agent.dream"])
        self.assertEqual(calls[2][0:2], ["bootstrap", domain])
        self.assertEqual(calls[3], ["print", f"{domain}/com.demo-agent.dream"])
        self.assertFalse(any(c and c[0] == "load" for c in calls))

    def test_install_falls_back_to_legacy_load_when_bootstrap_fails(self) -> None:
        _make_fake_launchctl(self.fake_bin, self.log_path, fail_bootstrap=True)
        proc = self._run("--agent-dir", str(self.agent_dir))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        calls = json.loads(self.log_path.read_text(encoding="utf-8"))
        verbs = [c[0] for c in calls]
        self.assertIn("bootstrap", verbs)
        self.assertIn("load", verbs)
        self.assertIn("print", verbs)

    def test_install_falls_back_when_bootstrap_succeeds_but_print_fails(self) -> None:
        _make_fake_launchctl(self.fake_bin, self.log_path, fail_first_print=True)
        proc = self._run("--agent-dir", str(self.agent_dir))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        calls = json.loads(self.log_path.read_text(encoding="utf-8"))
        verbs = [c[0] for c in calls]
        self.assertEqual(verbs, ["bootout", "enable", "bootstrap", "print", "unload", "load", "print"])

    def test_install_fails_loud_when_post_load_verification_fails(self) -> None:
        _make_fake_launchctl(self.fake_bin, self.log_path, fail_all_verify=True)
        proc = self._run("--agent-dir", str(self.agent_dir))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("failed to verify launchd registration", proc.stderr)

    def test_stale_weekly_plist_pruned_only_when_target_missing_or_forced(self) -> None:
        launch_dir = self.fake_home / "Library" / "LaunchAgents"
        launch_dir.mkdir(parents=True)
        weekly_plist = launch_dir / "com.demo-agent.weekly.plist"
        weekly_xml = (
            "<plist version=\"1.0\"><dict><key>Label</key><string>com.demo-agent.weekly</string>"
            "<key>ProgramArguments</key><array>"
            f"<string>{self.agent_dir}/scripts/weekly-routine.sh</string>"
            "</array></dict></plist>\n"
        )

        weekly_plist.write_text(weekly_xml, encoding="utf-8")
        proc_auto = self._run("--agent-dir", str(self.agent_dir))
        self.assertEqual(proc_auto.returncode, 0, proc_auto.stdout + proc_auto.stderr)
        self.assertFalse(weekly_plist.exists())
        self.assertIn("pruned stale weekly plist", proc_auto.stdout)
        calls = json.loads(self.log_path.read_text(encoding="utf-8"))
        self.assertTrue(any(c == ["bootout", f"gui/{os.getuid()}/com.demo-agent.weekly"] for c in calls))

        # Preserve weekly plist when scripts/weekly-routine.sh still exists unless --prune-weekly is set.
        (self.agent_dir / "scripts").mkdir(parents=True)
        (self.agent_dir / "scripts" / "weekly-routine.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        weekly_plist.write_text(weekly_xml, encoding="utf-8")
        proc_keep = self._run("--agent-dir", str(self.agent_dir))
        self.assertEqual(proc_keep.returncode, 0, proc_keep.stdout + proc_keep.stderr)
        self.assertTrue(weekly_plist.exists())

        proc_force = self._run("--agent-dir", str(self.agent_dir), "--prune-weekly")
        self.assertEqual(proc_force.returncode, 0, proc_force.stdout + proc_force.stderr)
        self.assertFalse(weekly_plist.exists())

    def test_status_unknown_flag_and_invalid_schedule_guards(self) -> None:
        proc_status = self._run("--agent-dir", str(self.agent_dir), "--status")
        self.assertEqual(proc_status.returncode, 0, proc_status.stdout + proc_status.stderr)
        self.assertIn("com.demo-agent.dream", proc_status.stdout)

        proc_bad_flag = self._run("--agent-dir", str(self.agent_dir), "--bogus")
        self.assertEqual(proc_bad_flag.returncode, 2)

        proc_bad_hour = self._run(
            "--agent-dir",
            str(self.agent_dir),
            "--dry-run",
            extra_env={"DREAM_HOUR": "25"},
        )
        self.assertEqual(proc_bad_hour.returncode, 2)


if __name__ == "__main__":
    unittest.main()
