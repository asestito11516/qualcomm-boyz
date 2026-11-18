"""Long-duration run mode (SCRUM-46): sample a test periodically for days.

A long run does not execute once and finish. It takes a sample every
`interval_s` seconds, stores every value so the trend can be read back,
and raises a drift alert when a value moves too far from its first
(baseline) reading.

    start()  ->  tick() tick() tick() ...  ->  stopped
                   |
                   +- takes a sample only when one is due
                   +- stores it, checks drift, checks for failure

Acceptance criteria and where each one lives:

    Configurable sample interval   start(interval_s=...)
    Trend storage and drift alerts the longrun_samples table, trend(), and
                                   "drift_alert" entries in the audit log
    Survives node restarts         all state is in the node's SQLite
                                   database (story 1.3), nothing in memory
    Stop-on-failure behavior       start(stop_on_failure=True) stops the
                                   run at the first failed sample

Like Orchestrator and AuditLog, LongRun takes the node's open sqlite3
connection, so a node keeps its long runs in its own database. A node's
worker calls tick() each cycle, the same way it calls its own tick().
"""

import time

from ..audit import AuditLog

# The two states of a long run. A stopped run never samples again.
RUNNING = "running"
STOPPED = "stopped"

SCHEMA = """
CREATE TABLE IF NOT EXISTS longrun (
    run_id          TEXT PRIMARY KEY,
    interval_s      REAL    NOT NULL,
    max_drift       REAL,
    stop_on_failure INTEGER NOT NULL,
    state           TEXT    NOT NULL,
    next_at         REAL    NOT NULL,
    stop_reason     TEXT
);
CREATE TABLE IF NOT EXISTS longrun_samples (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id  TEXT NOT NULL,
    ts      REAL NOT NULL,
    measure TEXT NOT NULL,
    value   REAL NOT NULL,
    passed  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_longrun_samples_run ON longrun_samples (run_id, measure);
"""


