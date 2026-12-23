"""The receiver for the Chrome extension, over real local HTTP on a spare port.

No FPL, no real snapshot, and `./weekly` is the stand-in from test_jobs."""
from __future__ import annotations

import http.client
import json
import os
import stat
import subprocess
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import test_jobs as J  # noqa: E402  (its Runner, not its tests)
import test_ui as U  # noqa: E402

import refresh_state as RS  # noqa: E402
from ui import data, jobs, receiver  # noqa: E402


def team(bank=12):
    return {"picks_last_updated": "2026-12-10T09:00:00Z",
            "picks": [{"position": n, "element": n, "selling_price": 50,
                       "purchase_price": 50, "multiplier": 1} for n in range(1, 16)],
            "transfers": {"cost": 4, "status": "cost", "bank": bank, "value": 750,
                          "limit": 2, "made": 1},
            "chips": [{"name": "wildcard", "status_for_entry": "available",
                       "played_by_entry": [], "start_event": 2, "stop_event": 19}]}


class TestReceiver(J.Runner, U.World):
    def setUp(self):
        super().setUp()
        for name, value in (("KEY_FILE", self.path("key")),
                            ("RECEIVED", self.path("received.json"))):
            p = mock.patch.object(receiver, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.server = receiver.serve(port=0)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, body=None, path="/team", drop=(), **changed):
        """(status, message). `changed` replaces headers and `drop` leaves them out."""
        if not isinstance(body, bytes):
            body = json.dumps({"entry": RS.ENTRY, "team": team()} if body is None
                              else body).encode()
        port = self.server.server_port
        headers = {"Host": f"127.0.0.1:{port}", "Origin": receiver.ORIGIN,
                   "X-FPL-Key": self.server.key, "Content-Length": str(len(body))}
        headers.update({k.replace("_", "-"): v for k, v in changed.items()})
        con = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.addCleanup(con.close)
        con.putrequest("POST", path, skip_host=True, skip_accept_encoding=True)
        for k, v in headers.items():
            if k not in drop:
                con.putheader(k, v)
        con.endheaders()
        con.send(body)
        got = con.getresponse()
        self.assertIsNone(got.getheader("Access-Control-Allow-Origin"))
        return got.status, json.loads(got.read())["message"]

    def install(self, raw):
        with open(self.snap, "w") as fh:
            json.dump(RS.normalise(raw), fh)

    def assertNothingHappened(self):
        self.assertEqual(jobs.history(), [])
        self.assertFalse(os.path.exists(receiver.RECEIVED))

    def test_a_changed_team_is_installed_as_a_job(self):
        self.install(team(bank=5))
        self.assertEqual(self.post()[0], 202)
        got = self.finish(jobs.history()[0])
        self.assertEqual((got["command"], got["state"]), ("received", "done"))
        self.assertEqual(got["args"], ["install", jobs.RECEIVED])
        with open(receiver.RECEIVED) as fh:
            self.assertEqual(json.load(fh), team())

    def test_the_first_team_is_installed(self):
        os.remove(self.snap)
        self.assertEqual(self.post()[0], 202)
        self.finish(jobs.history()[0])

    def test_an_unchanged_team_only_updates_last_checked(self):
        self.install(team())
        old = time.time() - 3 * RS.STALE_AFTER
        os.utime(self.snap, (old, old))
        with open(self.snap) as fh:
            before = fh.read()
        self.assertTrue(RS.load_status()["stale"])
        version = data.team_version()
        with mock.patch.object(RS.time, "strftime", lambda f: "2030-01-01T00:00:00"):
            self.assertEqual(self.post(), (200, "Your team has not changed"))
        self.assertLess(RS.load_status()["age"], 60)
        self.assertNotEqual(data.team_version(), version)       # open pages redraw
        with open(self.snap) as fh:
            self.assertEqual(fh.read(), before)
        self.assertNothingHappened()

    def test_strangers_are_refused(self):
        port = self.server.server_port
        for want, kind in (
                (401, {"X_FPL_Key": "wrong"}), (401, {"X_FPL_Key": ""}),
                (401, {"X_FPL_Key": "é"}), (401, {"drop": ("X-FPL-Key",)}),
                (403, {"Origin": "https://fantasy.premierleague.com"}),
                (403, {"Origin": "chrome-extension://" + "a" * 32}),
                (403, {"Origin": "null"}), (403, {"drop": ("Origin",)}),
                (403, {"Host": f"evil.example:{port}"}),
                (403, {"Host": f"localhost:{port}"}), (403, {"drop": ("Host",)}),
                (411, {"drop": ("Content-Length",)}), (411, {"Content_Length": "-1"}),
                (413, {"Content_Length": str(receiver.MAX_BYTES + 1), "body": b""}),
                (413, {"Content_Length": "9" * 5000, "body": b""}),
                (404, {"path": "/other"})):
            with self.subTest(kind=str(kind)[:60]):
                self.assertEqual(self.post(**kind)[0], want)
        self.assertNothingHappened()

    def test_bad_teams_are_refused(self):
        me = RS.ENTRY
        for want, body in (
                (400, b"not json"), (400, b"[" * 60000), (422, [1]), (422, {}),
                (422, {"entry": me + 1, "team": team()}), (422, {"entry": me}),
                (422, {"entry": me, "team": {"detail": "no"}}),
                (422, {"entry": me, "team": {**team(), "picks": team()["picks"][:14]}}),
                (422, {"entry": me, "team": {**team(), "picks": ["x"] * 15}}),
                (422, {"entry": me, "team": {**team(), "transfers": {}}}),
                (422, {"entry": me, "team": {**team(), "transfers": [1]}})):
            with self.subTest(body=str(body)[:60]):
                self.assertEqual(self.post(body)[0], want)
        self.assertNothingHappened()

    def test_a_running_job_is_not_disturbed(self):
        jobs.start("lineup")
        status, message = self.post()
        self.assertEqual(status, 409)
        self.assertIn("Lineup is running", message)
        self.assertEqual(len(jobs.history()), 1)
        self.assertFalse(os.path.exists(receiver.RECEIVED))

    def test_check_tests_the_key_and_nothing_else(self):
        self.assertEqual(self.post({}, path="/check")[0], 200)
        self.assertEqual(self.post({}, path="/check", X_FPL_Key="wrong")[0], 401)
        self.assertNothingHappened()

    def test_the_key_is_private_and_kept(self):
        self.assertEqual(stat.S_IMODE(os.stat(receiver.KEY_FILE).st_mode), 0o600)
        self.assertGreaterEqual(len(self.server.key), 32)
        self.assertEqual(receiver.load_key(), self.server.key)
        with open(receiver.KEY_FILE, "w"):
            pass
        with self.assertRaises(ValueError):     # an empty key must never match
            receiver.load_key()

    def test_it_listens_on_this_mac_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")


