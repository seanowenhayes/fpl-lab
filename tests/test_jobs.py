"""The job runner and the Tasks page, against a stand-in for `./weekly`.

No network, no real databases, and nothing is written to research/cache/ui/."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import test_ui as U  # noqa: E402  (its World, not its tests)

import refresh_state as RS  # noqa: E402
import week as W  # noqa: E402
from ui import data, jobs  # noqa: E402

# `status` succeeds, `backtest` fails, and `data` and `lineup` run until told to stop
FAKE = """#!/usr/bin/env bash
echo "args: $*"
echo "journal: ${FPL_JOURNAL:-unset}"
case "$1" in
  backtest) echo "ValueError: no such season" >&2; exit 3 ;;
  data|lineup)
    sleep 60 & echo "child $!"
    while [ ! -e "$(dirname "$0")/release" ]; do sleep 0.05; done; kill $! ;;
esac
"""


class Runner:
    """Mixin: a temporary job folder and the stand-in script."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        weekly = os.path.join(self.tmp, "weekly")
        with open(weekly, "w") as fh:
            fh.write(FAKE)
        os.chmod(weekly, 0o755)
        for name, value in (("WEEKLY", weekly), ("FOLDER", os.path.join(self.tmp, "ui"))):
            p = mock.patch.object(jobs, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.stop_everything)

    def stop_everything(self):
        self.release()
        self.until(lambda: jobs._holder() is None)

    def release(self):
        with open(os.path.join(self.tmp, "release"), "w"):
            pass

    def until(self, check, limit=20):
        end = time.time() + limit
        while time.time() < end:
            got = check()
            if got:
                return got
            time.sleep(0.02)
        self.fail("timed out")

    def finish(self, job):
        self.until(lambda: jobs._holder() is None)
        return jobs.get(job["id"])


class TestBuild(unittest.TestCase):
    def test_defaults_add_nothing(self):
        for name, cmd in jobs.COMMANDS.items():
            self.assertEqual(jobs.build(name), list(cmd.args), name)

    def test_options_become_arguments(self):
        self.assertEqual(jobs.build("plan", {"horizon": 8, "hits": 1}),
                         ["plan", "--horizon", "8", "--max-hits", "1"])
        self.assertEqual(jobs.build("review", {"gw": 17}), ["review", "17"])
        self.assertEqual(jobs.build("replay", {"mode": "Compare every policy"}),
                         ["replay", "--json", "--policy", "all"])

    def test_anything_undeclared_is_refused(self):
        for name, values in (("ui", {}), ("status; rm -rf /", {}),
                             ("plan", {"horizon": "5; ls"}), ("plan", {"horizon": 99}),
                             ("plan", {"horizon": True}), ("review", {"all": "yes"}),
                             ("replay", {"mode": "--policy"}), ("status", {"gw": 1})):
            with self.subTest(name=name, values=values), self.assertRaises(ValueError):
                jobs.build(name, values)

    def test_the_scripts_accept_every_option(self):
        scripts = {"plan": "planner.py", "moves": "transfers.py", "ds": "ds_model.py",
                   "review": "journal.py", "replay": "decision_replay.py",
                   "hybrid": "hybrid.py"}
        self.assertEqual({n for n, c in jobs.COMMANDS.items() if c.options}, set(scripts))
        for name, script in scripts.items():
            text = subprocess.run(
                [sys.executable, os.path.join(U.ROOT, "research", script),
                 *(["review"] if name == "review" else []), "--help"],
                capture_output=True, text=True, check=True).stdout
            for opt in jobs.COMMANDS[name].options:
                if isinstance(opt, jobs.Choice):
                    flags = [a for _, args in opt.choices for a in args if a[:2] == "--"]
                else:
                    flags = [opt.flag] if opt.flag else []
                for flag in flags:
                    self.assertIn(flag, text, name)

    def test_the_commands_that_rebuild_are_marked(self):
        self.assertEqual({n for n, c in jobs.COMMANDS.items() if c.rebuilds},
                         {"data", "install", "received"})


