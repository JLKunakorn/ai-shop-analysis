"""What kind of shop this is. The program is not tied to one business: the shop picks a type (or describes itself),
and that changes the AI's instructions and a few built-in stage names (a game top-up shop has nothing to ship).
Kept in kv "shop_profile" as {"type": key, "about": "the shop's own words"}."""
import json

# built-in stages explained for the AI: what each one means in a chat, whatever the shop sells
STAGE_HELP = {
    "not_bought": "คุยแล้วไม่ซื้อ ถามแล้วเงียบไปนาน หรือบอกว่าไม่เอา",
    "interested": "กำลังถามราคา รายละเอียด หรือเทียบตัวเลือก ยังไม่ตัดสินใจ",
    "reserved": "จ่ายมัดจำหรือจองไว้แล้ว แต่ยังจ่ายไม่ครบ",
    "installment": "ตกลงผ่อนแล้ว และกำลังผ่อนชำระเป็นงวด",
    "shipping": "จ่ายครบแล้ว รอร้านส่งของหรือดำเนินการ",
    "done": "ลูกค้าได้รับสินค้าหรือบริการเรียบร้อยแล้ว",
    "forfeited": "ยกเลิก ขอเงินคืนก่อนได้ของ หรือสละสิทธิ์การจอง/ผ่อน",
    "after_sale": "ได้ของแล้วแต่มีปัญหา เช่น เคลม ของเสีย เปลี่ยน คืน",
}

PROFILES = {
    "general": {"name": "ร้านค้าออนไลน์ทั่วไป", "labels": {},
                "hints": "ดูจากสิ่งที่ลูกค้าและร้านพิมพ์ ว่าตกลงซื้อขายกันถึงขั้นไหนแล้ว"},
    "camera": {"name": "ร้านกล้องและอุปกรณ์ (มือหนึ่ง/มือสอง)", "labels": {},
               "hints": "ลูกค้ามักถามสภาพ ประกัน เทียบรุ่น ขอดูรูปเพิ่ม = สนใจ · ร้านมักให้ผ่อนหลายงวดแล้วส่งของเมื่อจ่ายครบ"},
    "clothes": {"name": "ร้านเสื้อผ้าและแฟชั่นออนไลน์", "labels": {},
                "hints": "ถามไซซ์ สี สต๊อก รอบพรีออเดอร์ = สนใจ · จ่ายมัดจำพรีออเดอร์ = จองแล้ว · เปลี่ยนไซซ์ ของผิดสี ตำหนิ = หลังขาย"},
    "topup": {"name": "ร้านรับเติมเกมและบัตรเติมเงิน",
              "labels": {"shipping": "ชำระแล้ว [รอเติม]", "done": "เติมแล้ว [เสร็จสิ้น]", "after_sale": "ปัญหาหลังเติม"},
              "hints": "ไม่มีการส่งของ · ส่ง ID/UID หรือเลือกแพ็กเกจ = สนใจ · โอนแล้วแต่ร้านยังไม่ยืนยัน = รอเติม · ร้านบอกว่าเติมเข้าแล้ว = เสร็จสิ้น"
                       " · เติมไม่เข้า เติมผิด ID = ปัญหาหลังเติม"},
}


def get(db) -> dict:
    """{"type", "name", "about", "labels", "hints"} for this shop (general when not set)."""
    row = db.execute("SELECT v FROM kv WHERE k='shop_profile'").fetchone() if db is not None else None
    try:
        saved = json.loads(row[0]) if row and row[0] else {}
    except ValueError:
        saved = {}
    kind = saved.get("type") if saved.get("type") in PROFILES else "general"
    return {"type": kind, "about": str(saved.get("about") or "")} | {k: PROFILES[kind][k] for k in ("name", "labels", "hints")}


def save(db, kind: str, about: str) -> dict:
    if kind not in PROFILES:
        raise ValueError("ไม่มีประเภทร้านนี้")
    db.execute("INSERT OR REPLACE INTO kv VALUES ('shop_profile', ?)",
               (json.dumps({"type": kind, "about": " ".join(str(about or "").split())[:200]}, ensure_ascii=False),))
    db.commit()
    return get(db)
