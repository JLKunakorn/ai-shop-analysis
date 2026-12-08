"""
Local web app: `python -m shopcrm web`. One page plus a small JSON API, standard library only.
Runs on the shop's computer; phones on the same Wi-Fi open the printed address. Every API call needs the PIN.
"""
import csv
import io
import json
import logging
import random
import re
import os
import secrets
import socket
import tempfile
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import core
from . import db as store
from . import ig_fetch as ig
from . import autoai
from . import ledger
from . import pictures
from . import profile
from . import tunnel
from collections import Counter

from .classify import GROUPS

UNSORTED = core.UNSORTED

PAGE = Path(__file__).with_name("web.html")
TERMS = Path(__file__).parent.parent / "TERMS.th.md"
ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" rx="6" fill="#ff5fa2"/><g fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" transform="translate(3 3) scale(.75)"><path d="M4 5h16v11H9l-5 4z"/><path d="M8 9h8M8 12h5"/></g></svg>'
DEFAULT_NAME = "Api AI Shop analysis"  # the shop can rename it on the page (kv table)
PEOPLE_MAX_AGE = 60  # seconds a built customer list is reused while shop.db has not changed
MANIFEST = {"name": DEFAULT_NAME, "short_name": "AI Shop", "start_url": "/", "display": "standalone", "background_color": "#e9f4ff", "theme_color": "#ffd6ea", "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]}
MAX_UPLOAD = 500 * 1024 * 1024
MAX_FAILS, LOCK_SECONDS = 5, 60
SEND_GAP = 4  # seconds between sends; bursts are what gets accounts flagged
REMINDER_GAP = 45  # reminders go down a list, which looks like bulk sending; space them much more
THREAD_GAP = 2  # seconds between chat pages when the shop scrolls up
MAX_TEXT = 1000
LIVE_EVERY = int(os.environ.get("SHOPCRM_LIVE_SECONDS", "15"))  # seconds between inbox checks while the page is open
LIVE_IDLE = 120  # stop checking when no page has been open for this long
# seconds between IG requests while downloading pictures; the shop chose fast (about 10 minutes for all), knowing IG may
# ask to slow down or verify. The loop stops at the first such answer. Set "3,4" for a gentler pace.
PICS_GAP = tuple(float(x) for x in os.environ.get("SHOPCRM_PICS_SECONDS", "0.2,0.4").split(","))
PICS_AUTO_EVERY = 60  # seconds between looks for new customer pictures (sent in the last PICS_AUTO_DAYS) to download
from datetime import timedelta as _td
PICS_AUTO_DAYS = _td(days=3)
PICS_WORKERS = int(os.environ.get("SHOPCRM_PICS_WORKERS", "2"))  # IG requests in flight at once for pictures (1 = gentlest)
CRAWL_GAP = tuple(float(x) for x in os.environ.get("SHOPCRM_CRAWL_SECONDS", "10,20").split(","))  # seconds between crawl requests
LOGGED_OUT = ("user_has_logged_out", "login_required", "challenge_required", "checkpoint_required")


class IgError(Exception):
    """An Instagram call failed; the message is safe to show (never contains the cookie)."""


class App:
    def __init__(self, db_path: str, models_path: str, pin: str):
        self.db_path, self.models_path, self.pin = db_path, models_path, pin
        self.tokens: set[str] = set()
        self.fails, self.locked_until = 0, 0.0
        self.fetch = {"running": False, "message": ""}
        self.ig = None  # instagrapi client while connected
        self.ig_user = ""
        self.ig_lock = threading.Lock()  # instagrapi's client is not thread-safe
        self.last_send = 0.0
        self.conn = {"state": "idle", "message": "", "detail": "", "started": 0.0}  # connecting runs in the background
        self.live = {"version": 0, "last": None, "checked": 0.0}  # bumps when new messages arrive
        self.page_seen = 0.0  # last time a page asked for live updates
        self.last_thread = 0.0
        # all-chats crawl: inbox pages, then message requests, then full history of installment chats
        self.crawl = {"on": False, "phase": "", "message": "", "chats": 0, "scanned": 0, "todo": 0}
        self.catchup = None  # {"id", "cursor"} while one chat is being caught up
        self.pics = {"on": False, "message": ""}  # downloading customer pictures (resumable: what is missing is in the db)
        self.reading = {"running": False, "message": ""}  # OCR of downloaded pictures
        self.ai_auto = {"running": False, "message": ""}  # the AI check of chats with something new
        self.tunnel = None  # the Cloudflare link (tunnel.Tunnel), set by serve()
        from concurrent.futures import ThreadPoolExecutor
        self.pics_pool = ThreadPoolExecutor(max_workers=3)  # saves one page's pictures while the next page is asked for
        self.pics_inflight: set[str] = set()
        self.pics_lock = threading.Lock()
        self.cache = None  # (db mtime, built at, version, customer list)
        self.people_lock = threading.Lock()

    def db(self):
        return closing(store.connect(self.db_path))

    def people(self, db) -> list[dict]:
        return self.people_v(db)[1]

    def people_v(self, db) -> tuple[str, list[dict]]:
        """(version, customer list). Built again only when shop.db changed on disk (the AI command line writes
        it from another process too) or a minute has passed (days late move on); pages ask with the version."""
        try:
            stamp = os.stat(self.db_path).st_mtime_ns
        except OSError:
            stamp = 0
        with self.people_lock:
            if self.cache and self.cache[0] == stamp and time.time() - self.cache[1] < PEOPLE_MAX_AGE:
                return self.cache[2], self.cache[3]
            rows = core.customers(db, core.load_models(self.models_path), datetime.now(timezone.utc))
            version = f"{stamp}-{int(time.time())}"
            self.cache = (stamp, time.time(), version, rows)
            return version, rows

    def name(self, db) -> str:
        row = db.execute("SELECT v FROM kv WHERE k='app_name'").fetchone()
        return row[0] if row and row[0] else DEFAULT_NAME

    def call_ig(self, fn, *args, now=False):
        """Run one instagrapi call. Drops the session if IG logged us out, so the page asks to reconnect.
        now=True for something the shop just clicked (send, open chat): skip instagrapi's 0.5-1.5 s pause,
        which is for background requests; those keep it and their own spacing."""
        if not self.ig:
            raise IgError("ยังไม่ได้เชื่อม IG กดปุ่ม 'เชื่อม IG' ด้านบนก่อน")
        with self.ig_lock:
            cl = self.ig
            pause = getattr(cl, "delay_range", None)
            try:
                if now:
                    cl.delay_range = None
                return fn(cl, *args)
            except ValueError:
                raise
            except Exception as e:  # instagrapi raises many types
                if type(e).__name__ in ("LoginRequired", "ChallengeRequired") or any(w in str(e) for w in LOGGED_OUT):
                    self.ig = None  # stops every background request until the shop reconnects
                    self.crawl["on"] = False
                    self.conn.update(state="error", message="IG ออกจากระบบแล้ว วางคุกกี้ sessionid ใหม่ (ปุ่ม 'เชื่อม IG')")
                raise IgError(f"IG ตอบกลับ: {e}") from e
            finally:
                if now:
                    cl.delay_range = pause


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; this just picks the Wi-Fi/LAN interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class IgProgress(logging.Handler):
    """Shows what instagrapi is doing while it connects: the last API step, without query strings or bodies."""

    def __init__(self, app: "App"):
        super().__init__()
        self.app = app

    def emit(self, record):
        msg = re.sub(r"\?\S*", "", record.getMessage())  # drop query strings
        step = re.search(r"\[(\d{3})\]\s+\w+\s+https?://[^/]+(/\S*)", msg)
        detail = f"{step.group(2)} [{step.group(1)}]" if step else msg[:160]
        self.app.conn["detail"] = detail
        print(f"  [IG] {detail}", flush=True)


def run_connect(app: App, cookie: str = "") -> None:
    """Background connect with the pasted sessionid cookie, or the saved session if none is given."""
    try:
        app.conn.update(state="working", message="กำลังเชื่อม IG…", detail="", started=time.time())
        cl = ig.login_session(cookie) if cookie else ig.resume()
        if not cl:
            raise RuntimeError("เซสชันเดิมใช้ไม่ได้แล้ว วางคุกกี้ sessionid ใหม่")
        with app.ig_lock:
            app.ig, app.ig_user = cl, getattr(cl, "username", "")
        app.conn.update(state="done", message="")
    except Exception as e:  # instagrapi raises many types; messages never include the cookie
        app.conn.update(state="error", message=f"เชื่อม IG ไม่สำเร็จ: {e}")


def check_inbox(app: App) -> None:
    """Save new messages from one inbox request; bump the version so open pages refresh."""
    customers, messages = app.call_ig(ig.inbox)
    with app.db() as db:
        new = save_new(db, customers, messages, whole_page=5)
    app.live["checked"] = time.time()
    incoming = [m for m in new if not m["from_shop"]]
    if new:
        app.live["version"] += 1
    if incoming:
        last = max(incoming, key=lambda m: m["at"])
        name = next((c["name"] for c in customers if c["id"] == last["customer_id"]), "")
        app.live["last"] = {"customer_id": last["customer_id"], "name": name, "text": last["text"][:80]}


def rescan(db, customer_id: str) -> None:
    """Re-read one chat's money facts from every message stored for it (local, no IG request)."""
    msgs = [dict(m) for m in db.execute("SELECT id, from_shop, text, at, kind FROM messages WHERE customer_id=?", (customer_id,))]
    store.save_ledger(db, customer_id, ledger.scan(customer_id, msgs))


def save_new(db, customers: list[dict], messages: list[dict], whole_page: int = 0) -> list[dict]:
    """Save chats and their messages; returns the messages not seen before.
    whole_page = how many messages per chat the request asked for: a chat that got all of them new may have
    more in between, so it is marked for catching up (synced=0). Money signs re-read the ledger."""
    known = {r[0] for r in db.execute("SELECT id FROM messages WHERE id IN (%s)" % ",".join("?" * len(messages)), [m["id"] for m in messages])} if messages else set()
    had = {r[0] for r in db.execute("SELECT DISTINCT customer_id FROM messages")}
    new = [m for m in messages if m["id"] not in known]
    store.save_customers(db, customers)
    store.save_messages(db, messages)
    for c in {m["customer_id"] for m in new}:
        got = [m for m in messages if m["customer_id"] == c]
        if whole_page and len(got) < whole_page and c not in had:
            db.execute("UPDATE customers SET synced=1, history_done=1 WHERE id=?", (c,))  # the whole chat fit in one page
        elif whole_page and c in had and len(got) >= whole_page and all(m["id"] not in known for m in got):
            db.execute("UPDATE customers SET synced=0 WHERE id=?", (c,))  # maybe a gap before these
        elif c not in had:
            db.execute("UPDATE customers SET synced=1 WHERE id=?", (c,))  # newest page is what we just saved
        if any((m["from_shop"] and (ledger.parse_card(m["text"]) or ledger.parse_total(m["text"])))
               or (not m["from_shop"] and m.get("kind") in ledger.SLIP_KINDS) for m in got):
            rescan(db, c)
    db.commit()
    return new


BG_EVERY_MIN, BG_EVERY_LEAST = 5, 2  # minutes between inbox checks when no page is open (if the shop turned it on)


def bg_fetch(db) -> tuple[bool, int]:
    """(on, minutes): keep fetching new chats while no page is open, so the AI check and slips stay current."""
    m = kv(db, "bg_fetch_minutes")
    return kv(db, "bg_fetch") == "1", max(BG_EVERY_LEAST, int(m)) if m.isdigit() else BG_EVERY_MIN


def live_loop(app: App) -> None:
    """Checks the inbox every LIVE_EVERY seconds (with jitter) while connected and someone has the page open;
    with no page open, every few minutes if the shop turned that on ("ดึงแชทใหม่ตอนไม่ได้เปิดหน้าเว็บ"), else not at all."""
    last_bg = 0.0
    while True:
        time.sleep(LIVE_EVERY + random.uniform(-2, 3))
        if not app.ig or app.fetch["running"]:
            continue
        if time.time() - app.page_seen >= LIVE_IDLE:
            with app.db() as db:
                on, minutes = bg_fetch(db)
            if not on or time.time() - last_bg < minutes * 60 + random.uniform(0, 30):
                continue
            last_bg = time.time()
        try:
            check_inbox(app)
        except Exception as e:  # keep the loop alive; IG errors show on the page via the connection state
            print(f"  [live] {e}", flush=True)


AI_EVERY_MIN = 24 * 60  # default: the AI looks at new chats once a day; the shop can change it (kv "ai_every_minutes")
AI_EVERY_LEAST = 15  # minutes: no shorter, so free quotas last


def ai_every(db) -> int:
    v = kv(db, "ai_every_minutes")
    return max(AI_EVERY_LEAST, int(v)) if v.isdigit() else AI_EVERY_MIN


def run_ai_auto(app: App) -> None:
    """One Gemini pass over the chats that are due; the result is kept in kv so the page shows the last run."""
    try:
        with app.db() as db:
            got = autoai.run(db, core.load_models(app.models_path), lambda: datetime.now(timezone.utc),
                             report=lambda m: app.ai_auto.update(message=m))
            kv(db, "ai_auto_last", json.dumps(got | {"at": autoai.stamp(datetime.now(timezone.utc))}, ensure_ascii=False))
        app.ai_auto["message"] = (f"AI ตรวจแล้ว {got['done']} แชท (ไม่แน่ใจ {got['unsure']})"
                                  + (f" · ตรวจไม่ได้ {got['errors']}" if got["errors"] else "")
                                  + (f" · เหลือ {got['left']} แชทไว้รอบหน้า" if got["left"] else ""))
    except Exception as e:
        app.ai_auto["message"] = f"AI ตรวจไม่ได้: {e}"
    finally:
        app.ai_auto["running"] = False


def ai_auto_loop(app: App) -> None:
    """Every ai_every() minutes while the program runs and at least one AI provider is set. Nothing new = no request at all."""
    while True:
        time.sleep(60)
        if app.ai_auto["running"]:
            continue
        with app.db() as db:
            if not any(autoai.ready(p) for p in autoai.providers(db)):
                continue
            last = json.loads(kv(db, "ai_auto_last") or "{}").get("at", "")
            every = ai_every(db) * 60
        if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < every:
            continue
        app.ai_auto.update(running=True, message="AI กำลังตรวจแชทใหม่…")
        run_ai_auto(app)


def kv(db, k: str, v: str | None = None) -> str:
    if v is not None:
        db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (k, v))
        db.commit()
        return v
    row = db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return row[0] if row else ""


