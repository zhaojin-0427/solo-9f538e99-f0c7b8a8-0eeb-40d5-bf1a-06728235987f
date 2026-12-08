"""SQLite persistence for the wind-chime workshop.

Two bench pages ("A" and "B") are modelled separately: each has its own tubes,
voices and locks, stored in one SQLite database.

  tube   page, code, measured length (mm), base frequency (Hz), max further
         cut (mm).
  voice  page, position, ratio vs base tube, tolerance (Hz), assigned tube.
  lock   page, position -> tube code, plus the measured length/frequency as
         entered when locking.  The stored measurements let the solver detect
         stale locks (measurements changed since locking) and the page detect
         that a locked tube's voice/length is frozen.
  run    one archived solve attempt; `latest` is the active suggestion per
         page.  Failed runs keep the measured data + locks and carry no
         assignments.
"""

import json
import sqlite3
from datetime import datetime, timezone

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS tube (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    page        TEXT NOT NULL,
    code        TEXT NOT NULL,
    length_mm   REAL NOT NULL,
    freq_hz     REAL NOT NULL,
    cut_max_mm  INTEGER NOT NULL,
    UNIQUE (page, code)
);
CREATE TABLE IF NOT EXISTS voice (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    page        TEXT NOT NULL,
    position    TEXT NOT NULL,
    ratio       REAL NOT NULL,
    tol_hz      REAL NOT NULL,
    tube_code   TEXT,
    UNIQUE (page, position)
);
CREATE TABLE IF NOT EXISTS lock (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    page        TEXT NOT NULL,
    position    TEXT NOT NULL,
    tube_code   TEXT NOT NULL,
    locked_len  REAL NOT NULL,
    locked_freq REAL NOT NULL,
    UNIQUE (page, position),
    UNIQUE (page, tube_code)
);
CREATE TABLE IF NOT EXISTS bench (
    page        TEXT PRIMARY KEY,
    base_tube   TEXT
);
CREATE TABLE IF NOT EXISTS run (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    page        TEXT NOT NULL,
    created     TEXT NOT NULL,
    ok          INTEGER NOT NULL,
    message     TEXT NOT NULL,
    base_tube   TEXT,
    total_cut   INTEGER,
    payload     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tube_page ON tube(page);
CREATE INDEX IF NOT EXISTS idx_voice_page ON voice(page);
CREATE INDEX IF NOT EXISTS idx_lock_page ON lock(page);
CREATE INDEX IF NOT EXISTS idx_run_page ON run(page, id);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"], timeout=5.0)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        # Two bench windows may write at once; wait for the other writer's
        # lock instead of failing instantly with "database is locked".
        g.db.execute("PRAGMA busy_timeout = 5000")
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = get_db()
    db.executescript(SCHEMA)
    db.commit()


def init_app(app):
    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()


# ---------------------------------------------------------------- data access

def load_page(page):
    """Return dict with tubes, voices, locks for a page."""
    db = get_db()
    tubes = [
        dict(r) for r in db.execute(
            "SELECT code, length_mm, freq_hz, cut_max_mm FROM tube "
            "WHERE page = ? ORDER BY id", (page,)
        )
    ]
    voices = [
        dict(r) for r in db.execute(
            "SELECT position, ratio, tol_hz, tube_code FROM voice "
            "WHERE page = ? ORDER BY position", (page,)
        )
    ]
    locks = {
        r["position"]: {
            "tube_code": r["tube_code"],
            "locked_len": r["locked_len"],
            "locked_freq": r["locked_freq"],
        }
        for r in db.execute(
            "SELECT position, tube_code, locked_len, locked_freq FROM lock "
            "WHERE page = ?", (page,)
        )
    }
    latest = db.execute(
        "SELECT * FROM run WHERE page = ? ORDER BY id DESC LIMIT 1", (page,)
    ).fetchone()
    latest = _run_row(latest) if latest else None
    bench = db.execute(
        "SELECT base_tube FROM bench WHERE page = ?", (page,)
    ).fetchone()
    base_tube = bench["base_tube"] if bench else None
    return {
        "tubes": tubes,
        "voices": voices,
        "locks": locks,
        "latest": latest,
        "base_tube": base_tube,
    }


def _run_row(row):
    out = dict(row)
    out["ok"] = bool(out["ok"])
    try:
        out["payload"] = json.loads(out["payload"] or "{}")
    except json.JSONDecodeError:
        out["payload"] = {}
    return out


def save_measurements(page, tubes, voices, base_tube=None):
    """Replace a page's tubes and voices atomically; locks are kept.

    Lock rows are deliberately *not* rewritten here: a lock is an assertion
    about a physical tube at a moment in time, and the solver compares its
    recorded measurement against the latest one to detect staleness.
    """
    db = get_db()
    with db:
        db.execute("DELETE FROM tube WHERE page = ?", (page,))
        db.execute("DELETE FROM voice WHERE page = ?", (page,))
        db.executemany(
            "INSERT INTO tube (page, code, length_mm, freq_hz, cut_max_mm) "
            "VALUES (?,?,?,?,?)",
            [
                (page, t["code"], t["length_mm"], t["freq_hz"], int(t["cut_max_mm"]))
                for t in tubes
            ],
        )
        db.executemany(
            "INSERT INTO voice (page, position, ratio, tol_hz, tube_code) "
            "VALUES (?,?,?,?,?)",
            [
                (page, v["position"], v["ratio"], v["tol_hz"], None)
                for v in voices
            ],
        )
        if base_tube:
            db.execute(
                "INSERT INTO bench (page, base_tube) VALUES (?, ?) "
                "ON CONFLICT(page) DO UPDATE SET base_tube = excluded.base_tube",
                (page, base_tube),
            )


def save_measurements_with_lock(
    page, tubes, voices, base_tube, position, tube_code, locked_len, locked_freq
):
    """Replace tubes/voices and insert the new lock in one transaction.

    A lock submit must book the whole group (tube table, voice table, base
    tube and the new lock) atomically: if another window won the lock first,
    the UNIQUE constraint rolls the whole transaction back, so the rejected
    form neither rewrites the ledger nor touches the archived suggestion.
    Raises ValueError on a duplicate voice/tube lock.
    """
    db = get_db()
    try:
        with db:
            db.execute("DELETE FROM tube WHERE page = ?", (page,))
            db.execute("DELETE FROM voice WHERE page = ?", (page,))
            db.executemany(
                "INSERT INTO tube (page, code, length_mm, freq_hz, cut_max_mm) "
                "VALUES (?,?,?,?,?)",
                [
                    (page, t["code"], t["length_mm"], t["freq_hz"], int(t["cut_max_mm"]))
                    for t in tubes
                ],
            )
            db.executemany(
                "INSERT INTO voice (page, position, ratio, tol_hz, tube_code) "
                "VALUES (?,?,?,?,?)",
                [
                    (page, v["position"], v["ratio"], v["tol_hz"], None)
                    for v in voices
                ],
            )
            if base_tube:
                db.execute(
                    "INSERT INTO bench (page, base_tube) VALUES (?, ?) "
                    "ON CONFLICT(page) DO UPDATE SET base_tube = excluded.base_tube",
                    (page, base_tube),
                )
            db.execute(
                "INSERT INTO lock (page, position, tube_code, locked_len, locked_freq) "
                "VALUES (?,?,?,?,?)",
                (page, position, tube_code, locked_len, locked_freq),
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("该声部已有锁定，或该管已锁在别的声部") from exc


def set_assignments(page, assignments):
    """Record a voice -> tube plan; pass None assignments to withdraw it."""
    db = get_db()
    with db:
        db.execute("UPDATE voice SET tube_code = NULL WHERE page = ?", (page,))
        if assignments:
            for a in assignments:
                db.execute(
                    "UPDATE voice SET tube_code = ? WHERE page = ? AND position = ?",
                    (a["tube_code"], page, a["position"]),
                )


def remove_lock(page, position):
    db = get_db()
    with db:
        db.execute(
            "DELETE FROM lock WHERE page = ? AND position = ?", (page, position)
        )


def reset_page(page):
    """Wipe a page's measurements, voices, locks and suggestion history."""
    db = get_db()
    with db:
        db.execute("DELETE FROM tube WHERE page = ?", (page,))
        db.execute("DELETE FROM voice WHERE page = ?", (page,))
        db.execute("DELETE FROM lock WHERE page = ?", (page,))
        db.execute("DELETE FROM run WHERE page = ?", (page,))
        db.execute("DELETE FROM bench WHERE page = ?", (page,))


def save_suggestion(page, solution, snapshot=None):
    """Archive one solve attempt; `payload` holds the full plan.

    `snapshot` is the input the plan was solved against (tubes, voices, base
    tube and the locks in force); later lock/unlock actions compare it with
    the current ledger to decide whether an archived plan can be carried over
    unchanged.
    """
    db = get_db()
    created = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payload = {
        "assignments": solution.assignments if solution.ok else [],
        "message": solution.message,
    }
    if snapshot is not None:
        payload["snapshot"] = snapshot
    with db:
        db.execute(
            "INSERT INTO run (page, created, ok, message, base_tube, total_cut, payload) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                page,
                created,
                1 if solution.ok else 0,
                solution.message,
                solution.base_tube,
                solution.total_cut,
                json.dumps(payload, ensure_ascii=False),
            ),
        )
    return created
