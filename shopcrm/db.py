"""SQLite store. One file on the shop's own computer; never commit it (it holds customer chats).

Money facts are kept apart so a POS can read them later without parsing chats:
  installments  one row per customer: the shop's card (item, price, paid, balance, period)
  payments      each time the shop's running total went up (amount = the increase)
  slips         customer pictures sent while paying; the picture itself stays on Instagram

Chats are kept here in full, temporarily, so the AI can read them (the shop can clear them from the page).
Per chat: synced = newest messages caught up, history_done = reached the first message,
older_cursor = where reading older pages carries on.
"""
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (id TEXT PRIMARY KEY, name TEXT, username TEXT, pic TEXT, scanned_at TEXT,
  history_done INTEGER DEFAULT 0, older_cursor TEXT, synced INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY, customer_id TEXT, from_shop INTEGER, text TEXT, link TEXT, at TEXT, source TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS posts (
  id TEXT PRIMARY KEY, url TEXT, caption TEXT, at TEXT, likes INTEGER, comments INTEGER);
CREATE TABLE IF NOT EXISTS comments (id TEXT PRIMARY KEY, post_id TEXT, username TEXT, text TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS labels (customer_id TEXT PRIMARY KEY, stage TEXT, note TEXT, by TEXT, at TEXT, unsure INTEGER DEFAULT 0, extra TEXT);
CREATE TABLE IF NOT EXISTS installments (
  customer_id TEXT PRIMARY KEY, item TEXT, price INTEGER, paid INTEGER, balance INTEGER,
  start TEXT, end TEXT, every TEXT, min_amount INTEGER, card TEXT, card_at TEXT, last_paid_at TEXT, forfeited INTEGER, balance_at TEXT);
CREATE TABLE IF NOT EXISTS payments (
  id TEXT PRIMARY KEY, customer_id TEXT, at TEXT, item TEXT, paid_total INTEGER, amount INTEGER, slip_id TEXT);
CREATE TABLE IF NOT EXISTS slips (id TEXT PRIMARY KEY, customer_id TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS ai_queue (customer_id TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS custom_stages (key TEXT PRIMARY KEY, label TEXT, grp TEXT, at TEXT);
-- a balance the shop set by hand (kept apart from what is read from the chat, so reading again never undoes it)
CREATE TABLE IF NOT EXISTS balance_set (customer_id TEXT PRIMARY KEY, balance INTEGER, price INTEGER, item TEXT, at TEXT);
"""
# shop.db files from the first version: columns to add, and old stage keys -> new ones
ADDED = {"customers": ["username TEXT", "pic TEXT", "scanned_at TEXT", "history_done INTEGER DEFAULT 0", "older_cursor TEXT", "synced INTEGER DEFAULT 0"],
         "messages": ["kind TEXT"], "labels": ["unsure INTEGER DEFAULT 0", "extra TEXT"], "installments": ["balance_at TEXT"]}
OLD_STAGES = {"bought": "done", "deciding": "interested", "went_quiet": "interested", "other": "not_bought"}


def connect(path: str) -> sqlite3.Connection:
    """Open the store. Call migrate(path) once at startup first; this only creates missing tables."""
    db = sqlite3.connect(path, check_same_thread=False, timeout=10)  # the web server opens one per request
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def migrate(path: str) -> str | None:
    """Run once at startup, before any request. Copies an old file aside before changing it.
    Returns the backup path, if one was made."""
    backup = None
    if Path(path).exists() and Path(path).stat().st_size:
        with closing(sqlite3.connect(path)) as db:
            old = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            have = {t: {r[1] for r in db.execute(f"PRAGMA table_info({t})")} for t in ADDED if t in old}
        if "overrides" in old or any(c.split()[0] not in have[t] for t in have for c in ADDED[t]):
            backup = f"{path}.bak-{datetime.now():%Y%m%d-%H%M%S}"
            shutil.copy2(path, backup)
    with closing(connect(path)) as db:
        for table, cols in ADDED.items():
            have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            for col in cols:
                if col.split()[0] not in have:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
                    if col.startswith("synced"):  # stored chats came from inbox pages, so their newest part is there
                        db.execute("UPDATE customers SET synced=1")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='overrides'").fetchone():  # stages set by hand in v1
            for cid, stage in db.execute("SELECT customer_id, stage FROM overrides").fetchall():
                db.execute("INSERT OR IGNORE INTO labels (customer_id, stage, note, by, at) VALUES (?, ?, '', 'manual', '')", (cid, OLD_STAGES.get(stage, stage)))
            db.execute("DROP TABLE overrides")
        db.commit()
    return backup


def save(db: sqlite3.Connection, table: str, rows: list[dict]) -> int:
    """Insert or replace whole rows. Use save_customers / save_messages for those two tables."""
    if not rows:
        return 0
    cols = list(rows[0])
    db.executemany(
        f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [tuple(r[c] for c in cols) for r in rows],
    )
    db.commit()
    return len(rows)


def _upsert(db, table: str, rows: list[dict], keep: list[str]) -> int:
    """Insert, or update; for columns in keep, NULL in the new row leaves what is stored."""
    if not rows:
        return 0
    cols = list(rows[0])
    sets = ",".join(f"{c}=COALESCE(excluded.{c}, {c})" if c in keep else f"{c}=excluded.{c}" for c in cols if c != "id")
    db.executemany(
        f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) ON CONFLICT(id) DO UPDATE SET {sets}",
        [tuple(r.get(c) for c in cols) for r in rows],
    )
    db.commit()
    return len(rows)


def save_customers(db, rows: list[dict]) -> int:
    return _upsert(db, "customers", [{"id": r["id"], "name": r["name"], "username": r.get("username"), "pic": r.get("pic")} for r in rows], ["username", "pic"])


def save_messages(db, rows: list[dict]) -> int:
    cols = ["id", "customer_id", "from_shop", "text", "link", "at", "source", "kind"]
    return _upsert(db, "messages", [{c: r.get(c) for c in cols} for r in rows], ["kind", "link"])


def clear_chats(db) -> int:
    """Forget stored chat history, keeping each chat's newest 20 messages so the list still works.
    History is fetched again by the next all-chats run. Money facts and labels stay."""
    n = db.execute("DELETE FROM messages WHERE id NOT IN (SELECT id FROM (SELECT id, ROW_NUMBER() OVER "
                   "(PARTITION BY customer_id ORDER BY at DESC) AS n FROM messages) WHERE n <= 20)").rowcount
    db.execute("UPDATE customers SET history_done=0, older_cursor=NULL")
    db.commit()
    return n


def save_ledger(db, customer_id: str, found: dict) -> None:
    """Replace one customer's derived money facts (from ledger.scan). Shop-set every/min_amount survive."""
    kept = db.execute("SELECT every, min_amount FROM installments WHERE customer_id=?", (customer_id,)).fetchone()
    for table in ("installments", "payments", "slips"):
        db.execute(f"DELETE FROM {table} WHERE customer_id=?", (customer_id,))
    inst = found["installment"]
    if inst:
        if kept:  # what the shop set wins over the card's "รายอาทิตย์"; nothing set keeps the card's
            inst = inst | {k: kept[k] for k in ("every", "min_amount") if kept[k] is not None}
        save(db, "installments", [inst | {"forfeited": int(found["forfeited"])}])
    save(db, "payments", found["payments"])
    save(db, "slips", found["slips"])
    db.commit()
