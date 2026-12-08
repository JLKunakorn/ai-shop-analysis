"""The daily AI check with fake providers: nothing here goes to the internet."""
import json
import os
import unittest
from contextlib import closing
from datetime import datetime, timezone
from unittest import mock

from shopcrm import autoai, core
from shopcrm import db as store

NOW = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)


def msg(i, cid, shop, text, at):
    return {"id": f"{cid}-{i}", "customer_id": cid, "from_shop": shop, "text": text, "link": "", "at": at, "source": "test"}


def answer_json(stage="installment", note="ผ่อน", unsure=False):
    return json.dumps({"stage": stage, "note": note, "unsure": unsure}, ensure_ascii=False)


class Fake:
    """Answers per provider id: a reply string, or an exception to raise. Records what was sent where."""
    def __init__(self, **by_id):
        self.by_id, self.sent = by_id, []

    def __call__(self, p, url, headers, body):
        self.sent.append((p["id"], url, headers, body))
        a = self.by_id.get(p["id"], answer_json())
        if isinstance(a, Exception):
            raise a
        if p["kind"] == "gemini":
            return {"steps": [{"type": "model_output", "content": [{"type": "text", "text": a}]}]}
        if p["kind"] == "openai":
            return {"choices": [{"message": {"content": a}}]}
        return a


def setup(db, keys):
    """keys: {provider id: key} -> those on, every other one off."""
    autoai.save_providers(db, [{"id": d["id"], "enabled": d["id"] in keys, "model": d["model"] or "m", "base_url": d["base_url"] or "https://gw.test/v1",
                                "key": keys.get(d["id"], "")} for d in autoai.DEFAULTS])