def crawl_step(app: App) -> bool:
    """One Instagram request. Returns False when there is nothing left to do. Everything is resumable.
    1. (crawl on) the chat list: inbox pages, then message requests (read only, never accepted)
    2. catch up chats that may have missed messages: newest pages until a message we already have
    3. (crawl on) older history of every chat, page by page, until its first message
    Messages are kept on this computer so the AI can read whole chats; only missing parts are fetched."""
    with app.db() as db:
        count = lambda sql: db.execute(sql).fetchone()[0]
        for phase, pending in (("inbox", False), ("requests", True)):
            if app.crawl["on"] and kv(db, f"crawl_{phase}_done") != "1":  # only after the shop pressed the button
                cursor = kv(db, f"crawl_{phase}_cursor")
                customers, messages, nxt = app.call_ig(ig.inbox_page, cursor, pending)
                save_new(db, customers, messages, whole_page=20)
                kv(db, f"crawl_{phase}_cursor", nxt)
                if not nxt:
                    kv(db, f"crawl_{phase}_done", "1")
                app.crawl.update(phase=phase, chats=count("SELECT COUNT(*) FROM customers"),
                                 message=f"ดึงรายชื่อแชท{'ขอข้อความ' if pending else ''}… ได้ {count('SELECT COUNT(*) FROM customers')} แชท")
                return True
        order = "ORDER BY (SELECT MAX(at) FROM messages WHERE customer_id=customers.id) DESC LIMIT 1"
        row = db.execute(f"SELECT id, name, older_cursor FROM customers WHERE id LIKE 'ig:%' AND synced=0 {order}").fetchone()
        if row:  # catching up
            c = app.catchup if app.catchup and app.catchup["id"] == row["id"] else {"id": row["id"], "cursor": ""}
            rows, older = app.call_ig(ig.thread_page, c["id"], c["cursor"])
            had = {r[0] for r in db.execute("SELECT id FROM messages WHERE customer_id=?", (c["id"],))}
            store.save_messages(db, rows)
            if not older or any(m["id"] in had for m in rows):
                db.execute("UPDATE customers SET synced=1, history_done=CASE WHEN ? THEN 1 ELSE history_done END, "
                           "older_cursor=COALESCE(older_cursor, ?) WHERE id=?", (not older, older or None, c["id"]))
                app.catchup = None
                rescan(db, c["id"])
            else:
                app.catchup = c | {"cursor": older}
            db.commit()
            app.crawl["message"] = f"ตามข้อความใหม่: {row['name']}"
            return True
        if not app.crawl["on"]:
            return False
        row = db.execute(f"SELECT id, name, older_cursor FROM customers WHERE id LIKE 'ig:%' AND history_done=0 {order}").fetchone()
        if not row:
            return False
        rows, older = app.call_ig(ig.thread_page, row["id"], row["older_cursor"] or "")
        store.save_messages(db, rows)
        db.execute("UPDATE customers SET older_cursor=?, history_done=? WHERE id=?", (older or None, int(not older), row["id"]))
        db.commit()
        if not older:
            rescan(db, row["id"])
        done, total = count("SELECT COUNT(*) FROM customers WHERE history_done=1"), count("SELECT COUNT(*) FROM customers WHERE id LIKE 'ig:%'")
        n = db.execute("SELECT COUNT(*) FROM messages WHERE customer_id=?", (row["id"],)).fetchone()[0]
        app.crawl.update(phase="history", todo=total - done, scanned=done,
                         message=f"ดึงประวัติแชทครบแล้ว {done}/{total} แชท · ตอนนี้ {row['name']} ({n} ข้อความ)")
        return True


