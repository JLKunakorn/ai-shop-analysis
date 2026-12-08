"""The online link and the AI check interval, without starting cloudflared or touching the internet."""
import io
import unittest
from contextlib import closing
from unittest import mock

from shopcrm import tunnel, web
from shopcrm import db as store


class FakeProc:
    def __init__(self, lines):
        self.stderr = io.StringIO("".join(lines))

    def poll(self):
        return None


class Tunnel(unittest.TestCase):
    def test_needs_a_long_pin_and_cloudflared(self):
        t = tunnel.Tunnel(8765)
        with self.assertRaises(ValueError) as e:
            t.start("123456")  # 6 digits: fine on Wi-Fi, too short on the internet
        self.assertIn("8", str(e.exception))
        with mock.patch.object(tunnel, "binary", return_value=""):
            with self.assertRaises(ValueError) as e:
                t.start("a-long-pin-123")
            self.assertIn("winget", str(e.exception))
        self.assertFalse(t.state["running"])

    def test_reads_the_address_cloudflared_prints(self):
        t = tunnel.Tunnel(8765)
        proc = FakeProc(["2026-12-08T10:00:00Z INF Requesting new quick Tunnel on trycloudflare.com...\n",
                         "2026-12-08T10:00:02Z INF |  https://quiet-river-bold-moon.trycloudflare.com  |\n"])
        t.proc = proc
        t._watch(proc)
        self.assertEqual(t.state["url"], "")  # the process ended (stderr closed): the link is gone
        proc2 = FakeProc(["INF |  https://quiet-river-bold-moon.trycloudflare.com  |\n"])
        t.proc = None  # an old process ending does not clear a newer one's state
        t.state.update(url="")
        t._watch(proc2)
        self.assertEqual(t.state["url"], "https://quiet-river-bold-moon.trycloudflare.com")


class Console(unittest.TestCase):
    def test_prints_the_link_when_ready(self):
        app = mock.Mock()
        app.tunnel = tunnel.Tunnel(8765)
        app.tunnel.state.update(running=True, url="https://quiet-river-bold-moon.trycloudflare.com")
        out = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch.object(web.time, "sleep"):
            web.print_online(app, wait=3)
        self.assertIn("https://quiet-river-bold-moon.trycloudflare.com", out.getvalue())
        app.tunnel.state.update(running=False, url="", message="เปิดลิงก์ไม่สำเร็จ")
        out = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch.object(web.time, "sleep"):
            web.print_online(app, wait=3)
        self.assertIn("เปิดลิงก์ไม่สำเร็จ", out.getvalue())


class Interval(unittest.TestCase):
    def test_ai_every(self):
        with closing(store.connect(":memory:")) as db:
            self.assertEqual(web.ai_every(db), 24 * 60)  # once a day unless the shop sets it
            web.kv(db, "ai_every_minutes", "60")
            self.assertEqual(web.ai_every(db), 60)
            web.kv(db, "ai_every_minutes", "1")
            self.assertEqual(web.ai_every(db), web.AI_EVERY_LEAST)  # never below the floor

    def test_fetching_with_no_page_open_is_off_until_turned_on(self):
        with closing(store.connect(":memory:")) as db:
            self.assertEqual(web.bg_fetch(db), (False, web.BG_EVERY_MIN))
            web.kv(db, "bg_fetch", "1")
            web.kv(db, "bg_fetch_minutes", "1")
            self.assertEqual(web.bg_fetch(db), (True, web.BG_EVERY_LEAST))  # never more often than the floor


if __name__ == "__main__":
    unittest.main()
