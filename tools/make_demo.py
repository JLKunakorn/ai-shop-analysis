"""Build a demo shop of made-up data, for trying the program or taking screenshots without real customers.

    python tools/make_demo.py demo-shop        # creates demo-shop/demo.db, demo-shop/media/, demo-shop/models.txt
    cd demo-shop
    $env:SHOPCRM_PIN='demo-pin-1234'; ..\\.venv\\Scripts\\python.exe -m shopcrm --db demo.db web --port 8791 --local-only

Run the server from inside the demo folder: the program reads session.json from the folder it runs in, and the
demo folder has none, so it never connects to a real Instagram account. Every name, number and slip is invented.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shopcrm import autoai, core, pictures, profile  # noqa: E402
from shopcrm import db as store  # noqa: E402
from shopcrm.web import kv, rescan  # noqa: E402

TH = timezone(timedelta(hours=7))
NOW = datetime(2026, 12, 8, 18, 0, tzinfo=TH)
RECEIVERS = [{"name": "แอน", "account": "1234", "printed": "น.ส. อรอนงค์ สายใจ", "match": ["อรอนงค์", "สายใจ", "1234"]},
             {"name": "บี", "account": "5678", "printed": "นาย ภาณุ มีสุข", "match": ["ภาณุ", "มีสุข", "5678"]}]
FONT = Path(r"C:\Windows\Fonts\tahoma.ttf")


def at(day: int, hour: int, minute: int = 0) -> str:
    return datetime(2026, 12 if day > 0 else 11, day if day > 0 else 30 + day, hour, minute, tzinfo=TH).astimezone(timezone.utc).isoformat()


# (id, name, username, [(day, hour, minute, from_shop, text or ("slip", amount, receiver index))], stage, note, unsure)
CHATS = [
    ("mind", "มายด์ 🌷", "mind.closet", [
        (7, 20, 5, 0, "เสื้อครอปสีครีมยังมีไซซ์ M ไหมคะ"), (7, 20, 9, 1, "ยังมีค่ะ ราคา 390 บาทค่ะ"),
        (7, 20, 11, 0, "มีสีดำด้วยไหมคะ ขอดูรูปหน่อย"), (7, 20, 15, 1, "มีค่ะ เดี๋ยวส่งรูปให้นะคะ")], "interested", "ถามไซซ์และสีหลายแบบ ชอบโทนครีม", False),
    ("ploy", "ploy.sh", "ploy.sh", [
        (1, 13, 0, 0, "แจ็คเก็ตยีนส์ตัวนี้ผ่อนได้ไหมคะ"), (1, 13, 4, 1, "ได้ค่ะ ผ่อน 2 เดือน รายอาทิตย์ค่ะ"),
        (1, 13, 20, 0, ("slip", 300, 0)), (1, 13, 25, 1, "แจ็คเก็ตยีนส์ [1890฿]\n300 เหลือยอด 1590\n┈┈┈┈┈┈┈┈┈┈┈┈\n01/12/69 - 01/02/70\nรายอาทิตย์"),
        (8, 10, 2, 0, ("slip", 300, 0)), (8, 10, 6, 1, "แจ็คเก็ตยีนส์ [1890฿]\n600 เหลือยอด 1290\n┈┈┈┈┈┈┈┈┈┈┈┈\n01/12/69 - 01/02/70\nรายอาทิตย์")],
     "installment", "ผ่อนตรงเวลา จ่ายทุกวันจันทร์", False),
    ("tonkla", "Tonkla", "tonkla_t", [
        (3, 11, 0, 0, "กระโปรงพลีทสีเทาขอ 1 ตัวค่ะ"), (3, 11, 3, 1, "590 บาทรวมส่งค่ะ"), (3, 11, 10, 0, ("slip", 590, 1)),
        (3, 11, 12, 1, "ที่อยู่งับบ"), (3, 11, 15, 0, "[ที่อยู่สำหรับส่งของ]"), (4, 9, 0, 1, "ส่งแล้วนะคะ เลขพัสดุในรูปค่ะ"),
        (6, 15, 0, 0, "ได้รับของแล้วค่ะ สวยมาก")], "done", "ซื้อเร็ว ได้รับของแล้ว ชอบโทนเทา", False),
    ("nok", "Nok_nok", "nok_nok", [
        (7, 14, 0, 0, "เดรสลายดอกตัวนี้ยังอยู่ไหมคะ"), (7, 14, 2, 1, "อยู่ค่ะ 1290 บาท"), (7, 14, 30, 0, ("slip", 1290, 0)),
        (7, 14, 32, 1, "ได้รับยอดแล้วค่ะ ขอที่อยู่ด้วยนะคะ"), (8, 11, 0, 1, "ส่งแล้วค่ะ ขนส่งแฟลชนะคะ")], "shipping", "โอนไว รอรับของ", False),
    ("fern", "เฟิร์น", "fern.ny", [
        (6, 19, 0, 0, "ขอจองเสื้อไหมพรมรอบพรีออเดอร์ค่ะ"), (6, 19, 3, 1, "มัดจำ 200 บาทนะคะ ของเข้ากลางเดือน"),
        (6, 19, 20, 0, ("slip", 200, 1)), (6, 19, 22, 1, "รับยอดมัดจำแล้วค่ะ")], "reserved", "จองพรีออเดอร์ รอของเข้ากลางเดือน", False),
    ("bank", "Bank.k", "bank.k", [
        (2, 10, 0, 0, "เสื้อเชิ้ตลินินราคาเท่าไหร่ครับ"), (2, 10, 5, 1, "450 บาทค่ะ"), (2, 10, 30, 0, "ขอคิดดูก่อนนะครับ")],
     "not_bought", "ถามราคาแล้วเงียบไป", False),
    ("ploysai", "พลอยใส", "ploysai", [
        (1, 16, 0, 0, ("slip", 690, 0)), (2, 9, 0, 1, "ส่งแล้วนะคะ"), (5, 12, 0, 0, "ได้ของแล้วค่ะ แต่ไซซ์ S เล็กไป ขอเปลี่ยนเป็น M ได้ไหมคะ"),
        (5, 12, 10, 1, "ได้ค่ะ ส่งกลับมาได้เลยค่ะ")], "after_sale", "ขอเปลี่ยนไซซ์ S เป็น M", False),
    ("aom", "aom_aom", "aom_aom", [
        (-20, 18, 0, 1, "กางเกงยีนส์ทรงกระบอก [1590฿]\n500 เหลือยอด 1090\n┈┈┈┈┈┈┈┈┈┈┈┈\n10/11/69 - 10/12/69\nรายอาทิตย์"),
        (-20, 17, 50, 0, ("slip", 500, 1)), (-2, 12, 0, 1, "อย่าลืมมาผ่อนนะคะ")], "installment", "ผ่อน เงียบไปหลายวัน", False),
    ("mew", "Mew", "mew.mw", [
        (8, 16, 0, 0, "สวัสดีค่ะ"), (8, 16, 1, 0, "[รูป]"), (8, 16, 5, 1, "สนใจตัวไหนคะ")], "interested", "ส่งรูปมาแต่ยังไม่บอกว่าสนใจตัวไหน", True),
    ("june", "June.j", "june.j", [
        (8, 17, 0, 0, "มีส่งด่วนไหมคะ ต้องใช้วันเสาร์"), (8, 17, 2, 1, "มีค่ะ บวก 50 บาทค่ะ")], "interested", "ต้องการส่งด่วนก่อนวันเสาร์", True),
    ("kaew", "Kaew", "kaew.k", [
        (4, 13, 0, 0, ("slip", 450, 0)), (4, 13, 5, 0, ("slip", 390, 1)), (4, 13, 8, 1, "ได้รับยอดทั้งสองรายการค่ะ"),
        (6, 10, 0, 0, "ได้รับของครบแล้วค่ะ ขอบคุณค่ะ")], "done", "ซื้อสองชิ้น โอนแยกสองบัญชี", False),
    ("new", "Ton", "ton.t", [(8, 17, 40, 0, "เสื้อโปโลมีไซซ์ XL ไหมครับ")], None, "", False),
]


def slip_image(path: Path, amount: int, r: dict, when: datetime, ref: str) -> tuple[int, int]:
    from PIL import Image, ImageDraw, ImageFont
    font = lambda size: ImageFont.truetype(str(FONT), size) if FONT.exists() else ImageFont.load_default()
    img = Image.new("RGB", (420, 720), "#eef6f1")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((20, 20, 400, 700), 24, fill="white")
    d.text((50, 60), "โอนเงินสำเร็จ", fill="#13804a", font=font(30))
    d.text((50, 105), f"{when:%d/%m/}{str(when.year + 543)[2:]} {when:%H:%M} น.", fill="#666", font=font(18))
    d.text((50, 170), "จาก", fill="#888", font=font(16))
    d.text((50, 195), "ลูกค้า ตัวอย่าง", fill="#222", font=font(22))
    d.text((50, 228), "xxx-x-x0000-x", fill="#888", font=font(16))
    d.text((50, 290), "ไปยัง", fill="#888", font=font(16))
    d.text((50, 315), r["printed"], fill="#222", font=font(22))
    d.text((50, 348), f"xxx-x-x{r['account']}-x", fill="#888", font=font(16))
    d.text((50, 420), "จำนวน:", fill="#888", font=font(16))
    d.text((50, 445), f"{amount:,.2f} บาท", fill="#111", font=font(34))
    d.text((50, 530), "เลขที่รายการ:", fill="#888", font=font(16))
    d.text((50, 555), ref, fill="#333", font=font(18))
    d.text((50, 640), "สลิปตัวอย่าง (ข้อมูลสมมติ)", fill="#bbb", font=font(14))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=88)
    return img.size


def build(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    path = out / "demo.db"
    if path.exists():
        path.unlink()
    store.migrate(str(path))
    db = store.connect(str(path))
    (out / "models.txt").write_text("เสื้อครอป\nแจ็คเก็ตยีนส์\nกระโปรงพลีท\nเดรสลายดอก\nเสื้อไหมพรม\nเสื้อเชิ้ตลินิน\n", encoding="utf-8")
    profile.save(db, "clothes", "เสื้อผ้าแฟชั่นผู้หญิง พรีออเดอร์ และผ่อนได้")
    pictures.ensure(db)
    pictures.set_receivers(db, [{"name": r["name"], "match": r["match"]} for r in RECEIVERS])
    media = pictures.media_dir(str(path))
    n_ref = 0
    for cid, name, user, msgs, stage, note, unsure in CHATS:
        cid = f"ig:demo-{cid}"
        store.save_customers(db, [{"id": cid, "name": name, "username": user}])
        rows = []
        for i, (day, hour, minute, shop, body) in enumerate(msgs):
            mid, when = f"{cid}-{i}", at(day, hour, minute)
            if isinstance(body, tuple):  # a slip picture, already "read"
                _, amount, ri = body
                r, n_ref = RECEIVERS[ri], n_ref + 1
                ref = f"0163{n_ref:08d}DEMO{n_ref:04d}"
                file = Path("demo") / f"{mid.replace(':', '_')}.jpg"
                w, h = slip_image(media / file, amount, r, datetime.fromisoformat(when).astimezone(TH), ref)
                rows.append({"id": mid, "customer_id": cid, "from_shop": 0, "text": "", "link": "", "at": when, "source": "demo", "kind": "media"})
                ocr = f"โอนเงินสำเร็จ\nไปยัง\n{r['printed']}\nxxx-x-x{r['account']}-x\nจำนวน:\n{amount:,.2f} บาท\nเลขที่รายการ: {ref}"
                db.execute("INSERT OR REPLACE INTO pictures (message_id, customer_id, at, file, w, h, status, fetched_at, is_slip, amount, slip_date, "
                           "receiver, ocr, read_at, ref) VALUES (?,?,?,?,?,?, 'ok', ?, 1, ?, ?, ?, ?, ?, ?)",
                           (mid, cid, when, str(file).replace("\\", "/"), w, h, when, float(amount), datetime.fromisoformat(when).astimezone(TH).date().isoformat(),
                            r["printed"].replace(" ", ""), ocr, when, ref))
            elif body == "[รูป]":
                rows.append({"id": mid, "customer_id": cid, "from_shop": shop, "text": "", "link": "", "at": when, "source": "demo", "kind": "media"})
            else:
                rows.append({"id": mid, "customer_id": cid, "from_shop": shop, "text": body, "link": "", "at": when, "source": "demo", "kind": "text"})
        store.save_messages(db, rows)
        db.execute("UPDATE customers SET history_done=1, synced=1 WHERE id=?", (cid,))
        rescan(db, cid)
        if stage:
            core.set_label(db, cid, stage, note, "ai", NOW.astimezone(timezone.utc), unsure)
    autoai.save_providers(db, [{"id": p["id"], "enabled": p["id"] in ("gemini_free", "groq_free"), "model": p["model"], "base_url": p["base_url"],
                                "key": "demo-not-a-real-key-0000" if p["id"] in ("gemini_free", "groq_free") else ""} for p in autoai.providers(db)])
    kv(db, "ai_auto_last", json.dumps({"due": 9, "done": 9, "unsure": 2, "errors": 0, "left": 0, "by": {"Gemini (ฟรี)": 7, "Groq (ฟรี)": 2},
                                       "last_error": "", "at": NOW.astimezone(timezone.utc).isoformat(timespec="seconds")}, ensure_ascii=False))
    kv(db, "bg_fetch", "1")
    db.commit()
    db.close()
    return path


if __name__ == "__main__":
    print(build(Path(sys.argv[1] if len(sys.argv) > 1 else "demo-shop")))