def pics_step(app: App, db, call, since: str | None = None) -> bool:
    """One chat page (up to 100 messages) at the newest missing picture; its pictures download in the background.
    call(cid, cursor) -> (rows, older) asks IG for the page. Returns False when every customer picture is done.
    since = only pictures sent from then on (the automatic catch-up of new ones)."""
    inflight = app.pics_inflight  # picture ids being fetched (kept out of app.pics, which the page reads)
    with app.pics_lock:  # two workers: each reserves its pictures before asking IG, so they never ask for the same page
        nxt = pictures.next_page(db, skip=inflight, since=since)
        if nxt:
            inflight.update(nxt[2])
    if not nxt:
        if inflight:  # the last downloads are still running
            time.sleep(1)
            return True
        return False
    cid, cursor, wanted = nxt
    try:
        rows, _ = call(cid, cursor)
    except BaseException:
        inflight.difference_update(wanted)
        raise
    ids = {r["id"] for r in rows}
    here = [m for m in wanted if m in ids or m == wanted[0]]
    inflight.difference_update(set(wanted) - set(here))  # not on this page: still pending for a later one

    def save():  # downloads run while the next IG request goes out
        try:
            with app.db() as wdb:
                # a few new pictures are read at once; the big first download leaves reading to run_read
                read = pictures.read_slip if since and not pictures.ocr_ready() else None
                pictures.save_page(wdb, pictures.media_dir(app.db_path), cid, rows, wanted, datetime.now(timezone.utc), read)
        finally:
            inflight.difference_update(here)
    app.pics_pool.submit(save)
    p = pictures.progress(db)
    app.pics["requests"] = app.pics.get("requests", 0) + 1
    spent = time.time() - app.pics.get("started", time.time())
    left_min = p["left"] / max(1, p["ok"] + p["gone"] - app.pics.get("start_done", 0)) * spent / 60 if spent > 20 else None
    app.pics["message"] = (f"ดึงรูปแล้ว {p['ok']}/{p['total']} รูป (IG ไม่ให้ {p['gone']}) เหลือ {p['left']} · ขอ IG ไป {app.pics['requests']} ครั้ง"
                           + (f" · อีกราว {left_min:.0f} นาที" if left_min is not None else ""))
    return True


