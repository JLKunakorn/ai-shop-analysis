"""python -m shopcrm web|import|fetch|report|csv|ai  (see README)"""
import argparse
import csv
import sys
from contextlib import closing
from datetime import datetime, timezone

from . import core
from . import db as store


def report(db, models: list[str], now: datetime) -> None:
    people = core.customers(db, models, now)
    print(f"\n== ลูกค้า {len(people)} คน ==")
    for stage, label in core.stage_labels(db).items():
        print(f"  {label}: {sum(p['stage'] == stage for p in people)}")
    late = [p for p in people if p["overdue"]]
    print(f"  ผ่อน-เลยกำหนด: {len(late)}  (ผ่อน-ตามแล้ว: {sum(p['chased'] for p in people)})")
    print(f"  มีสลิปโอน (ระบบเดา): {sum(bool(p['slips']) for p in people)}")
    for p in sorted(late, key=lambda p: -p["plan"]["late_days"]):
        print(f"    {p['name']}  {p['plan']['item']}  คงเหลือ {p['plan']['balance']}  เลย {p['plan']['late_days']} วัน")

    for stage in (core.UNSORTED, "interested", "reserved"):
        group = [p for p in people if p["stage"] == stage]
        if group:
            print(f"\n== {core.stage_labels(db)[stage]} (ล่าสุดก่อน) ==")
            for p in group[:30]:
                extra = ", ".join(filter(None, [p["budget"] and f"งบ {p['budget']:,}", p["installment"] and "สนใจผ่อน", p["note"]]))
                print(f"  {p['last']:%Y-%m-%d}  {p['name']}  {extra}")