class TestRunner(Runner, unittest.TestCase):
    def test_a_job_records_its_output_and_result(self):
        got = self.finish(jobs.start("status"))
        self.assertEqual((got["state"], got["exit_code"]), ("done", 0))
        self.assertIn("args: status", jobs.output(got["id"]))
        self.assertGreaterEqual(jobs.seconds(got), 0)
        self.assertEqual([r["id"] for r in jobs.history()], [got["id"]])

    def test_a_failed_job_keeps_its_error(self):
        got = self.finish(jobs.start("backtest"))
        self.assertEqual((got["state"], got["exit_code"]), ("failed", 3))
        self.assertIn("ValueError: no such season", jobs.output(got["id"]))

    def test_a_command_that_cannot_start_is_a_failure(self):
        with mock.patch.object(jobs, "WEEKLY", os.path.join(self.tmp, "missing")):
            got = self.finish(jobs.start("status"))
        self.assertEqual(got["state"], "failed")
        self.assertIn("could not start", jobs.output(got["id"]))

    def test_a_second_job_is_refused_even_from_another_process(self):
        first = jobs.start("lineup")
        with self.assertRaises(jobs.Busy) as got:
            jobs.start("status")
        self.assertIn("Lineup", str(got.exception))
        code = ("import sys; from ui import jobs; jobs.FOLDER, jobs.WEEKLY = sys.argv[1:]\n"
                "try: jobs.start('status')\nexcept jobs.Busy: print('refused')")
        other = subprocess.run([sys.executable, "-c", code, jobs.FOLDER, jobs.WEEKLY],
                               cwd=U.ROOT, capture_output=True, text=True)
        self.assertEqual(other.stdout.strip(), "refused", other.stderr)
        self.assertEqual(jobs.current()["id"], first["id"])
        self.release()
        self.assertEqual(self.finish(first)["state"], "done")
        self.assertEqual(self.finish(jobs.start("status"))["state"], "done")

    def test_cancel_stops_the_command_and_its_children(self):
        job = jobs.start("lineup")
        line = self.until(lambda: next((x for x in jobs.output(job["id"]).splitlines()
                                        if x.startswith("child ")), None))
        jobs.cancel(job["id"])
        self.assertTrue(jobs.cancelling(job["id"]))
        self.assertEqual(self.finish(job)["state"], "cancelled")

        def gone():
            try:
                os.kill(int(line.split()[1]), 0)
            except ProcessLookupError:
                return True
        self.until(gone)

    def test_the_journal_switch_is_not_inherited(self):
        with mock.patch.dict(os.environ, {"FPL_JOURNAL": "1"}):
            got = self.finish(jobs.start("status"))
        self.assertIn("journal: unset", jobs.output(got["id"]))

    def test_a_job_that_vanished_is_interrupted_not_running(self):
        got = self.finish(jobs.start("status"))
        jobs._save({**got, "state": "running", "finished": None})
        self.assertEqual(jobs.get(got["id"])["state"], "interrupted")
        self.assertIsNone(jobs.current())
        self.assertIsNone(jobs.seconds(jobs.get(got["id"])))

    def test_old_jobs_are_forgotten(self):
        with mock.patch.object(jobs, "KEEP", 2):
            ids = [self.finish(jobs.start("status"))["id"] for _ in range(3)]
        self.assertEqual([r["id"] for r in jobs.history()], ids[:0:-1])
        self.assertEqual(jobs.output(ids[0]), "")

    def test_long_output_is_cut_from_the_start(self):
        got = self.finish(jobs.start("status"))
        with open(jobs._path(got["id"] + ".log"), "w") as fh:
            fh.write("\n".join(f"line {n}" for n in range(1000)))
        text = jobs.output(got["id"], limit=100)
        self.assertTrue(text.endswith("line 999"))
        self.assertLess(len(text), 200)