def pics_worker(app: App, n: int) -> None:
    """One of PICS_WORKERS. Worker 0 uses the app's IG client; the others each load their own client from the same
    saved session (instagrapi's client is not thread-safe). Any IG error stops every worker."""
    own = None
    last_auto = 0.0
    while True:
        if not (app.pics["on"] and app.ig):
            own = None
            if n == 0 and app.ig and time.time() - last_auto > PICS_AUTO_EVERY:  # new customer pictures come down by themselves
                last_auto = time.time()
                try:
                    since = (datetime.now(timezone.utc) - PICS_AUTO_DAYS).isoformat()
                    call = lambda cid, cur: app.call_ig(ig.thread_page, cid, cur, 20)
                    with app.db() as db:
                        for _ in range(10):  # a few chats per round, at the gentle crawl pace: not a bulk run
                            if not pictures.next_page(db, skip=app.pics_inflight, since=since):
                                break
                            pics_step(app, db, call, since)
                            time.sleep(random.uniform(*CRAWL_GAP))
                except Exception as e:
                    print(f"  [pics auto] {e}", flush=True)
            time.sleep(1)
            continue
        try:
            if n == 0:
                call = lambda cid, cur: app.call_ig(ig.thread_page, cid, cur, pictures.PAGE, now=True)  # now: no extra pause
            else:
                if own is None:
                    own = ig.new_client()
                    own.delay_range = None
                call = lambda cid, cur: ig.thread_page(own, cid, cur, pictures.PAGE)
            with app.db() as db:
                more = pics_step(app, db, call)
            if not more and app.pics["on"]:
                app.pics.update(on=False, message="ดึงรูปครบแล้ว" + ("" if pictures.ocr_ready() else " กำลังอ่านสลิปต่อ…"))
                if not pictures.ocr_ready() and not app.reading["running"]:
                    app.reading.update(running=True, message="เริ่มอ่าน…")
                    threading.Thread(target=run_read, args=(app, False), daemon=True).start()
        except Exception as e:  # IG said slow down, asked to verify, or logged out: stop at once
            if app.pics["on"]:
                app.pics.update(on=False, message=f"หยุดดึงรูป: {e} (รอสักพักแล้วกดเริ่มใหม่ จะทำต่อจากเดิม)")
            print(f"  [pics {n}] {e}", flush=True)
            own = None
            continue
        time.sleep(random.uniform(*PICS_GAP))


def run_read(app: App, again: bool) -> None:
    """Background OCR of downloaded pictures, so the page stays responsive. While pictures are still downloading
    it keeps reading the new ones, so reading ends about when downloading does."""
    try:
        n = 0
        with app.db() as db:
            while True:
                n += pictures.read_all(db, pictures.media_dir(app.db_path), again, report=lambda m: app.reading.update(message=m))
                again = False
                if not app.pics["on"] and not pictures.progress(db)["unread"]:
                    break
                time.sleep(3)
        app.reading["message"] = f"อ่านเสร็จ {n} รูป"
    except Exception as e:
        app.reading["message"] = f"อ่านไม่ได้: {e}"
    finally:
        app.reading["running"] = False


def crawl_loop(app: App) -> None:
    """Runs steps apart. The crawl button turns on the list and history parts; catching up on new
    messages also runs while the page is open. Stops on the first error."""
    while True:
        time.sleep(random.uniform(*CRAWL_GAP))
        if not app.ig or app.fetch["running"] or app.pics["on"] or not (app.crawl["on"] or time.time() - app.page_seen < LIVE_IDLE):  # pictures have the IG requests to themselves
            continue
        try:
            if not crawl_step(app) and app.crawl["on"]:
                app.crawl.update(on=False, message=f"เสร็จแล้ว: {app.crawl['chats'] or ''} ดึงครบทุกแชทแล้ว ต่อไปจะดึงเฉพาะข้อความใหม่")
        except Exception as e:
            app.crawl.update(on=False, message=f"หยุดดึง: {e} (กดเริ่มใหม่ได้ จะทำต่อจากเดิม)")
            if app.pics["on"]:
                app.pics.update(on=False, message=f"หยุดดึงรูป: {e} (กดเริ่มใหม่ได้ จะทำต่อจากเดิม)")
            print(f"  [crawl] {e}", flush=True)