class TestInstall(U.World):
    def test_a_given_file_is_installed(self):
        path = self.path("received.json")
        with open(path, "w") as fh:
            json.dump(team(bank=33), fh)
        with mock.patch("builtins.print"):
            self.assertEqual(RS.install(path), 0)
        self.assertEqual(RS.load_status()["bank"], 33)
        self.assertFalse(os.path.exists(path))


class TestExtension(unittest.TestCase):
    def test_it_can_reach_only_fpl_and_the_receiver(self):
        m = receiver.MANIFEST
        self.assertEqual(m["permissions"], ["storage"])
        self.assertEqual(m["host_permissions"], [f"http://127.0.0.1:{receiver.PORT}/*"])
        self.assertEqual({u for c in m["content_scripts"] for u in c["matches"]},
                         {"https://fantasy.premierleague.com/*"})
        self.assertRegex(receiver.ORIGIN, r"^chrome-extension://[a-p]{32}$")

    def test_git_ignores_the_key_and_the_received_team(self):
        for path in (os.path.basename(receiver.KEY_FILE), jobs.RECEIVED):
            got = subprocess.run(["git", "check-ignore", "-q", path], cwd=U.ROOT)
            self.assertEqual(got.returncode, 0, path)


if __name__ == "__main__":
    unittest.main()