class TestPages(Runner, U.World):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(RS, "find_download", lambda path=None: None)
        p.start()
        self.addCleanup(p.stop)

    def tasks(self):
        at = self.run_app().switch_page("views/tasks.py").run()
        self.check(at)
        return at

    def check(self, at):
        self.assertFalse(at.exception, [e.value for e in at.exception])
        return at

    def test_there_is_a_button_for_every_command(self):
        at = self.tasks()
        for name, cmd in jobs.COMMANDS.items():
            if cmd.button:
                self.assertFalse(at.button(key=f"run-{name}").disabled, name)
        self.assertEqual({n for n, c in jobs.COMMANDS.items() if not c.button}, {"received"})
        self.assertTrue(any("/api/my-team/" in c.value for c in at.code))

    def test_streamlit_cannot_open_a_page_without_the_app(self):
        self.assertFalse(os.path.exists(os.path.join(U.ROOT, "ui", "pages")))

    def test_options_reach_the_command(self):
        at = self.tasks()
        at.number_input(key="plan-horizon").set_value(7)
        self.check(at.button(key="run-plan").click().run())
        got = self.finish(jobs.history()[0])
        self.assertEqual(got["args"], ["plan", "--horizon", "7"])

    def test_a_job_survives_a_reload_and_blocks_a_second(self):
        first = self.tasks()
        other = self.tasks()                    # open before the job starts
        self.check(first.button(key="run-lineup").click().run())
        job = jobs.current()

        reloaded = self.tasks()                 # a new session, as after a reload
        self.assertTrue(any("Running" in i.value for i in reloaded.info))
        self.assertTrue(reloaded.button(key="run-status").disabled)

        self.check(other.button(key="run-status").click().run())
        self.assertTrue(any("still running" in e.value for e in other.error))
        self.assertEqual(len(jobs.history()), 1)

        self.check(reloaded.button(key="cancel").click().run())
        self.assertEqual(self.finish(job)["state"], "cancelled")

    def test_a_failure_shows_its_error(self):
        self.finish(jobs.start("backtest"))
        at = self.tasks()
        self.assertTrue(any("exit code 3" in e.value for e in at.error))
        self.assertTrue(any("ValueError: no such season" in c.value for c in at.code))

    def test_pages_wait_during_a_rebuild_then_read_fresh_data(self):
        self.run_app()
        job = jobs.start("data")
        at = self.run_app()
        self.assertTrue(any("Rebuilding" in i.value for i in at.info))
        self.assertEqual(len(at.metric), 0)
        with self.assertRaises(data.Unavailable):
            data.query("SELECT * FROM teams")
        self.release()
        self.finish(job)
        with mock.patch.object(data, "refresh", wraps=data.refresh) as cleared:
            at = self.run_app()
            self.run_app()
        self.assertGreater(len(at.metric), 0)
        cleared.assert_called_once()

    def test_an_ordinary_job_does_not_hide_the_pages(self):
        jobs.start("lineup")
        self.assertGreater(len(self.run_app().metric), 0)

    def test_an_unfinished_rebuild_is_flagged(self):
        at = self.run_app()                     # the stand-in fpl.db has no teams
        self.assertTrue(any("did not finish" in w.value for w in at.warning))
        data.sqlite3.connect(data.FPL_DB, isolation_level=None).execute(
            "INSERT INTO teams VALUES (1)").connection.close()
        at = self.run_app()
        self.assertFalse(any("did not finish" in w.value for w in at.warning))


class TestWeekExitCode(unittest.TestCase):
    def test_a_failed_section_fails_the_run(self):
        for code in (0, 1):
            with mock.patch.object(W, "header"), mock.patch("builtins.print"), \
                    mock.patch.object(sys, "argv", ["week.py", "--only", "chips"]), \
                    mock.patch.object(W.subprocess, "run",
                                      return_value=mock.Mock(returncode=code)):
                self.assertEqual(W.main(), code)


if __name__ == "__main__":
    unittest.main()
