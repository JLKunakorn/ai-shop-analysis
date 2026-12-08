"""Installments, labels, migration and the all-chats crawl. Made-up chats only; never real customers."""
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS

from shopcrm import core, ledger
from shopcrm import db as store

NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)
CARD1 = "Lumix 10   [4690฿]\n950  เหลือยอด  3740\n┈┈┈┈┈┈┈┈┈┈┈┈\n19/09/69 - 19/11/69"
CARD2 = "เพิ่มเดือน + 400฿\nLumix 10   [4690฿]\n1450 เหลือยอด 3640\n┈┈┈┈┈┈┈┈┈┈┈┈\n19/พย/69 - 19/มค/70"


def m(i, shop, text, day, kind="text", hour=10):
    return {"id": f"m{i}", "from_shop": shop, "text": text, "at": f"2026-{day}T{hour:02d}:00:00+00:00", "kind": kind}


CHAT = [
    m(1, 0, "ถ้าผ่อนวางจองกี่บาทคะ", "09-18"),
    m(2, 0, "", "09-19", "media"), m(3, 1, "Lumix 10 ( 200 )", "09-19", hour=11),
    m(4, 0, "", "09-27", "media"), m(5, 1, "Lumix 10 ( 400 )", "09-27", hour=11),
    m(6, 1, "Lumix 10 ( 950", "10-18"),
    m(7, 1, CARD1, "10-30"),
    m(8, 0, "", "10-30", "media", hour=12), m(9, 1, CARD1.replace("950  เหลือยอด  3740", "1450  เหลือยอด  3240"), "10-30", hour=13),
    m(10, 1, CARD2, "11-19"),
]


