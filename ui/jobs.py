"""Run `./weekly` commands in the background, one at a time.

A page names a command from `COMMANDS` and picks from its declared options.
Nothing here accepts shell text.

`start` takes a file lock, then hands it to a small supervisor process
(`python -m ui.jobs`) that runs the command, writes its output to a log and
records how it ended. The lock is held until those processes exit, so it covers
every browser tab and every dashboard, and frees itself after a crash. The job
does not depend on the page, or on the dashboard staying open.

Everything is saved under `research/cache/ui/`, which git ignores:
`<id>.json` is the status, `<id>.log` the output, `<id>.cancel` a request to stop.
"""
from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEEKLY = os.path.join(ROOT, "weekly")
FOLDER = os.path.join(ROOT, "research", "cache", "ui")
RECEIVED = os.path.join("research", "cache", "my-team-received.json")   # from ROOT
KEEP = 50                       # finished jobs to remember
POLL = 0.1                      # seconds between supervisor checks
PATIENCE = 5                    # seconds a cancelled job gets before a firmer signal


# ---------------------------------------------------------------- the commands
@dataclass(frozen=True)
class Number:
    """A whole number passed as `flag N`, or as a bare N without a flag.

    Left out when it equals the default, or when it is None."""
    key: str
    label: str
    flag: str | None
    default: int | None
    low: int
    high: int
    help: str = ""

    def args(self, value):
        if value is None or value == self.default:
            return []
        if type(value) is not int or not self.low <= value <= self.high:
            raise ValueError(f"{self.label} must be a whole number from "
                             f"{self.low} to {self.high}")
        return [self.flag, str(value)] if self.flag else [str(value)]


@dataclass(frozen=True)
class Choice:
    """One of a few named settings. The first is the default."""
    key: str
    label: str
    choices: tuple              # ((name, (argument, ...)), ...)
    help: str = ""

    @property
    def default(self):
        return self.choices[0][0]

    def args(self, value):
        got = dict(self.choices)
        if value not in got:
            raise ValueError(f"{self.label} must be one of {', '.join(got)}")
        return list(got[value])


@dataclass(frozen=True)
class Switch:
    """A flag that is on or off."""
    key: str
    label: str
    flag: str
    help: str = ""
    default: bool = False

    def args(self, value):
        if type(value) is not bool:
            raise ValueError(f"{self.label} must be on or off")
        return [self.flag] if value else []


@dataclass(frozen=True)
class Command:
    label: str
    group: str
    help: str
    args: tuple                 # what follows ./weekly
    options: tuple = ()
    rebuilds: bool = False      # drops tables in fpl.db while it runs
    button: bool = True         # False: only the receiver starts it


WEEK, DATA, EXPLORE, CHECK = "Every week", "Data", "Explore", "Check the model"
GROUPS = (WEEK, DATA, EXPLORE, CHECK)

