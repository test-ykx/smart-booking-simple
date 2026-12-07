import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

FLAG = "ENABLE_URGENT_PREEMPT"
CAMPUS_TIMEZONE = timezone(timedelta(hours=8))

VENUES = (
    (1, "行政楼301会议室", "会议室", "行政楼 301", 24),
    (2, "AI实训室A", "实训室", "实训楼 A 区", 48),
    (3, "学术报告厅", "报告厅", "图书馆一层", 180),
    (4, "创新研讨室", "研讨室", "创新中心 202", 20),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS venues (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    location TEXT NOT NULL,
    capacity INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS feature_flags (
    name TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('off', 'canary', 'all'))
);
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venue_id INTEGER NOT NULL REFERENCES venues(id),
    date TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL CHECK (start < end),
    title TEXT NOT NULL,
    organizer TEXT NOT NULL,
    priority TEXT NOT NULL CHECK (priority IN ('normal', 'urgent')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled', 'preempted')),
    preempt_reason TEXT,
    preempted_by INTEGER REFERENCES bookings(id),
    demo_key TEXT,
    UNIQUE (date, demo_key)
);
CREATE INDEX IF NOT EXISTS booking_schedule ON bookings (venue_id, date, status, start);
"""


def campus_today():
    return datetime.now(CAMPUS_TIMEZONE).date()


@contextmanager
def connect(path: Path, *, write: bool = False):
    connection = sqlite3.connect(path, timeout=10, isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if write:
            connection.execute("BEGIN IMMEDIATE")
        yield connection
        if write:
            connection.commit()
    finally:
        connection.close()


def active_schedule(connection, venue_id, date):
    return connection.execute(
        """SELECT * FROM bookings
           WHERE venue_id = ? AND date = ? AND status = 'active'
           ORDER BY start, end, id""",
        (venue_id, date),
    ).fetchall()


def to_minutes(clock):
    hours, minutes = map(int, clock.split(":"))
    return hours * 60 + minutes


def to_clock(minutes):
    hours, minute = divmod(minutes, 60)
    return f"{hours:02d}:{minute:02d}"


def available_slots(schedule, start, end):
    """Find up to three equal-length alternatives nearest the requested start."""
    requested = to_minutes(start)
    duration = to_minutes(end) - requested
    candidates = set()
    free_from = 0
    busy_times = [(to_minutes(row["start"]), to_minutes(row["end"])) for row in schedule]
    for occupied_from, occupied_until in [*busy_times, (23 * 60 + 59, 23 * 60 + 59)]:
        last_start = occupied_from - duration
        if last_start >= free_from:
            nearest = min(max(requested, free_from), last_start)
            for offset in (0, -30, 30, -60, 60):
                candidate = nearest + offset
                if free_from <= candidate <= last_start:
                    candidates.add(candidate)
        free_from = max(free_from, occupied_until)
    ordered = sorted(candidates, key=lambda minute: (abs(minute - requested), minute < requested))
    return [{"start": to_clock(minute), "end": to_clock(minute + duration)} for minute in ordered[:3]]


def initialize(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as connection:
        connection.executescript(SCHEMA)

    day = campus_today().isoformat()
    demos = (
        ("teaching", 1, "10:00", "11:00", "教学工作例会", "教务处"),
        ("training", 2, "14:00", "15:30", "机器学习实训", "人工智能学院"),
    )
    with connect(path, write=True) as connection:
        connection.executemany("INSERT OR IGNORE INTO venues VALUES (?, ?, ?, ?, ?)", VENUES)
        connection.execute("INSERT OR IGNORE INTO feature_flags VALUES (?, 'off')", (FLAG,))
        for key, venue_id, start, end, title, organizer in demos:
            seeded = connection.execute(
                "SELECT 1 FROM bookings WHERE date = ? AND demo_key = ?", (day, key)
            ).fetchone()
            if seeded:
                continue
            slots = available_slots(active_schedule(connection, venue_id, day), start, end)
            if slots:
                slot = slots[0]
                connection.execute(
                    """INSERT INTO bookings (venue_id, date, start, end, title, organizer, priority, demo_key)
                       VALUES (?, ?, ?, ?, ?, ?, 'normal', ?)""",
                    (venue_id, day, slot["start"], slot["end"], title, organizer, key),
                )