class Ledger(unittest.TestCase):
    def test_card_and_totals(self):
        self.assertEqual(ledger.parse_card(CARD1) | {}, {"item": "Lumix 10", "price": 4690, "paid": 950, "balance": 3740, "start": "2026-09-19", "end": "2026-11-19"})
        self.assertEqual(ledger.parse_card(CARD2)["end"], "2027-01-19")  # Thai month names, Thai year 70
        self.assertEqual(ledger.parse_total("Lumix 10 ( 950"), ("Lumix 10", 950))
        self.assertIsNone(ledger.parse_total("โอนมา 300 ( ขอบคุณ )"))

    def test_other_card_shapes(self):
        pick = lambda t: (lambda c: (c["item"], c["price"], c["paid"], c["balance"]))(ledger.parse_card(t))
        self.assertEqual(pick("S3000 [สีชมพู]  2790฿\n300 เหลือยอด 2490 🤍🙇🏻‍♀️"), ("S3000 [สีชมพู]", 2790, 300, 2490))  # a colour in the brackets
        self.assertEqual(pick("ixus 230 hs (5900฿)\n3550 ยอดเหลือ 2350\n23 กย 69 - 23 ธค 69"), ("ixus 230 hs", 5900, 3550, 2350))
        self.assertEqual(pick("📍Samsung es30\n2,690.-\n22/10/69 ยอด 2,690-300‎ = 2,390\n01/11/69 ยอด 2,390-300=2,090"),
                         ("Samsung es30", 2690, 600, 2090))  # a running subtraction: the last line is the balance
        self.assertIsNone(ledger.parse_card("2เดือนจะตกเดือนละ 1,500.-\n4 เดือนน้องจะราคา  3400฿"))  # a price quote is not a card

    def test_balance_said_and_slips_after_the_last_card(self):
        said = CHAT + [m(20, 1, "จะเหลือยอด 1400 งับ", "11-20"), m(21, 1, "เหลือยอด 1400 แต่ถ้าโอนพรุ่งนี้ลดให้", "11-20", hour=11)]
        i = ledger.scan("c1", said)["installment"]
        self.assertEqual((i["balance"], i["balance_at"]), (1400, "2026-11-20T10:00:00+00:00"))  # a longer sentence is not a balance
        slip = lambda at, amt: {"at": at, "amount": amt}
        inst = {"balance": 1400, "paid": 2400, "card_at": "2026-11-19T10:00:00+00:00", "balance_at": "2026-11-20T10:00:00+00:00"}
        got = core._less_unposted(inst, [slip("2026-11-20T15:00:00+07:00", 900.0),  # before the shop's "เหลือยอด" (08:00 UTC)
                                         slip("2026-11-20T18:34:00+07:00", 1400.0)])  # after it: not written down yet
        self.assertEqual((got["balance"], got["paid"], got["unposted"], got["unposted_n"]), (0, 3800, 1400.0, 1))
        self.assertIs(core._less_unposted(inst, []), inst)

    def test_balance_set_by_the_shop(self):
        with closing(store.connect(":memory:")) as db:
            store.save_ledger(db, "c1", ledger.scan("c1", CHAT))  # the chat's card says 3640 left
            core.set_balance(db, "c1", 3000, datetime(2026, 11, 20, tzinfo=timezone.utc))
            self.assertEqual(core.shop_balances(db, {"c1": dict(db.execute("SELECT * FROM installments").fetchone())})["c1"]["balance"], 3000)
            db.execute("INSERT INTO payments (id, customer_id, at, item, paid_total, amount) VALUES ('p', 'c1', '2026-11-25T10:00:00+00:00', 'Lumix 10', 1950, 500)")
            got = core.shop_balances(db, {"c1": dict(db.execute("SELECT * FROM installments").fetchone())})["c1"]
            self.assertEqual((got["balance"], got["paid"]), (2500, 4690 - 2500))  # a payment after the shop's number comes off it
            core.set_balance(db, "c2", 1200, NOW, price=2000, item="Kodak")  # no card in the chat at all
            self.assertEqual({k: core.shop_balances(db, {})["c2"][k] for k in ("item", "price", "paid", "balance")},
                             {"item": "Kodak", "price": 2000, "paid": 800, "balance": 1200})
            newer = {"c1": {"card_at": "2026-12-01T00:00:00+00:00", "balance": 1000}}  # the shop posted a card later: it wins
            self.assertNotIn("c1", core.shop_balances(db, newer))
            with self.assertRaises(ValueError):
                core.set_balance(db, "c2", 3000, NOW, price=2000)
            core.set_balance(db, "c2", None, NOW)
            self.assertNotIn("c2", core.shop_balances(db, {}))

    def test_scan_keeps_payments_slips_and_balance_apart(self):
        r = ledger.scan("c1", CHAT)
        i = r["installment"]
        self.assertEqual((i["paid"], i["balance"], i["end"]), (1450, 3640, "2027-01-19"))
        self.assertEqual([(p["paid_total"], p["amount"], p["slip_id"]) for p in r["payments"]],
                         [(200, 200, "m2"), (400, 200, "m4"), (950, 550, None), (1450, 500, "m8")])
        self.assertEqual([s["id"] for s in r["slips"]], ["m2", "m4", "m8"])
        self.assertFalse(r["forfeited"])

    def test_forfeit_only_when_final(self):
        warn = m(11, 1, "ถ้าไม่มาโอนภายในวันจันทร์ จะถือว่าสละสิทธิ์นะคะ", "12-05")
        self.assertFalse(ledger.scan("c1", CHAT + [warn])["forfeited"])
        final = m(12, 1, "ถือว่าสละสิทธิ์ในการผ่อนนะคะ", "12-07")
        self.assertTrue(ledger.scan("c1", CHAT + [warn, final])["forfeited"])

    def test_photos_quotes_and_a_second_plan(self):
        photo = m(20, 0, "", "11-20", "media")  # a photo of a camera, no payment follows
        quote = m(21, 1, "Fuji X100 ( 12900 )", "11-21")  # another item's price, not this plan's total
        r = ledger.scan("c1", CHAT + [photo, quote])
        self.assertEqual([s["id"] for s in r["slips"]], ["m2", "m4", "m8"])
        self.assertEqual((r["installment"]["paid"], len(r["payments"])), (1450, 4))
        self.assertTrue(ledger.same_item("Ixus 65", "Canon ixus 65"))
        second = m(22, 1, "Fuji X100   [9900฿]\n500  เหลือยอด  9400\n┈┈┈┈┈┈┈┈┈┈┈┈\n01/12/69 - 01/02/70", "12-01")
        r = ledger.scan("c1", CHAT + [second, m(23, 1, "Fuji X100 ( 900 )", "12-03")])
        self.assertEqual((r["installment"]["item"], r["installment"]["balance"]), ("Fuji X100", 9000))
        self.assertEqual([(p["item"], p["amount"]) for p in r["payments"]][-2:], [("Fuji X100", 500), ("Fuji X100", 400)])

    def test_card_with_how_often(self):
        card = "Canon sx220 [4400฿]\n930 เหลือยอด 3470\n┈┈┈┈┈┈┈┈┈┈┈┈\n15/พย/69 - 15/มค/70\nรายอาทิตย์💖🙇🏻‍♀️⭐️🙏🏻"
        c = ledger.parse_card(card)
        self.assertEqual((c["item"], c["price"], c["paid"], c["balance"], c["start"], c["end"], c["every"]),
                         ("Canon sx220", 4400, 930, 3470, "2026-11-15", "2027-01-15", "week"))
        self.assertNotIn("every", ledger.parse_card(CARD1))  # no line: the shop's own setting (or weekly) decides
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d, "t.db"))
            store.migrate(path)
            with closing(store.connect(path)) as db:
                chat = [m(1, 1, card, "11-15")]
                store.save_ledger(db, "c1", ledger.scan("c1", chat))
                self.assertEqual(db.execute("SELECT every, balance FROM installments").fetchone()[:], ("week", 3470))
                db.execute("UPDATE installments SET every='month'")  # the shop changed it on the page
                store.save_ledger(db, "c1", ledger.scan("c1", chat))
                self.assertEqual(db.execute("SELECT every FROM installments").fetchone()[0], "month")  # the shop's choice stays

    def test_slip_is_a_flag_not_a_stage(self):
        chat = [m(1, 0, "ตัวนี้ค่ะ", "11-01"), m(2, 0, "", "11-01", "media", hour=11),  # a photo of the camera they want
                m(3, 1, "3090 ค่ะ", "11-01", hour=11),
                m(4, 0, "", "11-01", "media", hour=12), m(5, 1, "ที่อยู่ย้าาา", "11-01", hour=12),  # the slip
                m(6, 0, "", "11-02", "media"), m(7, 1, "ตัวเองคะเงินยังไม่เข้าเลยค่ะ", "11-02")]  # the money never came
        self.assertEqual([(s["id"], s["why"]) for s in ledger.find_slips(chat)], [("m4", "ร้านขอที่อยู่")])
        self.assertEqual([s["id"] for s in ledger.find_slips(CHAT)], ["m2", "m4", "m8"])  # installment slips too
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d, "t.db"))
            store.migrate(path)
            with closing(store.connect(path)) as db:
                store.save_customers(db, [{"id": "c1", "name": "Ann"}])
                store.save_messages(db, [x | {"customer_id": "c1"} for x in chat])
                p = core.customers(db, [], NOW)[0]
                self.assertEqual((p["slips"], p["stage"]), (1, core.UNSORTED))

    def test_shop_made_stages(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d, "t.db"))
            store.migrate(path)
            with closing(store.connect(path)) as db:
                store.save_customers(db, [{"id": "c1", "name": "Ann"}])
                store.save_messages(db, [x | {"customer_id": "c1"} for x in CHAT])
                store.save_ledger(db, "c1", ledger.scan("c1", CHAT))
                regular = core.add_stage(db, "ลูกค้าประจำ", "bought", NOW)
                owing = core.add_stage(db, "ผ่อนพิเศษ", "installment", NOW.replace(second=1))
                with self.assertRaises(ValueError):
                    core.add_stage(db, " ลูกค้าประจำ ", "", NOW)  # same name twice
                self.assertEqual(core.stages(db)[regular], {"label": "ลูกค้าประจำ", "group": "bought", "custom": True})
                core.set_label(db, "c1", owing, "จ่ายช้า", "ai", NOW)  # the AI may use the shop's stages too
                p = core.customers(db, [], NOW)[0]
                self.assertEqual((p["stage"], p["overdue"]), (owing, True))  # in the ผ่อน group: still checked for late payments
                core.set_label(db, "c1", regular, None, "manual", NOW)
                self.assertFalse(core.customers(db, [], NOW)[0]["overdue"])
                core.rename_stage(db, regular, "ขาประจำ")
                self.assertEqual(core.stage_labels(db)[regular], "ขาประจำ")
                with self.assertRaises(ValueError):
                    core.delete_stage(db, "done")  # built-in stages stay
                self.assertEqual(core.delete_stage(db, regular), 1)
                p = core.customers(db, [], NOW)[0]
                self.assertEqual((p["stage"], p["note"]), (core.UNSORTED, "จ่ายช้า"))  # back to not sorted, note kept

    def test_slips_by_year(self):
        sale = [m(1, 1, "Sony w120 ราคา 3,150 บาท ส่งฟรี 555", "11-01"), m(2, 0, "", "11-01", "media", hour=11), m(3, 1, "รับยอดค่ะ", "11-01", hour=11)]
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d, "t.db"))
            store.migrate(path)
            with closing(store.connect(path)) as db:
                store.save_customers(db, [{"id": "c1", "name": "Ann"}, {"id": "c2", "name": "Bo"}])
                store.save_messages(db, [x | {"customer_id": "c1"} for x in CHAT] + [x | {"customer_id": "c2", "id": "b" + x["id"]} for x in sale])
                store.save_ledger(db, "c1", ledger.scan("c1", CHAT))
                r = core.slips_by_year(db, 2026)
                self.assertEqual(r["years"], [2026])
                got = {(x["name"], x["amount"], x["source"]) for x in r["rows"]}
                self.assertIn(("Ann", 200, "ยอดผ่อนที่ร้านลง"), got)  # exact: the shop's running total for that slip
                self.assertIn(("Bo", 3150, "ราคาที่ร้านบอกก่อนโอน (เดา)"), got)  # a guess: the price, not the laughter
                self.assertEqual((r["count"], r["sure"], r["guess"]), (4, 900, 3150))  # 200+200+500; the 550 came without a slip
                self.assertEqual(core.slips_by_year(db, 2025)["rows"], [])

    def test_reading_a_slip(self):
        from shopcrm import pictures
        text = ("โอนเงินสำเร็จ\n8 ธ.ค. 69 12:42 น.\nนางสาว สมหญิง ใจดี\nธ.กสิกรไทย\nxxx-x-x1234-x\nไปยัง\nนาย ก้องภพ ร้านกล้อง\n"
                "พร้อมเพย์\nxxx-xxx-5678\nเลขที่รายการ: 015342124233\nจำนวน: 1,500.00 บาท\nค่าธรรมเนียม: 0.00 บาท")
        self.assertTrue(pictures.is_slip(text))
        self.assertEqual((pictures.amount(text), pictures.slip_date(text), pictures.receiver(text)), (1500.0, "2026-12-08", "นาย ก้องภพ ร้านกล้อง"))
        self.assertFalse(pictures.is_slip("Canon IXUS 75\nสีชมพู\nจอสวย"))  # a camera photo with a caption
        raw = ("โอ น เง ิ น ส ํ า เร ็ จ\n8 ธ . ค . 69 14:42 น .\n69 น . ส . ส ม ศ ร ี จ\nธ . ก ส ิ ก ร ไท ย\n%%%-%-%1111-%\n"
               "Wa. ช ล ธ ร ป ุ ญา ว ง ศ ์\nธ . ก ส ิ ก ร ไท ย\nXXX-xX-XxOO22-x\nจ ํ า น ว น :\n2,290.00 บ า ท [\nค ่ า ธร ร ม เน ี ย ม :\n0.00 บ า ท")
        t = pictures.tidy(raw)  # how Tesseract really prints a KBank slip: letters apart, ำ in two pieces
        self.assertIn("โอนเงินสำเร็จ", t)
        self.assertEqual((pictures.is_slip(t), pictures.amount(t), pictures.slip_date(t), pictures.receiver(t)),
                         (True, 2290.0, "2026-12-08", "ชลธรปุญาวงศ์"))
        self.assertEqual(pictures.who_received(t, pictures.receiver(t), [{"name": "พี่เอ", "match": ["0022"]}]), "พี่เอ")  # OO22 read as 0022
        self.assertEqual(pictures.slip_ref(text), "015342124233")
        self.assertEqual(pictures.slip_ref("เลขที่รายการ: \"น\nสแกน\n016300000001DTFO1111 ตรวจสอบสลิป"), "016300000001DTFO1111")  # on a later line
        self.assertEqual(pictures.slip_ref("รหัสอ้างอิง:633700000001|!00000000002"), "63370000000100000000002")  # OCR noise dropped
        # the two slips the shop sent: Krungthai with its pale label not read, KBank with "เลขทีรายการ" (mark dropped)
        self.assertEqual(pictures.slip_ref("๕โอนเงินสำเร็จเฮไข\nA11ab001a2bc03d45       pee\nน.ส.สมศรี***"), "A11AB001A2BC03D45")
        self.assertEqual(pictures.slip_ref("เลขทีรายการ:        สนกน\n016300000002CTFO2222   ตรวจสอบสลิป"), "016300000002CTFO2222")
        self.assertEqual(pictures.slip_ref("รหัสฮ้างฮิง A22le0fcle3abcale   ee"), "A22LE0FCLE3ABCALE")  # อ read as ฮ, 1 as l
        self.assertEqual(pictures.slip_ref("ธหัสทำธายการ !ง110000000000000000000003"), "110000000000000000000003")  # BAAC
        self.assertEqual(pictures.slip_ref("XXX-X-XX123-4\nXXX-XXXXXXXX-3300"), "")  # account numbers are not references
        # a camera photo of a bank app's history screen (the shop's 30 Nov example), as the clearer reading gives it
        hist = ("30 พ.ย.69\nโอนเงิน                                     500.00 win\nธ.กสิกรไทย\n"
                "เลขทีบัญชีปลายทหาง                     “144=%+%40022-%\nหอบัญชีปลายทางนส.ชลธรปุญาวงศ\nห่องทาง     K PLUS")
        self.assertEqual((pictures.is_slip(hist), pictures.amount(hist), pictures.slip_date(hist), pictures.receiver(hist)),
                         (True, 500.0, "2026-11-30", "นส.ชลธรปุญาวงศ"))
        people = [{"name": "ก้อง", "match": ["ก้องภพ"]}, {"name": "แอน", "match": ["xxx-xxx-9999"]}]
        self.assertEqual(pictures.who_received(text, pictures.receiver(text), people), "ก้อง")
        self.assertEqual(pictures.who_received("ไปยัง นาย คนอื่น", "นาย คนอื่น", people), "")
        # a "make by KBank" slip (12 Nov): ชลธร read as Latin "unas", ปุญาวงศ์ lost its ุ
        make = ("โอนเงินสำเร็จ                   Make\n12 พ.ุย.2569 23:57\n สมศรีโ\n\nXXX-X-x1111-x\n unas ปญาวงศ์\n\n"
                "xxx-x-x0022-x\nจำนวน\n2,890.00 wm\nเลขที่รายการ: 046300000abcde12XY9p")
        self.assertEqual(pictures.who_received(make, "", [{"name": "ชลธร", "match": ["ชลธร", "ปุญาวงศ์"]}]), "ชลธร")  # marks ignored
        self.assertEqual(pictures.who_received(make, "", [{"name": "ชลธร", "match": ["0022"]}]), "ชลธร")  # account tail
        self.assertEqual(pictures.who_received(hist, "", [{"name": "ชลธร", "match": ["0022"]}]), "ชลธร")  # "%40022-%"
        self.assertEqual(pictures.who_received(make, "", [{"name": "x", "match": ["0463"]}]), "")  # digits in the reference are not an account
        self.assertEqual(pictures.who_received(make, "", [{"name": "x", "match": ["2890"]}]), "")  # nor the amount
        # a BAAC wallet top-up (21 Oct): the bank comes right after "ไปยัง", the name is misread, the wallet number is not
        baac = ("เติมเงินสำเร็จ\n21 A.A. 2569 12:48:49\nธหัสทำธายการ MTI0000000000000000000001\nจากนางสาวสมหญิงใจดี\nXXXXXXXX9999\n"
                "ไปยังกสิกรไทย\nน.ส.ชลธธปุญาวงศ\nหมายเลขวอลเล็ท        001234567890123\nจำนวนเงิน     1,200.00 บาท")
        self.assertEqual((pictures.receiver(baac), pictures.amount(baac)), ("น.ส.ชลธธปุญาวงศ", 1200.0))
        self.assertEqual(pictures.who_received(baac, "", [{"name": "ธ", "match": ["001234567890123"]}]), "ธ")
        self.assertEqual(pictures.amount("จำนวน:\n1.000.00 um เตะรศพ]\nค่าธรรมเนียม:\n0.00 บาท"), 1000.0)  # dots for thousands

    def test_pictures_download_the_right_page_and_feed_the_yearly_list(self):
        from shopcrm import pictures
        chat = [m(1, 1, "Sony w120 ราคา 3,150 บาท", "11-01"), m(2, 0, "", "11-01", "media", hour=11), m(3, 1, "รับยอดค่ะ", "11-01", hour=11),
                m(4, 0, "", "11-02", "media"), m(5, 1, "สวยมากค่ะ", "11-02", hour=11)]  # m4: a photo of their cat
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d, "t.db"))
            store.migrate(path)
            with closing(store.connect(path)) as db:
                store.save_customers(db, [{"id": "ig:1", "name": "Bo"}])
                store.save_messages(db, [x | {"customer_id": "ig:1", "id": "ig:" + x["id"]} for x in chat])
                cid, cursor, wanted = pictures.next_page(db)
                # one page, starting just older than m5, holds both pictures; IG wants the bare item id as the cursor
                self.assertEqual((cid, cursor, wanted), ("ig:1", "m5", ["ig:m4", "ig:m2"]))
                saved = []
                real = pictures.download
                pictures.download = lambda url, p: (p.parent.mkdir(parents=True, exist_ok=True), p.write_bytes(b"x"), saved.append(url))
                try:
                    rows = [{"id": "ig:m4", "pic": "https://cdn/x4.jpg"}, {"id": "ig:m2", "pic": "https://cdn/x2.jpg"}]
                    slip = {"is_slip": 1, "amount": 3150.0, "slip_date": "2026-11-01", "receiver": "นาย ก้องภพ", "ocr": "ไปยัง นาย ก้องภพ"}
                    cat = {"is_slip": 0, "amount": None, "slip_date": None, "receiver": "", "ocr": "meow"}
                    got = pictures.save_page(db, Path(d, "media"), cid, rows, wanted, NOW, read=lambda p: slip if p.stem == "m2" else cat)
                finally:
                    pictures.download = real
                self.assertEqual((got["ok"], len(saved)), (2, 2))
                self.assertIsNone(pictures.next_page(db))  # nothing left to ask IG for
                pictures.set_receivers(db, [{"name": "ก้อง", "match": ["ก้องภพ"]}])
                r = core.slips_by_year(db, 2026)
                self.assertEqual([(x["id"], x["amount"], x["source"], x["receiver"]) for x in r["rows"]], [("ig:m2", 3150.0, "อ่านจากสลิป", "ก้อง")])
                self.assertEqual(r["by_receiver"], {"ก้อง": {"amount": 3150.0, "count": 1, "sure": 3150.0}})
                self.assertEqual(list(r["by_month"]), ["2026-11"])
                # the same transfer sent twice counts once; the shop's own check wins over OCR
                db.execute("UPDATE pictures SET ref='016342124233ABC0' WHERE message_id='ig:m2'")
                db.execute("UPDATE pictures SET is_slip=1, amount=3150, receiver='', ref='O16342124233ABCO', ocr='' WHERE message_id='ig:m4'")
                db.commit()
                r = core.slips_by_year(db, 2026)
                self.assertEqual([(x["id"], x["status"], x["dup_of"]) for x in r["rows"]], [("ig:m2", "auto", ""), ("ig:m4", "dup", "ig:m2")])
                self.assertEqual((r["count"], r["sure"], r["dups"]), (1, 3150.0, 1))
                pictures.set_check(db, "ig:m4", core.NOT_SHOP, None, NOW)  # the shop: this one went to someone else
                db.execute("UPDATE pictures SET ref='' WHERE message_id='ig:m4'")
                pictures.set_check(db, "ig:m2", "ก้อง", 3000.0, NOW)  # the shop read the slip: 3,000 not 3,150
                r = core.slips_by_year(db, 2026)
                self.assertEqual([(x["status"], x["amount"]) for x in r["rows"]], [("checked", 3000.0), ("excluded", 3150.0)])
                self.assertEqual((r["sure"], r["excluded"]), (3000.0, 1))
                # a slip whose picture never came down (sent after the download): the shop's check still saves,
                # and when the picture does come down the check stays
                store.save_messages(db, [m(9, 0, "", "11-03", "media") | {"customer_id": "ig:1", "id": "ig:m9"}, m(10, 1, "รับยอดค่ะ", "11-03") | {"customer_id": "ig:1", "id": "ig:m10"}])
                pictures.set_check(db, "ig:m9", "ก้อง", 500.0, NOW)
                self.assertEqual(pictures.next_page(db)[2], ["ig:m9"])  # still to download
                pictures.download = lambda url, p: (p.parent.mkdir(parents=True, exist_ok=True), p.write_bytes(b"x"))
                try:
                    pictures.save_page(db, Path(d, "media"), "ig:1", [{"id": "ig:m9", "pic": "https://cdn/x9.jpg"}], ["ig:m9"], NOW)
                finally:
                    pictures.download = real
                row = db.execute("SELECT status, checked_receiver, checked_amount FROM pictures WHERE message_id='ig:m9'").fetchone()
                self.assertEqual(tuple(row), ("ok", "ก้อง", 500.0))
                got = next(x for x in core.slips_by_year(db, 2026)["rows"] if x["id"] == "ig:m9")
                self.assertEqual((got["status"], got["amount"], got["receiver"]), ("checked", 500.0, "ก้อง"))
                self.assertEqual(list(r["by_group"]), ["ยังไม่ได้จัดหมวด"])

    def test_total_alone_is_not_an_installment(self):
        sale = [m(1, 0, "ราคาเท่าไหร่", "01-01"), m(2, 1, "Fuji X100 ( 12900 )", "01-01")]
        self.assertIsNone(ledger.scan("c2", sale)["installment"])

    def test_reminder_uses_current_numbers(self):
        inst = ledger.scan("c1", CHAT)["installment"] | {"forfeited": 0}
        st = ledger.status(inst, "2026-11-25T00:00:00+00:00", NOW)
        self.assertEqual((st["late_days"], st["past_end"]), (30, False))  # weekly by default; last paid 30 Oct 13:00 -> 37 days ago
        draft = ledger.reminder(inst, st)
        self.assertIn("1450  เหลือยอด  3640", draft)
        self.assertNotIn("3240", draft)  # an older card's balance never leaks in
        self.assertIn("19/11/69 - 19/01/70", draft)
        self.assertIsNone(ledger.reminder(inst | {"forfeited": 1}, st))
        self.assertIsNone(ledger.reminder(inst | {"balance": 0}, ledger.status(inst | {"balance": 0}, None, NOW)))
        late = ledger.status(inst, None, datetime(2027, 2, 1, tzinfo=timezone.utc))
        self.assertTrue(late["past_end"])
        self.assertIn("ครบกำหนดปิดยอด 19/01/70", ledger.reminder(inst, late))


