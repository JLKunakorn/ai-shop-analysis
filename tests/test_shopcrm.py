"""Runs on made-up data only. python -m unittest"""
import io
import urllib.parse
import json
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shopcrm.__main__ import main
from shopcrm.classify import budget, classify, find_models
from shopcrm.export_import import fix_text, read_export

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
MODELS = ["Sony A7 IV", "Fujifilm X-T5", "Nikon Zf"]


def garble(s: str) -> str:
    """What Instagram's export does to Thai text."""
    return s.encode("utf-8").decode("latin-1")


def msg(text, shop=False, days_ago=1):
    return {"text": text, "from_shop": int(shop), "at": (NOW - timedelta(days=days_ago)).isoformat()}


class Classify(unittest.TestCase):
    def test_models_with_or_without_brand(self):
        self.assertEqual(find_models("สนใจ a7iv กับ xt-5 ครับ", MODELS), ["Sony A7 IV", "Fujifilm X-T5"])
        self.assertEqual(find_models("zf ยังมีไหม", MODELS), [])  # too short without the brand
        self.assertEqual(find_models("nikon zf ยังมีไหม", MODELS), ["Nikon Zf"])

    def test_budget(self):
        self.assertEqual(budget(["งบ 30,000 ครับ"]), 30000)
        self.assertEqual(budget(["งบประมาณ 3 หมื่น"]), 30000)
        self.assertEqual(budget(["งบ 25k"]), 25000)
        self.assertIsNone(budget(["ราคาเท่าไหร่"]))

    def test_stages(self):
        self.assertEqual(classify([msg("สนใจ A7IV"), msg("โอนแล้วครับ")], MODELS, NOW)["stage"], "shipping")
        self.assertEqual(classify([msg("ราคาเท่าไหร่ครับ")], MODELS, NOW)["stage"], "interested")
        self.assertEqual(classify([msg("สวัสดีครับ")], MODELS, NOW)["stage"], "not_bought")
        self.assertEqual(classify([msg("มัดจำไว้ก่อนนะ โอนแล้ว")], MODELS, NOW)["stage"], "reserved")
        self.assertEqual(classify([msg("ได้รับของแล้วค่ะ")], MODELS, NOW)["stage"], "done")
        self.assertEqual(classify([msg("ได้รับของแล้ว แต่เปิดไม่ติดค่ะ")], MODELS, NOW)["stage"], "after_sale")
        self.assertEqual(classify([msg("x")], MODELS, NOW, {"balance": 300, "forfeited": 0})["stage"], "installment")
        self.assertEqual(classify([msg("x")], MODELS, NOW, {"balance": 300, "forfeited": 1})["stage"], "forfeited")
        self.assertTrue(classify([msg("ผ่อน 0% ได้ไหม")], MODELS, NOW)["installment"])
        # canned shop replies about payment and installments do not count as a sale
        r = classify([msg("ราคาเท่าไหร่"), msg("52,000 ค่ะ ผ่อน 0% ได้ โอนแล้วส่งสลิปมาได้เลยค่ะ", shop=True)], MODELS, NOW)
        self.assertEqual((r["stage"], r["installment"]), ("interested", False))
        self.assertEqual(classify([msg("ขอบคุณค่ะ"), msg("ขอบคุณที่อุดหนุนค่ะ เลขพัสดุ TH123", shop=True)], MODELS, NOW)["stage"], "shipping")
        # naive timestamps (instagrapi) mix with aware ones (export) without crashing
        naive = {"text": "สนใจ", "from_shop": 0, "at": "2026-11-30T10:00:00"}
        self.assertEqual(classify([naive, msg("ราคา")], MODELS, NOW)["stage"], "interested")
        # the shop saying "สนใจ" does not make the customer interested
        self.assertEqual(classify([msg("สนใจรุ่นไหนคะ", shop=True)], MODELS, NOW)["stage"], "not_bought")