def main(argv=None) -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to a code page without Thai
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="shopcrm", description="แยกกลุ่มลูกค้าและดูความสนใจจากแชทและโพสต์ IG ของร้าน")
    ap.add_argument("--db", default="shop.db", help="ไฟล์ฐานข้อมูล (อย่า commit)")
    ap.add_argument("--models", default="models.txt", help="รายชื่อรุ่นสินค้า บรรทัดละรุ่น")
    sub = ap.add_subparsers(dest="cmd", required=True)
    web = sub.add_parser("web", help="เปิดหน้าเว็บ ใช้ได้ทั้งคอมและมือถือใน Wi-Fi เดียวกัน")
    web.add_argument("--port", type=int, default=8765)
    web.add_argument("--local-only", action="store_true", help="เปิดเฉพาะเครื่องนี้ มือถือเข้าไม่ได้")
    imp = sub.add_parser("import", help="นำเข้าไฟล์ 'ดาวน์โหลดข้อมูลของคุณ' (โฟลเดอร์หรือ .zip) ปลอดภัย ไม่ต้องล็อกอิน")
    imp.add_argument("folder")
    imp.add_argument("--me", help="ชื่อที่แสดงของร้านในแชท (ถ้าเดาผิด)")
    f = sub.add_parser("fetch", help="ดึงแชท/โพสต์ล่าสุดด้วย instagrapi (ไม่ทางการ เสี่ยงโดนแบน อ่าน README)")
    f.add_argument("--threads", type=int, default=100)
    f.add_argument("--posts", type=int, default=30)
    f.add_argument("--comments", action="store_true", help="ดึงคอมเมนต์ใต้โพสต์ด้วย (ช้ากว่า)")
    sub.add_parser("report", help="สรุปกลุ่มลูกค้า รุ่นที่ถาม และโพสต์ที่คนสนใจ")
    out = sub.add_parser("csv", help="ส่งออกรายชื่อลูกค้าพร้อมกลุ่มเป็น CSV (เปิดใน Excel)")
    out.add_argument("--out", default="customers.csv")
    ai = sub.add_parser("ai", help="สำหรับ AI: อ่านแชทและตั้งหมวดได้เท่านั้น (ส่งข้อความไม่ได้)")
    ai_sub = ai.add_subparsers(dest="ai_cmd", required=True)
    ai_sub.add_parser("prompt", help="คำสั่งสั้นที่ใช้กับ AI")
    q = ai_sub.add_parser("list", help="รายชื่อลูกค้า: id, หมวดตอนนี้, ใครตั้ง")
    q.add_argument("--queue", action="store_true", help="เฉพาะที่กด 'ให้ AI จัดประเภท' ไว้")
    q.add_argument("--unsorted", action="store_true", help="เฉพาะที่ยังไม่ได้วิเคราะห์")
    r = ai_sub.add_parser("read", help="แชทของลูกค้า 1 คน ทั้งแชทที่เก็บในเครื่อง")
    r.add_argument("id")
    r.add_argument("--last", type=int, default=0, help="เฉพาะ N ข้อความล่าสุด (0 = ทั้งแชท)")
    s = ai_sub.add_parser("set", help="ตั้งหมวด + ลักษณะลูกค้า (ไม่ทับหมวดที่ร้านตั้งเอง)")
    s.add_argument("id")
    s.add_argument("stage", help="key จาก `ai prompt` (รวมหมวดที่ร้านเพิ่มเอง)")
    s.add_argument("--note", default=None)
    s.add_argument("--unsure", action="store_true", help="AI ไม่แน่ใจ: เดาไว้ แต่ให้ร้านตรวจ")
    b = ai_sub.add_parser("batch", help="อ่านหลายแชทต่อกัน (ยังไม่ได้วิเคราะห์ก่อน)")
    b.add_argument("--offset", type=int, default=0)
    b.add_argument("--limit", type=int, default=10)
    b.add_argument("--last", type=int, default=0, help="ข้อความล่าสุดต่อแชท (0 = ทั้งแชท)")
    b.add_argument("--complete", action="store_true", help="เฉพาะแชทที่ดึงครบทั้งแชทแล้ว")
    m = ai_sub.add_parser("set-many", help="ตั้งหลายคนจากไฟล์ JSON lines: {id, stage, note, unsure}")
    m.add_argument("file")
    pics = sub.add_parser("pics", help="รูปที่ลูกค้าส่งในแชท: ดูความคืบหน้า หรืออ่านสลิปด้วย OCR (ดึงรูปทำจากหน้าเว็บ)")
    pics_sub = pics.add_subparsers(dest="pics_cmd", required=True)
    pics_sub.add_parser("status", help="ดึงรูปแล้วกี่รูป อ่านแล้วกี่รูป")
    pr = pics_sub.add_parser("read", help="อ่านรูปที่ดึงมาแล้วด้วย Tesseract: สลิปหรือไม่ ยอด วันที่ ผู้รับ")
    pr.add_argument("--again", action="store_true", help="อ่านใหม่ทุกรูปด้วย Tesseract")
    pr.add_argument("--reparse", action="store_true", help="ไม่ต้อง OCR ใหม่: แยกยอด วันที่ ผู้รับ จากข้อความที่อ่านเก็บไว้แล้ว (เร็ว)")
    pr.add_argument("--refs", action="store_true", help="สลิปที่ยังไม่มีเลขที่รายการ: อ่านอีกรอบด้วยภาษาอังกฤษอย่างเดียว")
    a = ap.parse_args(argv)

    if a.cmd == "web":  # serve() migrates and tells the shop where the backup went
        from .web import serve
        return serve(a.db, a.models, a.port, local_only=a.local_only)
    backup = store.migrate(a.db)
    if backup:
        print(f"ปรับฐานข้อมูลเป็นรุ่นใหม่แล้ว สำรองไฟล์เดิมไว้ที่ {backup}", file=sys.stderr)
    with closing(store.connect(a.db)) as db:
        run(a, db, core.load_models(a.models), datetime.now(timezone.utc))