class AutoAI(unittest.TestCase):
    def test_redact(self):
        self.assertEqual(autoai.redact("โทร 081-234-5678 นะคะ"), "โทร [เบอร์โทร] นะคะ")
        self.assertEqual(autoai.redact("โอนเข้า 001234567890123"), "โอนเข้า [ตัวเลข]")
        self.assertEqual(autoai.redact("ส่งที่ 12/3 ม.4 ต.บางแก้ว อ.เมือง จ.ชลบุรี 20000"), "[ที่อยู่ลูกค้า]")
        self.assertEqual(autoai.redact("ราคา 2,790 ผ่อน 3 เดือน"), "ราคา 2,790 ผ่อน 3 เดือน")  # prices stay

    def test_providers_keep_keys_on_this_computer(self):
        with closing(store.connect(":memory:")) as db, mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            self.assertEqual([p["id"] for p in autoai.providers(db) if p["enabled"]], ["gemini_free", "openrouter_free", "opencode_free", "groq_free"])
            self.assertFalse(any(autoai.ready(p) for p in autoai.providers(db)))  # no keys yet
            rows = [autoai.public(p) for p in autoai.providers(db)]
            rows.insert(0, rows.pop(3))  # Groq first
            rows[0]["key"] = "gsk_secret_12345678"
            saved = autoai.save_providers(db, rows)
            self.assertEqual(saved[0]["id"], "groq_free")
            page = autoai.public(saved[0])
            self.assertNotIn("gsk_secret_12345678", json.dumps(page))
            self.assertEqual((page["has_key"], page["key_end"]), (True, "5678"))
            autoai.save_providers(db, [autoai.public(p) for p in saved])  # saving again without a key keeps it
            self.assertEqual(autoai.providers(db)[0]["key"], "gsk_secret_12345678")
            autoai.save_providers(db, [{**autoai.public(saved[0]), "clear_key": True}])
            self.assertEqual(autoai.providers(db)[0]["key"], "")

    def test_only_new_chats_and_the_next_provider_when_one_runs_out(self):
        with closing(store.connect(":memory:")) as db:
            store.save_customers(db, [{"id": c, "name": c} for c in ("new", "old", "seen", "shop")])
            store.save_messages(db, [msg(1, "new", 0, "สนใจผ่อนค่ะ 0812345678", "2026-12-08T01:00:00+00:00"),
                                     msg(1, "old", 0, "ขอบคุณค่ะ", "2026-12-01T01:00:00+00:00"),
                                     msg(2, "old", 0, "ผ่อนต่อค่ะ", "2026-12-08T02:00:00+00:00"),
                                     msg(1, "seen", 0, "ได้รับของแล้ว", "2026-12-01T01:00:00+00:00"),
                                     msg(1, "shop", 0, "มีอีกไหมคะ", "2026-12-08T03:00:00+00:00")])
            core.set_label(db, "old", "interested", "ถามบ่อย", "ai", datetime(2026, 12, 2, tzinfo=timezone.utc))
            core.set_label(db, "seen", "done", "", "ai", datetime(2026, 12, 2, tzinfo=timezone.utc))  # nothing new since
            core.set_label(db, "shop", "done", "", "manual", datetime(2026, 12, 2, tzinfo=timezone.utc))
            self.assertEqual([c["id"] for c in autoai.due(db)], ["old", "new"])  # newest message first
            db.execute("INSERT INTO ai_queue VALUES ('seen', '')")  # the shop pressed "ให้ AI จัดประเภท"
            self.assertIn("seen", [c["id"] for c in autoai.due(db)])
            db.execute("DELETE FROM ai_queue")
            setup(db, {"gemini_free": "g", "groq_free": "q"})
            fake = Fake(gemini_free=RuntimeError("HTTP 429: quota exceeded"), groq_free=answer_json(note="ผ่อน โทร 0812345678"))
            got = autoai.run(db, [], lambda: NOW, report=lambda m: None, send=fake, gap=0)
            self.assertEqual((got["due"], got["done"], got["errors"], got["by"]), (2, 2, 0, {"Groq (ฟรี)": 2}))
            self.assertEqual([s[0] for s in fake.sent], ["gemini_free", "groq_free", "groq_free"])  # Gemini skipped once out of quota
            sent = json.dumps([s[3] for s in fake.sent], ensure_ascii=False)
            self.assertNotIn("0812345678", sent)  # the phone number never left the computer
            self.assertNotIn('"new"', sent)  # nor the customer's id or name
            self.assertIn("หมวดเดิม", fake.sent[0][3]["input"])  # an already sorted chat goes with its stage and note
            lab = db.execute("SELECT * FROM labels WHERE customer_id='new'").fetchone()
            self.assertEqual((lab["stage"], lab["by"], lab["note"]), ("installment", "ai", "ผ่อน โทร [เบอร์โทร]"))
            self.assertEqual(db.execute("SELECT stage FROM labels WHERE customer_id='shop'").fetchone()[0], "done")
            self.assertEqual(autoai.due(db), [])  # nothing due until a customer writes again

    def test_bad_answers_try_the_next_one_and_all_out_stops(self):
        with closing(store.connect(":memory:")) as db:
            store.save_customers(db, [{"id": "a", "name": "a"}, {"id": "b", "name": "b"}])
            store.save_messages(db, [msg(1, "a", 0, "สวัสดี", "2026-12-08T01:00:00+00:00"), msg(1, "b", 0, "สวัสดี", "2026-12-08T02:00:00+00:00")])
            setup(db, {"openrouter_free": "o", "gateway": "x"})
            fake = Fake(openrouter_free=answer_json(stage="nope"), gateway="```json\n" + answer_json(stage="done") + "\n```")
            got = autoai.run(db, [], lambda: NOW, report=lambda m: None, send=fake, gap=0)
            self.assertEqual((got["done"], got["by"]), (2, {"เกตเวย์ของตัวเอง (แบบ OpenAI)": 2}))  # a wrong stage goes to the next
            self.assertEqual(fake.sent[1][1], "https://gw.test/v1/chat/completions")
            self.assertEqual(fake.sent[1][2]["Authorization"], "Bearer x")
            store.save_messages(db, [msg(2, "a", 0, "อีกครั้ง", "2026-12-09T01:00:00+00:00"), msg(2, "b", 0, "อีกครั้ง", "2026-12-09T02:00:00+00:00")])
            out = Fake(openrouter_free=RuntimeError("HTTP 402: no credit"), gateway=RuntimeError("HTTP 401: bad key"))
            got = autoai.run(db, [], lambda: datetime(2026, 12, 9, 12, tzinfo=timezone.utc), report=lambda m: None, send=out, gap=0)
            self.assertEqual((got["done"], got["errors"], got["left"]), (0, 1, 1))  # both out on the first chat: the rest waits
            setup(db, {})
            with self.assertRaises(RuntimeError):
                autoai.run(db, [], lambda: NOW, report=lambda m: None)

    def test_test_uses_a_made_up_chat(self):
        with closing(store.connect(":memory:")) as db:
            setup(db, {"groq_free": "q"})
            p = next(x for x in autoai.providers(db) if x["id"] == "groq_free")
            fake = Fake()
            t = autoai.test(p, core.stage_labels(db), send=fake)
            self.assertTrue(t["ok"])
            self.assertIn("จองก่อน 300", fake.sent[0][3]["messages"][1]["content"])  # the made-up chat
            self.assertEqual(autoai.test({**p, "key": ""}, core.stage_labels(db))["ok"], False)

    def test_reads_text_from_replies(self):
        self.assertEqual(autoai._gemini_text({"output_text": '{"a":1}'}), '{"a":1}')
        self.assertEqual(autoai._gemini_text({"outputs": [{"type": "text", "text": '{"b":2}'}]}), '{"b":2}')
        self.assertEqual(autoai._gemini_text({"input": [{"type": "text", "text": "not this"}]}), "")
        self.assertEqual(autoai._json_in('ได้ค่ะ {"stage":"done"} ครับ'), {"stage": "done"})


if __name__ == "__main__":
    unittest.main()
