#!/usr/bin/env python3
"""agy runs queue on one machine-wide lock: they never overlap, and a stuck holder is reported as an outage."""
from __future__ import annotations

import importlib.util
import os
import pathlib
import stat
import sys
import tempfile
import threading
import time

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("paf_watcher", REPO_ROOT / "framework" / "scripts" / "paf_watcher.py")
pw = importlib.util.module_from_spec(spec)
sys.modules["paf_watcher"] = pw
spec.loader.exec_module(pw)

FAILS: list[str] = []


def check(name: str, cond: bool) -> None:
    print(("ok   " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


with tempfile.TemporaryDirectory() as tmp:
    tmp_path = pathlib.Path(tmp)
    os.environ["PAF_AGY_LOCK"] = str(tmp_path / "state" / "agy.lock")
    pw.AGY_QUEUE_POLL_SEC = 0.05

    spans: list[tuple[float, float]] = []

    def hold(seconds: float) -> None:
        with pw._agy_slot():
            start = time.monotonic()
            time.sleep(seconds)
            spans.append((start, time.monotonic()))

    threads = [threading.Thread(target=hold, args=(0.4,)) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    spans.sort()
    check("three holders all ran", len(spans) == 3)
    check("no two holders overlap", all(spans[i][1] <= spans[i + 1][0] for i in range(2)))
    check("the lock file is created under the configured path", (tmp_path / "state" / "agy.lock").exists())

    holder = threading.Thread(target=hold, args=(1.0,))
    holder.start()
    time.sleep(0.2)
    raised = None
    try:
        with pw._agy_slot(max_wait_sec=0.3):
            pass
    except pw.ReviewerOutageError as exc:
        raised = str(exc)
    holder.join()
    check("a waiter past its limit gets ReviewerOutageError, not a silent parallel run",
          raised is not None and "agy queue" in raised)
    with pw._agy_slot(max_wait_sec=0.3):
        check("the slot is free again after the holder leaves", True)

    work = tmp_path / "wt"
    work.mkdir()

    def fake_agy(name: str) -> tuple[pathlib.Path, pathlib.Path]:
        """A slow agy stand-in that records when it starts and ends."""
        log = tmp_path / f"{name}.log"
        fake = tmp_path / name / "agy"
        fake.parent.mkdir()
        fake.write_text(
            "#!/bin/bash\n"
            f"python3 -c 'import time;print(\"start\",time.time())' >> {log}\n"
            "sleep 0.6\n"
            f"python3 -c 'import time;print(\"end\",time.time())' >> {log}\n"
            "echo '{}'\n", encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        return fake, log

    def ran_in_turn(calls: list, log: pathlib.Path) -> bool:
        def quiet(fn) -> None:
            try:
                fn()
            except Exception:
                pass  # the fake prints no review or claims; only the timing matters here
        threads = [threading.Thread(target=quiet, args=(fn,)) for fn in calls]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        events = [line.split() for line in log.read_text(encoding="utf-8").splitlines()]
        order = [e[0] for e in sorted(events, key=lambda e: float(e[1]))]
        return order == ["start", "end"] * len(calls)

    fake, log = fake_agy("review")

    def review() -> None:
        pw.run_agy_review(agy_bin=str(fake), worktree=work, prompt="x", timeout_sec=30, resume_session_id="s1")

    check("two run_agy_review calls ran one after the other", ran_in_turn([review, review], log))

    fake, log = fake_agy("author")

    def author_turn() -> None:
        pw.run_agy_author_turn(agy_bin=str(fake), worktree=work, prompt="x", timeout_sec=30,
                               resume_session_id="s1")

    check("two run_agy_author_turn calls ran one after the other", ran_in_turn([author_turn, author_turn], log))

    # A dual-model paf factcheck with a gemini verifier shares the same queue as consensus reviews.
    fc_spec = importlib.util.spec_from_file_location("factcheck", REPO_ROOT / "framework" / "scripts" / "factcheck.py")
    fc = importlib.util.module_from_spec(fc_spec)
    fc_spec.loader.exec_module(fc)
    fake, log = fake_agy("mixed")
    os.environ["PAF_AGY_BIN"] = str(fake)

    def verifier() -> None:
        fc.call_verifier("gemini", "fake-model", None, "x", {"type": "object"}, None, timeout=30)

    def mixed_review() -> None:
        pw.run_agy_review(agy_bin=str(fake), worktree=work, prompt="x", timeout_sec=30, resume_session_id="s1")

    check("a factcheck verifier and a consensus review ran one after the other",
          ran_in_turn([verifier, mixed_review], log))
    os.environ.pop("PAF_AGY_BIN", None)

print(f"\n{len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