def run(a, db, models: list[str], now: datetime) -> None:
    if a.cmd == "import":
        from .export_import import read_export
        customers, messages = read_export(a.folder, a.me)
        print(f"นำเข้า {store.save_customers(db, customers)} แชท, {store.save_messages(db, messages)} ข้อความ")
    elif a.cmd == "fetch":
        from .ig_fetch import fetch, login_session, resume
        print("คำเตือน: instagrapi ไม่ใช่ API ทางการ IG อาจขอยืนยันตัวตน ล็อก หรือแบนบัญชี ใช้น้อย ๆ บนบัญชีตัวเองเท่านั้น", file=sys.stderr)
        customers, messages, posts, comments = fetch(resume() or login_session(input("วางคุกกี้ sessionid จากเบราว์เซอร์: ")), threads=a.threads, posts=a.posts, comments=a.comments)
        print(f"customers: {store.save_customers(db, customers)}")
        print(f"messages: {store.save_messages(db, messages)}")
        for table, rows in [("posts", posts), ("comments", comments)]:
            print(f"{table}: {store.save(db, table, rows)}")
    elif a.cmd == "report":
        report(db, models, now)
    elif a.cmd == "csv":
        with open(a.out, "w", newline="", encoding="utf-8-sig") as fh:  # utf-8-sig so Excel shows Thai
            w = csv.writer(fh)
            w.writerow(core.CSV_HEADER)
            w.writerows(core.csv_rows(core.customers(db, models, now), core.stage_labels(db)))
        print(f"บันทึก {a.out}")
    elif a.cmd == "ai":
        run_ai(a, db, models, now)
    elif a.cmd == "pics":
        from . import pictures
        if a.pics_cmd == "read" and a.reparse:
            print(f"แยกใหม่จากข้อความเดิม {pictures.reparse(db)} รูป")
        if a.pics_cmd == "read" and a.refs:
            pictures.fill_refs(db, pictures.media_dir(a.db))
        if a.pics_cmd == "read" and (a.reparse or a.refs):
            pass
        elif a.pics_cmd == "read" and not a.refs:
            n = pictures.read_all(db, pictures.media_dir(a.db), a.again)
            print(f"อ่านแล้ว {n} รูป")
        p = pictures.progress(db)
        print(f"รูปที่ลูกค้าส่ง {p['total']} · ดึงแล้ว {p['ok']} · IG ไม่ให้ {p['gone']} · เหลือ {p['left']}")
        print(f"อ่านแล้ว {p['read']} · เป็นสลิป {p['slips']} (อ่านยอดได้ {p['with_amount']}) · ยังไม่อ่าน {p['unread']}")
        if p["ocr"]:
            print(f"OCR: {p['ocr']}")


def run_ai(a, db, models: list[str], now: datetime) -> None:
    """Read-only plus labels: this path never touches Instagram and writes only the labels table."""
    from . import ai
    if a.ai_cmd == "prompt":
        from . import profile
        print(ai.prompt(core.stage_labels(db), profile.get(db)))
    elif a.ai_cmd == "list":
        for p in core.customers(db, models, now):
            if (not a.queue or p["ai_queued"]) and (not a.unsorted or p["stage"] == core.UNSORTED):
                full = "ครบ" if p["history_done"] else "ยังไม่ครบ"
                print(f"{p['id']}\t{p['stage']}\t{p['set_by']}\t{p['messages']} ข้อความ ({full})\t{p['last']:%Y-%m-%d}\t{p['name']}")
    elif a.ai_cmd == "read":
        name = db.execute("SELECT name FROM customers WHERE id=?", (a.id,)).fetchone()
        if not name:
            sys.exit(f"ไม่มีลูกค้า {a.id}")
        msgs = [dict(m) for m in db.execute("SELECT text, from_shop, at, kind FROM messages WHERE customer_id=? ORDER BY at", (a.id,))]
        plan = next((p["plan"] for p in core.customers(db, models, now) if p["id"] == a.id), None)
        print(ai.chat_text(name[0], msgs, plan, a.last))
    elif a.ai_cmd == "set":
        core.set_label(db, a.id, a.stage, a.note, "ai", now, a.unsure)
        print(f"ตั้ง {a.id} = {core.stage_labels(db)[a.stage]}{' (ไม่แน่ใจ)' if a.unsure else ''}")
    elif a.ai_cmd == "batch":
        people = [p for p in core.customers(db, models, now) if p["stage"] == core.UNSORTED and (p["history_done"] or not a.complete)]
        print(f"# ยังไม่ได้วิเคราะห์ {len(people)} คน แสดง {a.offset + 1}-{min(a.offset + a.limit, len(people))}")
        for p in people[a.offset:a.offset + a.limit]:
            msgs = [dict(m) for m in db.execute("SELECT text, from_shop, at, kind FROM messages WHERE customer_id=? ORDER BY at", (p["id"],))]
            print(f"\n=== {p['id']} ({len(msgs)} ข้อความ, {'ครบ' if p['history_done'] else 'ยังไม่ครบ'})")
            print(ai.chat_text(p["name"], msgs, p["plan"], a.last))
    elif a.ai_cmd == "set-many":
        import json
        n = 0
        with open(a.file, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    r = json.loads(line)
                    core.set_label(db, r["id"], r["stage"], r.get("note"), "ai", now, bool(r.get("unsure")))
                    n += 1
        print(f"ตั้งแล้ว {n} คน")


if __name__ == "__main__":
    main()