class Store(unittest.TestCase):
    def test_migrate_old_file_keeps_hand_set_stages_and_backs_up(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d, "old.db"))
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    CREATE TABLE customers (id TEXT PRIMARY KEY, name TEXT);
                    CREATE TABLE messages (id TEXT PRIMARY KEY, customer_id TEXT, from_shop INTEGER, text TEXT, link TEXT, at TEXT, source TEXT);
                    CREATE TABLE overrides (customer_id TEXT PRIMARY KEY, stage TEXT);
                    INSERT INTO customers VALUES ('c1', 'Ann');
                    INSERT INTO overrides VALUES ('c1', 'bought');""")
                db.commit()
            backup = store.migrate(path)
            self.assertTrue(backup and Path(backup).exists())
            self.assertIsNone(store.migrate(path))  # second start: nothing to do, no new backup
            with closing(store.connect(path)) as db:
                self.assertEqual(tuple(db.execute("SELECT stage, by FROM labels").fetchone()), ("done", "manual"))
                store.save_customers(db, [{"id": "c1", "name": "Ann", "pic": "p.jpg"}])
                store.save_customers(db, [{"id": "c1", "name": "Ann B"}])  # a later save without pic keeps it
                self.assertEqual(tuple(db.execute("SELECT name, pic FROM customers").fetchone()), ("Ann B", "p.jpg"))

    def test_ai_never_overrides_the_shop_and_writes_only_labels(self):
        from shopcrm.__main__ import main
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d, "t.db"))
            store.migrate(path)
            with closing(store.connect(path)) as db:
                store.save_customers(db, [{"id": "c1", "name": "Ann"}, {"id": "c2", "name": "Bo"}])
                store.save_messages(db, [m(1, 0, "สนใจครับ", "12-01") | {"customer_id": "c1"}, m(2, 0, "ราคา?", "12-01") | {"id": "m2", "customer_id": "c2"}])
                core.set_label(db, "c1", "done", None, "manual", NOW)
            out = io.StringIO()
            with redirect_stdout(out):
                main(["--db", path, "ai", "set", "c1", "interested", "--note", "ชอบกล้องฟิล์ม"])
                main(["--db", path, "ai", "set", "c2", "interested", "--note", "ถามราคา"])
                main(["--db", path, "ai", "read", "c2"])
                main(["--db", path, "ai", "prompt"])
            with closing(store.connect(path)) as db:
                people = {p["id"]: p for p in core.customers(db, [], NOW)}
            self.assertEqual((people["c1"]["stage"], people["c1"]["set_by"], people["c1"]["note"]), ("done", "manual", "ชอบกล้องฟิล์ม"))
            self.assertEqual((people["c2"]["stage"], people["c2"]["set_by"]), ("interested", "ai"))
            with closing(store.connect(path)) as db:
                core.set_label(db, "c2", core.KEEP, "ตอบเร็ว", "manual", NOW)  # the shop edits only the note
                db.execute("INSERT INTO ai_queue VALUES ('c1', '')")
                core.set_label(db, "c1", "interested", None, "ai", NOW)  # shop's stage wins, but the queue entry is done
                people = {p["id"]: p for p in core.customers(db, [], NOW)}
                self.assertEqual((people["c2"]["stage"], people["c2"]["set_by"], people["c2"]["note"]), ("interested", "ai", "ตอบเร็ว"))
                self.assertFalse(people["c1"]["ai_queued"])
            self.assertIn("C: ราคา?", out.getvalue())
            prompt = out.getvalue().split("C: ราคา?")[-1]
            self.assertIn("- installment = ผ่อน: ", prompt)  # every stage with what it means
            self.assertIn("ร้านค้าออนไลน์ทั่วไป", prompt)  # not tied to one kind of shop
            self.assertIn("ห้ามใส่ยอดเงิน", prompt)
            self.assertLess(len(prompt.splitlines()), 40)  # still short enough for a free model

    def test_shop_type_changes_the_prompt_and_stage_names(self):
        from shopcrm import ai, profile
        with closing(store.connect(":memory:")) as db:
            self.assertEqual(profile.get(db)["type"], "general")
            profile.save(db, "topup", "เติม ROV และ Free Fire")
            labels = core.stage_labels(db)
            self.assertEqual((labels["shipping"], labels["done"]), ("ชำระแล้ว [รอเติม]", "เติมแล้ว [เสร็จสิ้น]"))
            text = ai.prompt(labels, profile.get(db))
            self.assertIn("ร้านรับเติมเกมและบัตรเติมเงิน (เติม ROV และ Free Fire)", text)
            self.assertIn("ไม่มีการส่งของ", text)
            self.assertNotIn("กล้อง", text)
            with self.assertRaises(ValueError):
                profile.save(db, "nope", "")

    def test_overdue_and_reminder_only_for_installment_or_unsorted(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d, "t.db"))
            store.migrate(path)
            with closing(store.connect(path)) as db:
                store.save_customers(db, [{"id": "c1", "name": "Ann"}])
                store.save_messages(db, [x | {"customer_id": "c1"} for x in CHAT])
                store.save_ledger(db, "c1", ledger.scan("c1", CHAT))
                late = lambda: next(p for p in core.customers(db, [], NOW) if p["id"] == "c1")
                self.assertTrue(late()["overdue"])  # not sorted yet: the card's numbers alone show it
                for stage, shown in [("installment", True), ("done", False), ("shipping", False), ("after_sale", False)]:
                    core.set_label(db, "c1", stage, None, "manual", NOW)
                    p = late()
                    self.assertEqual((p["overdue"], bool(p["plan"]["draft"])), (shown, shown), stage)
                    self.assertEqual(p["plan"]["balance"], 3640)  # the facts stay visible either way
                    self.assertFalse(p["chased"])
                core.set_label(db, "c1", "installment", None, "manual", NOW)
                store.save_messages(db, [m(30, 1, "อย่าลืมมาผ่อนน้า", "12-03") | {"customer_id": "c1"}])  # the shop chased 4 days ago
                p = late()
                self.assertEqual((p["overdue"], p["chased"], bool(p["plan"]["draft"])), (False, True, True))


class FakeInbox:
    """Inbox: chat 1 has a long history (a full page of 20), chats 2 and 3 fit in one page.
    Chat 1's history has two pages: a running total, then the card."""
    user_id = 1

    def __init__(self):
        self.calls = []

    def _thread(self, i, texts, uid=2):
        msgs = [NS(id=f"t{i}_{k}", user_id=uid, text=t, media_share=None, item_type="text", timestamp=datetime(2026, 12, 1, 10, k))
                for k, t in enumerate(texts)]
        return NS(id=i, users=[NS(full_name=f"C{i}", username=f"c{i}", profile_pic_url=f"https://example.invalid/{i}.jpg")], thread_title="", messages=msgs)

    def direct_threads_chunk(self, thread_message_limit, cursor):
        self.calls.append(("inbox", cursor))
        return ([self._thread(1, ["ok"] * 20)], "p2") if not cursor else ([self._thread(2, ["สนใจ"])], "")

    def direct_pending_chunk(self, cursor):
        self.calls.append(("requests", cursor))
        return [self._thread(3, ["ยังมีไหม"])], ""

    def private_request(self, path, params):
        self.calls.append(("history", params.get("cursor", "")))
        item = lambda i, uid, text, ts: {"item_id": i, "user_id": uid, "timestamp": str(ts * 1_000_000), "item_type": "text", "text": text}
        if params.get("cursor"):
            return {"thread": {"items": [item("h1", 1, CARD1, 1760000000)], "has_older": False}}
        return {"thread": {"items": [item("h2", 1, "Lumix 10 ( 1450 )", 1762000000)], "has_older": True, "oldest_cursor": "old"}}