COMMANDS = {
    "week": Command("Full analysis", WEEK, "Every section below, in order. "
                    "Records the advice for the later review.", ()),
    "team": Command("Squad", WEEK, "Your fifteen, with projections.", ("team",)),
    "lineup": Command("Lineup", WEEK, "The model's XI, captain and bench order. "
                      "Records the advice.", ("lineup",)),
    "transfers": Command("Transfer verdict", WEEK, "What to do with this week's "
                         "transfers. Records the advice.", ("transfers",)),
    "chips": Command("Chip calendar", WEEK, "When each chip is worth most.", ("chips",)),
    "bench": Command("Bench upgrades", WEEK, "Whether a better bench player is worth it.",
                     ("bench",)),
    "wildcard": Command("Wildcard squad", WEEK, "The best fifteen from scratch.",
                        ("wildcard",)),
    "data": Command("Rebuild data", DATA, "Fetch results, prices and odds, and rebuild "
                    "fpl.db.", ("data",), rebuilds=True),
    "install": Command("Install team", DATA, "Install the newest my-team.json from "
                       "Downloads, delete that download, and rebuild fpl.db.",
                       ("install",), rebuilds=True),
    "received": Command("Install team from Chrome", DATA, "Install the team the Chrome "
                        "extension sent, and rebuild fpl.db.", ("install", RECEIVED),
                        rebuilds=True, button=False),
    "status": Command("Snapshot status", DATA, "The age and contents of your team "
                      "snapshot.", ("status",)),
    "plan": Command("Transfer plan", EXPLORE, "The transfer verdict with other settings. "
                    "Not recorded as advice.", ("plan",), (
                        Number("horizon", "Gameweeks ahead", "--horizon", 5, 1, 8),
                        Number("hits", "Hits allowed per gameweek", "--max-hits", 0, 0, 3,
                               "Each hit costs 4 points."))),
    "moves": Command("Alternative moves", EXPLORE, "Every one- and two-transfer "
                     "alternative, priced.", ("moves",), (
                         Number("horizon", "Gameweeks ahead", "--horizon", 4, 1, 8),
                         Number("top", "Moves to list", "--top", 12, 1, 50))),
    "ds": Command("Decision-support model", EXPLORE, "A second model, for comparison. "
                  "It is not the verdict.", ("ds",), (
                      Choice("mode", "Mode", (("Advice", ()), ("Backtest", ("--backtest",))),
                             "Backtest scores the model and ignores the other options."),
                      Number("horizon", "Gameweeks ahead", "--horizon", 4, 1, 8),
                      Number("transfers", "Transfers to consider", "--transfers", 3, 1, 5),
                      Switch("chips", "Include chips", "--chips"),
                      Switch("catch_up", "Catch-up mode", "--catch-up",
                             "Favours players with a higher ceiling."))),
    "hybrid": Command("Hybrid model", EXPLORE, "The two models combined, on trial. It is "
                      "not the verdict.", ("hybrid",), (
                          Choice("mode", "Mode", (("Top players", ()),
                                                  ("Backtest", ("--backtest",))),
                                 "Backtest scores it on this season."),)),
    "review": Command("Review", CHECK, "The advice against your picks and the actual "
                      "points. Saves your public picks to journal.db.", ("review",), (
                          Switch("all", "Every gameweek", "--all",
                                 "Shows the running total and ignores the gameweek."),
                          Number("gw", "Gameweek", None, None, 1, 38,
                                 "Leave empty for the last finished one."))),
    "backtest": Command("Backtest projections", CHECK, "How accurate the projections "
                        "have been this season.", ("backtest",)),
    "replay": Command("Replay decisions", CHECK, "Points the tool's decisions would have "
                      "scored in past seasons. Saves the result for the Model lab.",
                      ("replay", "--json"), (
                          Choice("mode", "Transfers", (
                              ("One-week rule", ()),
                              ("Hold the first squad", ("--no-transfers",)),
                              ("Planner against the one-week rule",
                               ("--policy", "one-week", "--policy", "planner")),
                              ("Compare every policy", ("--policy", "all")))),)),
    "test": Command("Test suite", CHECK, "Run the project's own tests.", ("test",)),
}


def build(name, values=None):
    """The argument list for one command. Raises ValueError for anything not declared."""
    if name not in COMMANDS:
        raise ValueError(f"unknown command: {name}")
    cmd, values = COMMANDS[name], dict(values or {})
    out = list(cmd.args)
    for opt in cmd.options:
        out += opt.args(values.pop(opt.key, opt.default))
    if values:
        raise ValueError(f"unknown option for {name}: {', '.join(sorted(values))}")
    return out


# -------------------------------------------------------------------- the lock
class Busy(Exception):
    """Another job is running."""


def _path(name, folder=None):
    return os.path.join(folder or FOLDER, name)


def _acquire(tries=5):
    """The lock's file descriptor, or None. Retries because `_holder` also
    takes the lock, for an instant, to see whether it is free."""
    os.makedirs(FOLDER, exist_ok=True)
    fd = os.open(_path("lock"), os.O_RDWR | os.O_CREAT, 0o600)
    for n in range(tries):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if n + 1 < tries:
                time.sleep(0.05)
    os.close(fd)
    return None