class Export(unittest.TestCase):
    def test_fix_text(self):
        self.assertEqual(fix_text(garble("กล้อง")), "กล้อง")
        self.assertEqual(fix_text("already fine"), "already fine")

    def test_import_and_report(self):
        with tempfile.TemporaryDirectory() as d:
            for i, (cust, texts) in enumerate({"Ann": ["สนใจ a7iv งบ 50k ผ่อนได้ไหม"], "Bo": ["โอนแล้วนะคะ"]}.items()):
                folder = Path(d, "messages", "inbox", f"{cust.lower()}_{i}")
                folder.mkdir(parents=True)
                data = {
                    "title": cust,
                    "participants": [{"name": cust}, {"name": garble("ร้านกล้อง")}],
                    "messages": [
                        {"sender_name": cust, "timestamp_ms": 1764000000000, "content": garble(t)} for t in texts
                    ] + [{"sender_name": garble("ร้านกล้อง"), "timestamp_ms": 1764000100000, "content": garble("ได้ค่ะ")}],
                }
                (folder / "message_1.json").write_text(json.dumps(data), encoding="utf-8")

            customers, messages = read_export(d)
            self.assertEqual(sorted(c["name"] for c in customers), ["Ann", "Bo"])
            self.assertEqual(sum(m["from_shop"] for m in messages), 2)  # shop guessed from the shared participant
            self.assertIn("สนใจ a7iv", messages[0]["text"] + messages[2]["text"])

            dbfile = str(Path(d, "t.db"))
            models = Path(d, "models.txt")
            models.write_text("Sony A7 IV\n", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                main(["--db", dbfile, "--models", str(models), "import", d])
                main(["--db", dbfile, "--models", str(models), "report"])
                main(["--db", dbfile, "--models", str(models), "csv", "--out", str(Path(d, "c.csv"))])
            text = out.getvalue()
            self.assertIn("ยังไม่ได้วิเคราะห์: 2", text)  # no stage is guessed from keywords
            self.assertIn("สนใจผ่อน", text)
            self.assertNotIn("รุ่นที่คนถามถึง", text)  # the report is about chats now, not camera models
            csv_text = Path(d, "c.csv").read_text(encoding="utf-8-sig")
            self.assertIn("งบ", csv_text)
            self.assertIn("50000", csv_text)


if __name__ == "__main__":
    unittest.main()


class Web(unittest.TestCase):
    def test_pin_required_and_stage_override(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from shopcrm.web import App, make_handler

        with tempfile.TemporaryDirectory() as d:
            app = App(str(Path(d, "w.db")), str(Path(d, "none.txt")), "123456")
            srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"

            def call(path, body=None, cookie=""):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, headers={"Cookie": cookie})
                try:
                    with urllib.request.urlopen(req) as r:
                        return r.status, json.loads(r.read() or b"{}"), r.headers.get("Set-Cookie", "")
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read() or b"{}"), ""

            self.assertEqual(call("/api/customers")[0], 401)
            for _ in range(5):
                self.assertEqual(call("/api/login", {"pin": "000000"})[0], 403)
            self.assertEqual(call("/api/login", {"pin": "123456"})[0], 429)  # locked after 5 wrong PINs
            app.locked_until = 0
            status, _, cookie = call("/api/login", {"pin": "123456"})
            cookie = cookie.split(";")[0]
            self.assertEqual(status, 200)

            with app.db() as db:
                from shopcrm import db as store
                store.save_customers(db, [{"id": "c1", "name": "Ann"}])
                store.save_messages(db, [{"id": "m1", "customer_id": "c1", "from_shop": 0, "text": "สวัสดี", "link": "", "at": NOW.isoformat(), "source": "test"}])
            first = call("/api/customers", cookie=cookie)[1]
            self.assertEqual(first["people"][0]["stage"], "unsorted")
            self.assertEqual(call(f"/api/customers?v={first['v']}", cookie=cookie)[1], {"v": first["v"], "same": True})  # nothing sent again
            call("/api/stage", {"id": "c1", "stage": "done", "note": "ลูกค้าประจำ"}, cookie)
            got = call(f"/api/customers?v={first['v']}", cookie=cookie)[1]["people"][0]  # a change is sent even to a page that had a list
            self.assertEqual((got["stage"], got["note"], got["set_by"]), ("done", "ลูกค้าประจำ", "manual"))
            call("/api/stage", {"id": "c1", "stage": None}, cookie)
            got = call("/api/customers", cookie=cookie)[1]["people"][0]
            self.assertEqual((got["stage"], got["note"]), ("unsorted", "ลูกค้าประจำ"))  # note stays
            import time as _t
            _t.sleep(0.05)
            from shopcrm import core
            with closing(store.connect(app.db_path)) as other:  # the AI command line writes from another process
                core.set_label(other, "c1", "interested", "จากบรรทัดคำสั่ง", "ai", NOW)
            self.assertEqual(call("/api/customers", cookie=cookie)[1]["people"][0]["stage"], "interested")
            # several ticked stages: the first is the main one, unknown keys are dropped, both are counted
            call("/api/stage", {"id": "c1", "stages": ["installment", "after_sale", "nope"]}, cookie)
            got = call("/api/customers", cookie=cookie)[1]["people"][0]
            self.assertEqual((got["stage"], got["extra"], got["set_by"]), ("installment", ["after_sale"], "manual"))
            counts = call("/api/summary", cookie=cookie)[1]["counts"]
            self.assertEqual((counts.get("installment"), counts.get("after_sale")), (1, 1))
            call("/api/stage", {"id": "c1", "note": "แก้แค่โน้ต"}, cookie)  # a note edit keeps the extra stages
            self.assertEqual(call("/api/customers", cookie=cookie)[1]["people"][0]["extra"], ["after_sale"])
            call("/api/stage", {"id": "c1", "stages": []}, cookie)  # nothing ticked: back to automatic
            got = call("/api/customers", cookie=cookie)[1]["people"][0]
            self.assertEqual((got["stage"], got["extra"]), ("unsorted", []))
            self.assertEqual(call("/api/name", {"name": "  ร้าน  ทดสอบ "}, cookie)[1]["name"], "ร้าน ทดสอบ")
            self.assertEqual(call("/api/summary", cookie=cookie)[1]["name"], "ร้าน ทดสอบ")
            self.assertEqual(call("/api/name", {"name": ""}, cookie)[1]["name"], "Api AI Shop analysis")  # empty = default
            srv.shutdown()
            srv.server_close()