class LongRun:
    """The long runs stored in one node database."""

    #####################################################
    # Makes sure the tables exist.
    #
    # In:  db         - an open sqlite3 connection (the node's database)
    #      actor_name - the node role that is sampling, used in the audit
    #                   log (default "executor")
    # Out: nothing
    #
    #####################################################
    def __init__(self, db, actor_name="executor"):
        self.db = db
        self.actor_name = actor_name
        self.db.executescript(SCHEMA)
        self.db.commit()
        # Drift alerts and stops are written to the same audit log the rest
        # of the cluster uses, so they show up in the audit view and CSV.
        self.audit = AuditLog(self.db)

    #####################################################
    # Begins a long run. The first sample is due straight away.
    #
    # In:  run_id          - the run's id (must be new)
    #      interval_s      - seconds between samples; must be above 0
    #      max_drift       - how far a value may move from its first
    #                        reading before an alert is raised
    #                        (None turns drift alerts off)
    #      stop_on_failure - stop the run at the first failed sample
    #      now             - the current time, in seconds (default: the
    #                        real time; tests pass their own)
    # Out: nothing; raises ValueError if the interval is not above 0, and
    #      sqlite3.IntegrityError if run_id is already used
    #
    #####################################################
    def start(self, run_id, interval_s, max_drift=None, stop_on_failure=True, now=None):
        if interval_s <= 0:
            raise ValueError("interval_s must be above 0")
        now = time.time() if now is None else now
        with self.db:
            self.db.execute(
                "INSERT INTO longrun (run_id, interval_s, max_drift, stop_on_failure,"
                " state, next_at) VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, interval_s, max_drift, int(stop_on_failure), RUNNING, now))
            self.audit.record(run_id, "agent", "longrun_start",
                              f"every {interval_s:g}s", actor_name=self.actor_name, commit=False)

    #####################################################
    # Takes a sample if one is due. Call this often (every worker cycle);
    # it does nothing until the interval has passed. After a restart the
    # run carries on from the saved schedule, and an interval missed while
    # the node was down is sampled once, not many times over.
    #
    # In:  run_id    - the run to sample
    #      sample_fn - called with no arguments to take a sample; returns
    #                  (passed, values): passed is True/False and values
    #                  is a dict of measurement name -> number.
    #                  If it raises, the sample counts as failed.
    #      now       - the current time, in seconds (default: real time)
    # Out: the list of drift alerts raised by this sample, each a dict
    #      with measure, value, baseline; empty if none, or if no sample
    #      was due. Raises KeyError if the run does not exist.
    #
    #####################################################
    def tick(self, run_id, sample_fn, now=None):
        now = time.time() if now is None else now
        row = self._row(run_id)
        interval_s, max_drift, stop_on_failure, state, next_at = row
        if state != RUNNING or now < next_at:
            return []

        # The hardware is read outside the database transaction, so a slow
        # or failing sample never holds the database open.
        try:
            passed, values = sample_fn()
        except Exception as exc:
            passed, values = False, {}
            error = f"sample raised: {exc}"
        else:
            error = None

        alerts = []
        with self.db:
            # Drift is measured against the first value ever stored for a
            # measurement, so read the baselines before adding this sample.
            for measure, value in values.items():
                baseline = self._baseline(run_id, measure)
                if baseline is None:
                    baseline = value  # the first sample is its own baseline
                if max_drift is not None and abs(value - baseline) > max_drift:
                    alerts.append({"measure": measure, "value": value, "baseline": baseline})
                self.db.execute(
                    "INSERT INTO longrun_samples (run_id, ts, measure, value, passed)"
                    " VALUES (?, ?, ?, ?, ?)", (run_id, now, measure, value, int(passed)))

            for alert in alerts:
                self.audit.record(
                    run_id, "agent", "drift_alert",
                    f"{alert['measure']} = {alert['value']:g}, baseline {alert['baseline']:g}",
                    actor_name=self.actor_name, commit=False)

            # Schedule from "now", not from the old time, so a node that was
            # down does not try to catch up on every missed sample.
            self.db.execute("UPDATE longrun SET next_at = ? WHERE run_id = ?",
                            (now + interval_s, run_id))

            if not passed and stop_on_failure:
                self._stop(run_id, error or "sample failed")
        return alerts

    #####################################################
    # Lists the runs that are still sampling, so a node's worker knows
    # which ones to tick.
    #
    # In:  nothing
    # Out: a list of run ids
    #
    #####################################################
    def running(self):
        return [row[0] for row in self.db.execute(
            "SELECT run_id FROM longrun WHERE state = ? ORDER BY rowid", (RUNNING,))]

    #####################################################
    # Stops a run by hand. A stopped run takes no more samples; its
    # stored trend stays readable.
    #
    # In:  run_id - the run to stop
    #      reason - why, for the audit log
    # Out: nothing; does nothing if the run is already stopped
    #
    #####################################################
    def stop(self, run_id, reason="stopped by request"):
        with self.db:
            if self._row(run_id)[3] == RUNNING:
                self._stop(run_id, reason)

    #####################################################
    # Reads the stored trend of one measurement, oldest first.
    #
    # In:  run_id  - the run
    #      measure - the measurement name
    # Out: a list of (time, value) pairs
    #
    #####################################################
    def trend(self, run_id, measure):
        return self.db.execute(
            "SELECT ts, value FROM longrun_samples WHERE run_id = ? AND measure = ?"
            " ORDER BY id", (run_id, measure)).fetchall()

    #####################################################
    # Says whether a run is still sampling and, if it stopped, why.
    #
    # In:  run_id - the run
    # Out: a dict with state ("running" or "stopped"), stop_reason (None
    #      while running) and samples (how many samples are stored)
    #
    #####################################################
    def status(self, run_id):
        state = self._row(run_id)[3]
        reason = self.db.execute(
            "SELECT stop_reason FROM longrun WHERE run_id = ?", (run_id,)).fetchone()[0]
        samples = self.db.execute(
            "SELECT COUNT(DISTINCT ts) FROM longrun_samples WHERE run_id = ?", (run_id,)).fetchone()[0]
        return {"state": state, "stop_reason": reason, "samples": samples}

    #####################################################
    # Describes every long run in this database, for the web page. Read
    # only. Each run lists its settings, its state, how many drift alerts
    # it has raised, and the stored trend of each measurement.
    #
    # In:  max_points - how many of the newest samples to return per
    #                   measurement, so a run of months stays small
    # Out: a list of dicts, one per run, oldest run first, with the keys
    #      run_id, interval_s, max_drift, stop_on_failure, state,
    #      stop_reason, next_at, samples, alerts, and measures (a dict of
    #      measurement name -> list of [time, value] pairs, oldest first)
    #
    #####################################################
    def summary(self, max_points=500):
        runs = []
        run_ids = [row[0] for row in self.db.execute(
            "SELECT run_id FROM longrun ORDER BY rowid")]
        for run_id in run_ids:
            interval_s, max_drift, stop_on_failure, state, next_at = self._row(run_id)
            status = self.status(run_id)
            measures = [row[0] for row in self.db.execute(
                "SELECT DISTINCT measure FROM longrun_samples WHERE run_id = ? ORDER BY measure",
                (run_id,))]
            alerts = self.db.execute(
                "SELECT COUNT(*) FROM audit_log WHERE run_id = ? AND action = 'drift_alert'",
                (run_id,)).fetchone()[0]
            runs.append({
                "run_id": run_id, "interval_s": interval_s, "max_drift": max_drift,
                "stop_on_failure": bool(stop_on_failure), "state": state,
                "stop_reason": status["stop_reason"], "next_at": next_at,
                "samples": status["samples"], "alerts": alerts,
                "measures": {m: [list(p) for p in self.trend(run_id, m)[-max_points:]]
                             for m in measures},
            })
        return runs

    # --- helpers -------------------------------------------------------

    # Reads the settings and schedule of one run.
    def _row(self, run_id):
        row = self.db.execute(
            "SELECT interval_s, max_drift, stop_on_failure, state, next_at"
            " FROM longrun WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"no long run {run_id!r}")
        return row

    # The first value stored for a measurement, or None if there is none yet.
    def _baseline(self, run_id, measure):
        row = self.db.execute(
            "SELECT value FROM longrun_samples WHERE run_id = ? AND measure = ?"
            " ORDER BY id LIMIT 1", (run_id, measure)).fetchone()
        return row[0] if row else None

    # Marks a run stopped and logs it. The caller opens the transaction.
    def _stop(self, run_id, reason):
        self.db.execute("UPDATE longrun SET state = ?, stop_reason = ? WHERE run_id = ?",
                        (STOPPED, reason, run_id))
        self.audit.record(run_id, "agent", "longrun_stop", reason,
                          actor_name=self.actor_name, commit=False)