def _holder():
    """The id of the job holding the lock, or None when it is free."""
    try:
        fd = os.open(_path("lock"), os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return None
    except BlockingIOError:
        return os.pread(fd, 100, 0).decode()
    finally:
        os.close(fd)


# ----------------------------------------------------------------- the records
def _save(record, folder=None):
    path = _path(record["id"] + ".json", folder)
    with open(path + ".tmp", "w") as fh:
        json.dump(record, fh, indent=2)
    os.replace(path + ".tmp", path)


def _read(job_id, folder=None):
    try:
        with open(_path(job_id + ".json", folder)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def get(job_id):
    """One job's record, or None. `state` is running, done, failed, cancelled,
    or interrupted when it stopped without saying how it ended."""
    got = _read(job_id)
    if got and got["state"] == "running" and _holder() != job_id:
        got = _read(job_id)             # it may have finished between the two checks
        if got and got["state"] == "running":
            got["state"] = "interrupted"
    return got


def current():
    """The running job, or None."""
    job_id = _holder()
    got = get(job_id) if job_id else None
    return got if got and got["state"] == "running" else None


def rebuilding():
    """The running job if it is one that drops tables in fpl.db, else None."""
    got = current()
    return got if got and got["rebuilds"] else None


def _ids():
    try:
        names = os.listdir(FOLDER)
    except FileNotFoundError:
        return []
    return sorted((n[:-5] for n in names if n.endswith(".json")), reverse=True)


def history():
    """Every remembered job, newest first."""
    return [r for r in map(get, _ids()) if r]


def last_rebuild():
    """The id of the newest finished rebuild. A new value means cached reads are old."""
    return next((r["id"] for r in history()
                 if r["rebuilds"] and r["state"] != "running"), None)


def output(job_id, limit=100_000):
    """The end of a job's log, at most `limit` bytes."""
    try:
        with open(_path(job_id + ".log"), "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - limit))
            text = fh.read().decode(errors="replace")
    except OSError:
        return ""
    if size > limit:
        text = "… earlier output is in the log file\n" + text.partition("\n")[2]
    return text


def seconds(record):
    """How long a job ran, or has run so far. None if it never said it ended."""
    end = record["finished"] or (time.time() if record["state"] == "running" else None)
    return None if end is None else end - record["started"]


def _prune():
    for job_id in _ids()[KEEP:]:
        for ext in (".json", ".log", ".cancel"):
            try:
                os.remove(_path(job_id + ext))
            except FileNotFoundError:
                pass


# ------------------------------------------------------------- start and cancel
def _environment():
    # week.py sets FPL_JOURNAL itself for real advice. Inherited, it would make
    # what-if runs such as `plan --horizon 8` record theirs too.
    env = {k: v for k, v in os.environ.items() if k != "FPL_JOURNAL"}
    return {**env, "PYTHONUNBUFFERED": "1"}


def start(name, values=None):
    """Start a command and return its record. Raises Busy or ValueError."""
    args = build(name, values)
    lock = _acquire()
    if lock is None:
        now = current()
        raise Busy(f"{now['label'] if now else 'Another job'} is still running. "
                   "Wait for it to finish, or cancel it.")
    try:
        job_id = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        os.ftruncate(lock, 0)
        os.pwrite(lock, job_id.encode(), 0)
        record = {"id": job_id, "command": name, "label": COMMANDS[name].label,
                  "args": args, "rebuilds": COMMANDS[name].rebuilds, "state": "running",
                  "started": time.time(), "finished": None, "exit_code": None}
        _save(record)
        _prune()
        try:
            with open(_path(job_id + ".log"), "ab") as log:
                supervisor = subprocess.Popen(
                    [sys.executable, "-m", "ui.jobs", FOLDER, job_id, str(lock), WEEKLY],
                    cwd=ROOT, env=_environment(), pass_fds=(lock,), start_new_session=True,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        except OSError:
            _save({**record, "state": "failed", "finished": time.time()})
            raise
        threading.Thread(target=supervisor.wait, daemon=True).start()   # leave no zombie
        return record
    finally:
        os.close(lock)          # the supervisor has its own copy, which keeps it held


def cancel(job_id):
    """Ask a running job to stop. Its supervisor does the stopping."""
    got = get(job_id)
    if got and got["state"] == "running":
        with open(_path(job_id + ".cancel"), "w"):
            pass


def cancelling(job_id):
    return os.path.exists(_path(job_id + ".cancel"))


# --------------------------------------------------------------- the supervisor
def _signal(group, sig):
    try:
        os.killpg(group, sig)
    except (ProcessLookupError, PermissionError):       # already gone
        pass


def _supervise(folder, job_id, lock, weekly):
    """Run one job to its end. Signals go to the whole process group, so a
    cancelled command takes its own children with it."""
    record = _read(job_id, folder)
    asked, firmer = None, [signal.SIGINT, signal.SIGTERM, signal.SIGKILL]
    try:
        child = subprocess.Popen([weekly, *record["args"]], cwd=ROOT,
                                 start_new_session=True, pass_fds=(lock,))
    except OSError as e:
        print(f"could not start {weekly}: {e}", flush=True)
        _save({**record, "state": "failed", "finished": time.time()}, folder)
        return
    while child.poll() is None:
        if asked is None and os.path.exists(_path(job_id + ".cancel", folder)):
            asked = time.time()
        if asked and firmer and time.time() >= asked + PATIENCE * (3 - len(firmer)):
            _signal(child.pid, firmer.pop(0))
        time.sleep(POLL)
    code = child.returncode
    if asked:
        _signal(child.pid, signal.SIGKILL)              # anything it left behind
    state = "done" if code == 0 else "cancelled" if asked else "failed"
    _save({**record, "state": state, "finished": time.time(), "exit_code": code}, folder)


if __name__ == "__main__":
    _supervise(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4])