class FakeIG:
    """Stands in for instagrapi so reply/post can be tested without an account."""
    user_id, username = 1, "demo_shop"

    def __init__(self):
        self.sent, self.posted = [], []

    def _m(self, i, text, user_id=1):
        from types import SimpleNamespace
        return SimpleNamespace(id=i, user_id=user_id, text=text, media_share=None, item_type="text", timestamp=datetime(2026, 12, 1, 10, 0))

    def direct_send(self, text, thread_ids):
        self.sent.append((text, thread_ids))
        return self._m(f"s{len(self.sent)}", text)

    def direct_messages(self, thread_id, amount=20):
        return [self._m("r1", "ยังมีของไหมครับ", user_id=2)]


class WebIG(unittest.TestCase):
    def test_reply_refresh_and_post(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from shopcrm import web

        with tempfile.TemporaryDirectory() as d:
            app = web.App(str(Path(d, "w.db")), str(Path(d, "none.txt")), "123456")
            srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            cookie = ""

            def call(path, body=None, raw=None):
                data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
                req = urllib.request.Request(base + path, data=data, headers={"Cookie": cookie})
                try:
                    with urllib.request.urlopen(req) as r:
                        return r.status, json.loads(r.read() or b"{}"), r.headers.get("Set-Cookie", "")
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read() or b"{}"), ""

            cookie = call("/api/login", {"pin": "123456"})[2].split(";")[0]
            self.assertEqual(call("/api/ig/send", {"id": "ig:42", "text": "hi"})[0], 502)  # not connected yet

            app.ig, app.ig_user = FakeIG(), "demo_shop"
            self.assertEqual(call("/api/ig/send", {"id": "customer_a_1", "text": "hi"})[0], 400)  # export chat: no thread id
            self.assertEqual(call("/api/ig/send", {"id": "ig:42", "text": "  "})[0], 400)
            status, row, _ = call("/api/ig/send", {"id": "ig:42", "text": "มีครับ"})
            self.assertEqual((status, row["from_shop"], app.ig.sent), (200, 1, [("มีครับ", [42])]))
            self.assertEqual(call("/api/ig/send", {"id": "ig:42", "text": "อีกข้อ"})[0], 429)  # too fast

            self.assertEqual(call("/api/ig/refresh", {"id": "ig:42"})[1]["count"], 1)
            texts = [m[0] for m in sqlite3_rows(app.db_path)]
            self.assertIn("ยังมีของไหมครับ", texts)
            self.assertIn("มีครับ", texts)
            self.assertEqual(call("/api/ig/post", {})[0], 404)  # posting from the page was removed: chats only

            call("/api/ig/disconnect", {})
            self.assertIsNone(app.ig)
            srv.shutdown()
            srv.server_close()


def sqlite3_rows(path):
    import sqlite3
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT text FROM messages").fetchall()