def new_app(d):
    from shopcrm import web
    app = web.App(str(Path(d, "w.db")), str(Path(d, "none.txt")), "123456")
    store.migrate(app.db_path)
    return app


class Crawl(unittest.TestCase):
    def test_crawl_lists_chats_then_fetches_only_missing_history(self):
        from shopcrm import web
        with tempfile.TemporaryDirectory() as d:
            app = new_app(d)
            app.ig, app.crawl["on"] = FakeInbox(), True
            steps = 0
            while web.crawl_step(app):
                steps += 1
                self.assertLess(steps, 20)
            # chats 2 and 3 fit in their inbox page, so only chat 1 gets its history read
            self.assertEqual(app.ig.calls, [("inbox", None), ("inbox", "p2"), ("requests", None), ("history", ""), ("history", "old")])
            with closing(store.connect(app.db_path)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM customers WHERE pic LIKE 'https://%'").fetchone()[0], 3)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM customers WHERE history_done=1").fetchone()[0], 3)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE customer_id='ig:1'").fetchone()[0], 22)  # kept for the AI
                inst = dict(db.execute("SELECT * FROM installments").fetchone())
                self.assertEqual((inst["customer_id"], inst["paid"], inst["balance"]), ("ig:1", 1450, 3240))
                people = core.customers(db, [], NOW)
                self.assertEqual({p["stage"] for p in people}, {core.UNSORTED})  # nothing guessed
            app.ig.calls.clear()
            self.assertFalse(web.crawl_step(app))  # a second run has nothing missing
            self.assertEqual(app.ig.calls, [])
            with closing(store.connect(app.db_path)) as db:
                self.assertGreater(store.clear_chats(db), 0)  # temporary: back to the newest 20 per chat
                self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE customer_id='ig:1'").fetchone()[0], 20)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM installments").fetchone()[0], 1)  # money facts stay

    def test_open_page_only_catches_up_new_messages(self):
        from shopcrm import web
        with tempfile.TemporaryDirectory() as d:
            app = new_app(d)
            app.ig = FakeInbox()  # crawl button not pressed
            with closing(store.connect(app.db_path)) as db:
                store.save_customers(db, [{"id": "ig:1", "name": "C1"}])
                db.execute("UPDATE customers SET synced=1")
                db.commit()
            self.assertFalse(web.crawl_step(app))
            self.assertEqual(app.ig.calls, [])  # no history, no inbox pages
            with closing(store.connect(app.db_path)) as db:
                db.execute("UPDATE customers SET synced=0")  # the 15 s check saw a burst of new messages
                db.commit()
            self.assertTrue(web.crawl_step(app))
            self.assertTrue(web.crawl_step(app))
            self.assertEqual(app.ig.calls, [("history", ""), ("history", "old")])
            self.assertFalse(web.crawl_step(app))

    def test_logout_stops_everything(self):
        from shopcrm import web

        class LoggedOut(FakeInbox):
            def direct_threads_chunk(self, **k):
                raise RuntimeError('{"message":"user_has_logged_out","status":"fail"}')

        with tempfile.TemporaryDirectory() as d:
            app = new_app(d)
            app.ig, app.crawl["on"] = LoggedOut(), True
            with self.assertRaises(web.IgError):
                web.crawl_step(app)
            self.assertIsNone(app.ig)
            self.assertFalse(app.crawl["on"])
            self.assertIn("ออกจากระบบ", app.conn["message"])


if __name__ == "__main__":
    unittest.main()