def run_fetch(app: App, comments: bool = False) -> None:
    """Background job so the page stays responsive."""
    try:
        app.fetch["message"] = "กำลังเริ่ม…"
        # chats only: posts and comments are not used any more, and every skipped request is less risk for the account
        customers, messages, _, _ = app.call_ig(lambda cl: ig.fetch(cl, posts=0, comments=False, progress=lambda m: app.fetch.update(message=m)))
        with app.db() as db:
            save_new(db, customers, messages, whole_page=20)
        app.fetch["message"] = f"เสร็จแล้ว: {len(customers)} แชท"
    except Exception as e:
        app.fetch["message"] = f"ดึงไม่สำเร็จ: {e}"
    finally:
        app.fetch["running"] = False


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):  # keep customer names and URLs out of the terminal
            pass

        def send(self, code: int, body, ctype="application/json; charset=utf-8", headers=None):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode() if isinstance(body, (dict, list)) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            if "Cache-Control" not in (headers or {}):
                self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def authed(self) -> bool:
            for part in self.headers.get("Cookie", "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "shopcrm" and v in app.tokens:
                    return True
            return False

        def body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_UPLOAD:
                raise ValueError("ไฟล์ใหญ่เกินไป")
            return self.rfile.read(n)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                return self.send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if url.path == "/icon.svg":
                return self.send(200, ICON, "image/svg+xml")
            if url.path == "/terms":
                return self.send(200, TERMS.read_text(encoding="utf-8"), "text/plain; charset=utf-8")
            if url.path == "/manifest.webmanifest":
                return self.send(200, MANIFEST, "application/manifest+json")
            if url.path == "/api/state":
                with app.db() as db:
                    return self.send(200, {"authed": self.authed(), "name": app.name(db)})
            if not self.authed():
                return self.send(401, {"error": "ใส่ PIN ก่อน"})
            q = parse_qs(url.query)
            with app.db() as db:
                if url.path == "/api/summary":
                    version, people = app.people_v(db)
                    return self.send(200, {
                        "v": version,
                        "name": app.name(db),
                        "stages": {UNSORTED: {"label": core.stage_labels()[UNSORTED], "group": "review", "custom": False}} | core.stages(db),
                        "counts": dict(Counter(k for p in people for k in {p["stage"], *p["extra"]})),
                        "paid_to": dict(Counter(n for p in people for n in p["receivers"])),
                        "groups": GROUPS,
                        "shop": profile.get(db), "shop_types": {k: v["name"] for k, v in profile.PROFILES.items()},
                        "installment": sum(p["installment"] for p in people),
                        "overdue": sum(p["overdue"] for p in people),
                        "chased": sum(p["chased"] for p in people),
                        "slips": sum(bool(p["slips"]) for p in people),
                        "unsure": sum(p["unsure"] for p in people),
                        "ai_queue": sum(p["ai_queued"] for p in people),
                        "crawl": app.crawl,
                        "total": len(people),
                        "fetch": app.fetch,
                        "ig": {"connected": bool(app.ig), "user": app.ig_user},
                        "phone_url": f"http://{lan_ip()}:{self.server.server_address[1]}",
                    })
                if url.path == "/api/customers":  # ?v=<version the page has>: unchanged lists are not sent again
                    version, people = app.people_v(db)
                    if q.get("v", [""])[0] == version:
                        return self.send(200, {"v": version, "same": True})
                    return self.send(200, {"v": version, "people": people})
                if url.path == "/api/messages":  # the whole stored chat, from the first message, with slip guesses marked
                    cid = q.get("id", [""])[0]
                    rows = [dict(r) for r in db.execute("SELECT id, text, from_shop, link, at, kind FROM messages WHERE customer_id=? ORDER BY at", (cid,))]
                    slips = {s["id"]: s["why"] for s in ledger.find_slips(rows)}
                    pictures.ensure(db)
                    pics = {r["message_id"]: {"pic": r["status"] == "ok", "is_slip": r["is_slip"], "amount": r["amount"], "receiver": r["receiver"]}
                            for r in db.execute("SELECT message_id, status, is_slip, amount, receiver FROM pictures WHERE customer_id=?", (cid,))}
                    return self.send(200, [r | ({"slip": slips[r["id"]]} if r["id"] in slips else {}) | pics.get(r["id"], {}) for r in rows])
                if url.path == "/api/ledger":  # one customer's payments and slips, kept apart
                    cid = q.get("id", [""])[0]
                    return self.send(200, {
                        "payments": [dict(r) for r in db.execute("SELECT at, item, paid_total, amount, slip_id FROM payments WHERE customer_id=? ORDER BY at", (cid,))],
                        "slips": [dict(r) for r in db.execute("SELECT id, at FROM slips WHERE customer_id=? ORDER BY at", (cid,))],
                        "history_done": bool((db.execute("SELECT history_done FROM customers WHERE id=?", (cid,)).fetchone() or [0])[0]),
                    })
                if url.path == "/api/fetch":
                    return self.send(200, app.fetch)
                if url.path == "/api/live":
                    app.page_seen = time.time()
                    return self.send(200, app.live | {"connected": bool(app.ig), "every": LIVE_EVERY, "crawl": app.crawl, "pics": app.pics, "reading": app.reading,
                                                      "message": app.conn["message"] if app.conn["state"] == "error" else ""})
                if url.path == "/api/ig/connect":
                    return self.send(200, app.conn | {"connected": bool(app.ig), "user": app.ig_user, "seconds": int(time.time() - app.conn["started"]) if app.conn["started"] else 0})
                if url.path == "/api/ai/auto":  # the daily AI check: providers (no keys), chats waiting, last run
                    ps = autoai.providers(db)
                    return self.send(200, app.ai_auto | {"providers": [autoai.public(p) for p in ps], "ready": sum(map(autoai.ready, ps)), "every": ai_every(db),
                                                         "due": len(autoai.due(db)), "last": json.loads(kv(db, "ai_auto_last") or "{}")})
                if url.path == "/api/bgfetch":  # keep fetching new chats with no page open: on?, every how many minutes
                    on, minutes = bg_fetch(db)
                    return self.send(200, {"on": on, "minutes": minutes, "least": BG_EVERY_LEAST})
                if url.path == "/api/online":  # the Cloudflare link: running?, address, start it with the program?
                    t = app.tunnel or tunnel.Tunnel(0)
                    return self.send(200, t.state | {"auto": kv(db, "online_auto") == "1", "installed": bool(tunnel.binary()),
                                                     "pin_ok": len(app.pin) >= tunnel.MIN_PIN, "min_pin": tunnel.MIN_PIN})
                if url.path == "/api/pics":  # picture download and slip reading, and the shop's receivers
                    return self.send(200, {"progress": pictures.progress(db), "pics": app.pics, "reading": app.reading,
                                           "receivers": pictures.receivers(db)})
                if url.path == "/media":  # one downloaded chat picture, behind the PIN like everything else
                    pictures.ensure(db)
                    row = db.execute("SELECT file FROM pictures WHERE message_id=? AND status='ok'", (q.get("id", [""])[0],)).fetchone()
                    folder = pictures.media_dir(app.db_path)
                    path = (folder / row[0]).resolve() if row else None
                    if not path or folder not in path.parents or not path.exists():
                        return self.send(404, {"error": "ไม่มีรูปนี้ในเครื่อง"})
                    return self.send(200, path.read_bytes(), "image/jpeg", {"Cache-Control": "private, max-age=86400"})
                if url.path in ("/api/slips", "/slips.csv"):  # payment slips of every stored chat, for one year
                    year = q.get("year", [""])[0]
                    report = core.slips_by_year(db, int(year) if year.isdigit() else None)
                    if url.path == "/api/slips":
                        return self.send(200, report)
                    out = io.StringIO()
                    w = csv.writer(out)
                    w.writerow(core.SLIP_CSV_HEADER)
                    w.writerows(core.slip_csv_rows(report))
                    name = f"slips-{report['year'] or 'all'}.csv"
                    return self.send(200, ("﻿" + out.getvalue()).encode(), "text/csv; charset=utf-8", {"Content-Disposition": f'attachment; filename="{name}"'})
                if url.path == "/customers.csv":
                    out = io.StringIO()
                    w = csv.writer(out)
                    w.writerow(core.CSV_HEADER)
                    w.writerows(core.csv_rows(app.people(db), core.stage_labels(db)))
                    return self.send(200, ("﻿" + out.getvalue()).encode(), "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="customers.csv"'})
            self.send(404, {"error": "not found"})

        def do_POST(self):
            url = urlparse(self.path)
            path = url.path
            try:
                if path == "/api/login":
                    return self.login()
                if not self.authed():
                    return self.send(401, {"error": "ใส่ PIN ก่อน"})
                if path == "/api/import":
                    return self.import_zip()
                d = json.loads(self.body() or b"{}")
                if path == "/api/stage":  # set by the shop; stage "" = back to automatic, no "stage" key = only the note
                    note = d.get("note")  # "stages": every ticked stage, main one first ([] = back to automatic)
                    stage, extra = ((d["stage"] or None) if "stage" in d else core.KEEP), None
                    if isinstance(d.get("stages"), list):
                        ticked = [str(k) for k in d["stages"]]
                        stage, extra = (ticked[0] if ticked else None), ticked[1:]
                    with app.db() as db:
                        core.set_label(db, d["id"], stage, str(note)[:300] if note is not None else None, "manual",
                                       datetime.now(timezone.utc), extra=extra)
                    return self.send(200, {"ok": True})
                if path == "/api/stages":  # the shop's own stages: {label, group} adds, {key, label} renames, {key, delete} removes
                    now = datetime.now(timezone.utc)
                    with app.db() as db:
                        if d.get("delete"):
                            return self.send(200, {"moved": core.delete_stage(db, str(d.get("key", "")))})
                        if d.get("key"):
                            core.rename_stage(db, str(d["key"]), str(d.get("label", "")))
                            return self.send(200, {"key": d["key"]})
                        return self.send(200, {"key": core.add_stage(db, str(d.get("label", "")), str(d.get("group", "")), now)})
                if path == "/api/pics":  # start or stop downloading customer pictures (in the background, resumable)
                    if d.get("on") and not app.ig:
                        raise IgError("ยังไม่ได้เชื่อม IG")
                    if d.get("on"):
                        with app.db() as db:
                            p = pictures.progress(db)
                        app.pics.update(on=True, started=time.time(), requests=0, start_done=p["ok"] + p["gone"],
                                        message="เริ่มดึงรูปแล้ว (เร็ว: ขอ IG ราวครั้งละ 1 วินาที หยุดเองถ้า IG เตือน)")
                        if not pictures.ocr_ready() and not app.reading["running"]:  # read slips while they arrive
                            app.reading.update(running=True, message="อ่านสลิประหว่างดึงรูป…")
                            threading.Thread(target=run_read, args=(app, False), daemon=True).start()
                    else:
                        app.pics.update(on=False, message="หยุดดึงรูปแล้ว กดเริ่มใหม่ได้ จะทำต่อจากเดิม")
                    return self.send(200, app.pics)
                if path == "/api/pics/read":  # OCR the downloaded pictures: slip or not, amount, date, receiver
                    why = pictures.ocr_ready()
                    if why:
                        raise ValueError(why)
                    if not app.reading["running"]:
                        app.reading.update(running=True, message="เริ่มอ่าน…")
                        threading.Thread(target=run_read, args=(app, bool(d.get("again"))), daemon=True).start()
                    return self.send(200, app.reading)
                if path == "/api/slips/check":  # the shop looked at a slip: {id, receiver (name | "-" not the shop's | "!" not a slip | null), amount}
                    rec = d.get("receiver")
                    amt = d.get("amount")
                    amt = float(str(amt).replace(",", "")) if amt not in (None, "") else None
                    with app.db() as db:
                        if rec not in (None, core.NOT_SHOP, core.NOT_SLIP) and rec not in [p["name"] for p in pictures.receivers(db)]:
                            raise ValueError("ไม่มีผู้รับชื่อนี้ เพิ่มชื่อในผู้รับเงินของร้านก่อน")
                        if d.get("undo"):
                            db.execute("UPDATE pictures SET checked_receiver=NULL, checked_amount=NULL, checked_at=NULL WHERE message_id=?", (d["id"],))
                            db.commit()
                        else:
                            pictures.set_check(db, str(d["id"]), rec, amt, datetime.now(timezone.utc))
                    return self.send(200, {"ok": True})
                if path == "/api/receivers":  # the shop's people who receive transfers: [{name, match: [words on their slips]}]
                    with app.db() as db:
                        return self.send(200, {"receivers": pictures.set_receivers(db, list(d.get("people", [])))})
                if path == "/api/name":  # the program's name on the page; shared by every device
                    name = " ".join(str(d.get("name", "")).split())[:60]
                    with app.db() as db:
                        db.execute("INSERT OR REPLACE INTO kv VALUES ('app_name', ?)", (name,))
                        db.commit()
                        return self.send(200, {"name": app.name(db)})
                if path == "/api/ai/queue":  # "ให้ AI จัดประเภท": the AI check (or an AI agent via `shopcrm ai list --queue`) picks these up
                    with app.db() as db:
                        ids = [i for (i,) in db.execute("SELECT id FROM customers")] if d.get("all") else list(d.get("ids", []))
                        now = datetime.now(timezone.utc).isoformat()
                        db.executemany("INSERT OR REPLACE INTO ai_queue VALUES (?, ?)", [(i, now) for i in ids])
                        db.commit()
                    return self.send(200, {"queued": len(ids)})
                if path == "/api/plan":  # how often this customer pays and the least per time; set by the shop
                    every = d.get("every") if d.get("every") in ledger.PERIOD_DAYS else None
                    least = int(d["min_amount"]) if str(d.get("min_amount") or "").isdigit() else None
                    with app.db() as db:
                        db.execute("UPDATE installments SET every=?, min_amount=? WHERE customer_id=?", (every, least, d["id"]))
                        db.commit()
                    return self.send(200, {"ok": True})
                if path == "/api/profile":  # what kind of shop: changes the AI's instructions and a few stage names
                    with app.db() as db:
                        return self.send(200, profile.save(db, str(d.get("type", "")), str(d.get("about", ""))))
                if path == "/api/online":  # {on}: open or close the Cloudflare link; {auto}: open it whenever the program starts
                    if not app.tunnel:
                        raise ValueError("เปิดออนไลน์ได้เฉพาะตอนรันด้วยคำสั่ง web")
                    if "auto" in d:
                        with app.db() as db:
                            kv(db, "online_auto", "1" if d["auto"] else "0")
                    if "on" in d:
                        (app.tunnel.start(app.pin) if d["on"] else app.tunnel.stop())
                    return self.send(200, app.tunnel.state)
                if path == "/api/bgfetch":  # {on, minutes}
                    m = int(d.get("minutes") or BG_EVERY_MIN)
                    if m < BG_EVERY_LEAST:
                        raise ValueError(f"ตั้งได้ไม่ต่ำกว่า {BG_EVERY_LEAST} นาที เพื่อไม่ให้ขอ IG ถี่เกินไป")
                    with app.db() as db:
                        kv(db, "bg_fetch", "1" if d.get("on") else "0")
                        kv(db, "bg_fetch_minutes", str(m))
                        on, minutes = bg_fetch(db)
                    return self.send(200, {"on": on, "minutes": minutes})
                if path == "/api/ai/every":  # how often the AI check runs, in minutes
                    m = int(d.get("minutes") or 0)
                    if m < AI_EVERY_LEAST:
                        raise ValueError(f"ตั้งได้ไม่ต่ำกว่า {AI_EVERY_LEAST} นาที")
                    with app.db() as db:
                        kv(db, "ai_every_minutes", str(m))
                    return self.send(200, {"every": m})
                if path == "/api/ai/providers":  # the shop's AI providers in order: on/off, model, address, key (kept on this computer)
                    with app.db() as db:
                        return self.send(200, {"providers": [autoai.public(p) for p in autoai.save_providers(db, list(d.get("providers") or []))]})
                if path == "/api/ai/test":  # ask one provider about a made-up chat
                    with app.db() as db:
                        p = next((x for x in autoai.providers(db) if x["id"] == d.get("id")), None)
                        if not p:
                            raise ValueError("ไม่มีผู้ให้บริการนี้")
                        return self.send(200, autoai.test(p, core.stage_labels(db), shop=profile.get(db)))
                if path == "/api/ai/auto":  # run the AI check now
                    with app.db() as db:
                        if not any(autoai.ready(p) for p in autoai.providers(db)):
                            raise ValueError("ยังไม่ได้ตั้ง AI สักเจ้า: ใส่คีย์ เปิดใช้ แล้วกดบันทึกด้านล่าง")
                    if not app.ai_auto["running"]:
                        app.ai_auto.update(running=True, message="AI กำลังตรวจแชทใหม่…")
                        threading.Thread(target=run_ai_auto, args=(app,), daemon=True).start()
                    return self.send(200, app.ai_auto)
                if path == "/api/balance":  # the shop sets what is still owed: {id, balance ("" = back to the card), price?, item?}
                    num = lambda v: int(str(v).replace(",", "")) if str(v if v is not None else "").replace(",", "").isdigit() else None
                    bal = num(d.get("balance"))
                    if bal is None and str(d.get("balance") or "").strip():
                        raise ValueError("ใส่ยอดเป็นตัวเลข")
                    with app.db() as db:
                        core.set_balance(db, str(d["id"]), bal, datetime.now(timezone.utc), num(d.get("price")), str(d.get("item") or ""))
                    return self.send(200, {"ok": True})
                if path == "/api/chats/clear":  # stored history is temporary; keeps each chat's newest 20
                    if app.crawl["on"]:
                        raise ValueError("หยุดการดึงทุกแชทก่อน แล้วค่อยลบ")
                    with app.db() as db:
                        return self.send(200, {"deleted": store.clear_chats(db)})
                if path == "/api/crawl":
                    if d.get("on"):
                        if not app.ig:
                            raise IgError("ยังไม่ได้เชื่อม IG")
                        with app.db() as db:
                            if d.get("restart"):
                                db.execute("DELETE FROM kv WHERE k LIKE 'crawl_%'")
                                db.commit()
                        app.crawl.update(on=True, message=f"เริ่มแล้ว ดึงทีละนิด ห่างกันครั้งละ {CRAWL_GAP[0]:g}-{CRAWL_GAP[1]:g} วินาที")
                    else:
                        app.crawl.update(on=False, message="หยุดแล้ว กดเริ่มใหม่ได้ จะทำต่อจากเดิม")
                    return self.send(200, app.crawl)
                if path == "/api/ig/connect":
                    if app.conn["state"] == "working":
                        return self.send(409, {"error": "กำลังเชื่อมอยู่"})
                    cookie = ig.parse_sessionid(str(d.get("cookie", "")))  # reject obvious mistakes right away
                    app.conn.update(state="working", message="กำลังเชื่อม IG…")
                    threading.Thread(target=run_connect, args=(app, cookie), daemon=True).start()
                    return self.send(200, app.conn)
                if path == "/api/ig/disconnect":
                    app.ig, app.ig_user = None, ""
                    if d.get("forget"):
                        ig.SESSION.unlink(missing_ok=True)
                    return self.send(200, {"ok": True})
                if path == "/api/fetch":
                    if not app.ig:
                        raise IgError("ยังไม่ได้เชื่อม IG")
                    if app.fetch["running"]:
                        return self.send(409, {"error": "กำลังดึงอยู่"})
                    app.fetch.update(running=True, message="เริ่ม…")
                    threading.Thread(target=run_fetch, args=(app, bool(d.get("comments"))), daemon=True).start()
                    return self.send(200, app.fetch)
                if path == "/api/ig/thread":  # shown on the page, never stored
                    if d.get("cursor"):  # only scrolling back is limited; opening a chat always works
                        wait = THREAD_GAP - (time.time() - app.last_thread)
                        if wait > 0:
                            return self.send(429, {"error": "เลื่อนช้าลงนิดนึง แล้วเลื่อนขึ้นอีกครั้ง"})
                        app.last_thread = time.time()
                    rows, older = app.call_ig(ig.thread_page, d["id"], str(d.get("cursor", "")), now=True)
                    return self.send(200, {"messages": rows, "cursor": older})
                if path == "/api/ig/refresh":
                    rows = app.call_ig(ig.refresh, d["id"], now=True)
                    with app.db() as db:
                        store.save_messages(db, rows)
                    return self.send(200, {"count": len(rows)})
                if path == "/api/ig/send":
                    text = str(d.get("text", "")).strip()
                    if not text or len(text) > MAX_TEXT:
                        raise ValueError(f"ข้อความต้องมี 1–{MAX_TEXT} ตัวอักษร")
                    wait = (REMINDER_GAP if d.get("reminder") else SEND_GAP) - (time.time() - app.last_send)
                    if wait > 0:
                        return self.send(429, {"error": f"รออีก {wait:.0f} วินาทีก่อนส่งข้อความถัดไป"})
                    row = app.call_ig(ig.send, d["id"], text, now=True)
                    app.last_send = time.time()
                    with app.db() as db:
                        store.save_messages(db, [row])
                    return self.send(200, row)
                self.send(404, {"error": "not found"})
            except IgError as e:
                self.send(502, {"error": str(e)})
            except (ValueError, KeyError) as e:
                self.send(400, {"error": str(e) or "ข้อมูลไม่ถูกต้อง"})

        def login(self):
            if time.time() < app.locked_until:
                return self.send(429, {"error": "ใส่ผิดหลายครั้ง รอ 1 นาที"})
            pin = str(json.loads(self.body() or b"{}").get("pin", ""))
            if not secrets.compare_digest(pin, app.pin):
                app.fails += 1
                if app.fails >= MAX_FAILS:
                    app.fails, app.locked_until = 0, time.time() + LOCK_SECONDS
                return self.send(403, {"error": "PIN ไม่ถูก"})
            app.fails = 0
            token = secrets.token_urlsafe(32)
            app.tokens.add(token)
            self.send(200, {"ok": True}, headers={"Set-Cookie": f"shopcrm={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"})

        def import_zip(self):
            from .export_import import read_export
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
                tmp.write(self.body())
            try:
                customers, messages = read_export(tmp.name)
            finally:
                os.unlink(tmp.name)
            with app.db() as db:
                self.send(200, {"customers": store.save_customers(db, customers), "messages": store.save_messages(db, messages)})

    return Handler


def print_online(app: App, wait: int = 60) -> None:
    """Shows the Cloudflare link in the console once it is ready, with a QR code to open it on a phone."""
    for _ in range(wait):
        time.sleep(1)
        url = app.tunnel.state["url"]
        if url:
            print(f"\n  ออนไลน์แล้ว เปิดได้จากทุกที่: {url}\n  (ลิงก์เปลี่ยนทุกครั้งที่เปิดโปรแกรม อย่าส่งให้คนอื่น)", flush=True)
            try:
                import segno
                segno.make(url).terminal(compact=True)
            except ImportError:
                pass
            return
        if not app.tunnel.state["running"]:
            print(f"  เปิดออนไลน์ไม่ได้: {app.tunnel.state['message']}", flush=True)
            return
    print("  Cloudflare ยังไม่ตอบ ดูลิงก์ได้ในหน้า ข้อมูล", flush=True)


def serve(db_path: str, models_path: str, port: int, local_only: bool = False) -> None:
    pin = os.environ.get("SHOPCRM_PIN") or f"{secrets.randbelow(10**6):06d}"
    backup = store.migrate(db_path)
    if backup:
        print(f"  ปรับฐานข้อมูลเป็นรุ่นใหม่แล้ว สำรองไฟล์เดิมไว้ที่ {backup}")
    app = App(db_path, models_path, pin)
    app.tunnel = tunnel.Tunnel(port)
    import atexit
    atexit.register(app.tunnel.stop)  # the link closes with the program
    progress = IgProgress(app)
    for name in ("instagrapi", "private_request"):  # URLs and status codes only, never request bodies
        logging.getLogger(name).setLevel(logging.INFO)
        logging.getLogger(name).addHandler(progress)
    server = ThreadingHTTPServer(("127.0.0.1" if local_only else "0.0.0.0", port), make_handler(app))
    threading.Thread(target=live_loop, args=(app,), daemon=True).start()
    threading.Thread(target=crawl_loop, args=(app,), daemon=True).start()
    threading.Thread(target=ai_auto_loop, args=(app,), daemon=True).start()
    for n in range(PICS_WORKERS):
        threading.Thread(target=pics_worker, args=(app, n), daemon=True).start()
    if ig.SESSION.exists():  # reconnect from the saved session so a restart doesn't log the shop out
        threading.Thread(target=run_connect, args=(app,), daemon=True).start()
    phone = f"http://{lan_ip()}:{port}"
    print(f"\n  เปิดบนคอมนี้:   http://localhost:{port}")
    if not local_only:
        print(f"  เปิดบนมือถือ:   {phone}   (Wi-Fi เดียวกัน)")
        try:
            import segno  # optional: pip install segno
            segno.make(phone).terminal(compact=True)
        except ImportError:
            pass
    print(f"  PIN: {pin}   (ตั้งเองได้ด้วยตัวแปร SHOPCRM_PIN)\n  กด Ctrl+C เพื่อปิด\n")
    with closing(store.connect(db_path)) as db:
        auto = kv(db, "online_auto") == "1" or os.environ.get("SHOPCRM_ONLINE") == "1"  # OpenOnline.bat sets SHOPCRM_ONLINE
    if auto:  # "เปิดออนไลน์อัตโนมัติ": the link opens with the program; the page shows it once Cloudflare answers
        try:
            app.tunnel.start(pin)
            print("  กำลังเปิดลิงก์ออนไลน์ (Cloudflare)…", flush=True)
            threading.Thread(target=print_online, args=(app,), daemon=True).start()
        except ValueError as e:
            print(f"  เปิดออนไลน์ไม่ได้: {e}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