class Static(unittest.TestCase):
    def test_setup_files_read_on_any_windows(self):
        # pip reads requirements.txt with the system code page on Windows: one Thai letter there stops the whole install
        root = Path(__file__).resolve().parent.parent
        (root / "requirements.txt").read_bytes().decode("ascii")
        for bat in root.glob("*.bat"):
            text = bat.read_bytes().decode("ascii")  # cmd shows non-ASCII as garbage before chcp takes effect
            self.assertIn('-c "import instagrapi"', text)  # a half-finished install is noticed and finished

    def test_page_icon_and_manifest_load_without_pin(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from shopcrm import web

        srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(web.App(":memory:", "none.txt", "1")))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        for path in ("/", "/icon.svg", "/manifest.webmanifest"):
            with urllib.request.urlopen(base + path) as r:
                self.assertEqual(r.status, 200, path)
        with urllib.request.urlopen(base + "/manifest.webmanifest") as r:
            self.assertEqual(json.loads(r.read())["short_name"], "AI Shop")
        srv.shutdown()
        srv.server_close()


class CookieConnect(unittest.TestCase):
    SID = "76151573612%3AAbCdEfGhIjKlMn%3A12%3AAYzzzzzzzzzzzzzz"

    def test_accepts_value_or_whole_cookie_line(self):
        from shopcrm.ig_fetch import parse_sessionid

        self.assertEqual(parse_sessionid(f"  {self.SID} "), self.SID)
        self.assertEqual(parse_sessionid(f"csrftoken=x; sessionid={self.SID}; ds_user_id=7"), self.SID)
        for bad in ("", "hello", "abc%3Adef", "csrftoken=xyz"):
            with self.assertRaises(ValueError):
                parse_sessionid(bad)

    def test_connect_with_cookie_or_saved_session(self):
        from unittest import mock
        from shopcrm import web

        app = web.App(":memory:", "none.txt", "1")
        with mock.patch.object(web.ig, "login_session", lambda c: FakeIG()):
            web.run_connect(app, self.SID)
        self.assertEqual((app.conn["state"], app.ig_user), ("done", "demo_shop"))

        app = web.App(":memory:", "none.txt", "1")
        with mock.patch.object(web.ig, "resume", lambda: None):
            web.run_connect(app)  # no cookie and the saved session no longer works
        self.assertEqual(app.conn["state"], "error")
        self.assertIn("วางคุกกี้", app.conn["message"])

    def test_terms_page(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from shopcrm import web

        srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(web.App(":memory:", "none.txt", "1")))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/terms") as r:
            self.assertIn("ข้อตกลงการใช้งาน", r.read().decode())
        srv.shutdown()
        srv.server_close()


class FastFetch(unittest.TestCase):
    def test_chats_come_from_inbox_pages_without_opening_each_chat(self):
        from types import SimpleNamespace as NS
        from unittest import mock
        from shopcrm import ig_fetch

        class Inbox(FakeIG):
            calls = []

            def direct_threads(self, amount, thread_message_limit):
                self.calls.append(("inbox", amount, thread_message_limit))
                user = NS(full_name="Ann", username="ann", profile_pic_url="https://example.invalid/ann.jpg")
                return [NS(id=i, users=[user], thread_title="", messages=[self._m(f"m{i}", "สนใจ a7iv", user_id=2)]) for i in range(3)]

            def direct_messages(self, *a, **k):
                raise AssertionError("must not open chats one by one")

            def user_medias(self, uid, amount):
                return [NS(pk=9, code="P9", caption_text="A7 IV", taken_at=datetime(2026, 12, 1), like_count=5, comment_count=1, id="9_1")]

            def media_comments(self, mid, amount):
                return [NS(pk=1, user=NS(username="bo"), text="ราคา?", created_at_utc=datetime(2026, 12, 1))]

        steps = []
        with mock.patch.object(ig_fetch, "pause", lambda: None):
            skipped = ig_fetch.fetch(Inbox(), threads=3, progress=steps.append)
            self.assertEqual(len(skipped[3]), 0)  # comments are off by default (fastest)
            customers, messages, posts, comments = ig_fetch.fetch(Inbox(), threads=3, per_thread=20, comments=True, progress=steps.append)
        self.assertEqual((len(customers), len(messages), len(posts), len(comments)), (3, 3, 1, 1))
        self.assertEqual(Inbox.calls, [("inbox", 3, 20), ("inbox", 3, 20)])
        self.assertTrue(any("3 แชท" in s for s in steps))
