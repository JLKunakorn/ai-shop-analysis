"""Rule-based first guess at each customer's stage, plus which products (models.txt) they ask about.
A stage set by the shop or the AI (labels table) always wins over this guess."""
import re
from datetime import datetime, timedelta, timezone

# shortcut: keyword lists miss slang and typos; the AI or the shop corrects the stage when they do.
# Shops send payment and installment info to everyone who asks, so those words only count from the customer.
PAID = ["โอนแล้ว", "โอนเงินแล้ว", "สลิป", "ชำระแล้ว", "จ่ายแล้ว"]
RECEIVED = ["ได้รับของแล้ว", "ได้ของแล้ว", "ของถึงแล้ว"]  # customer side: the sale is finished
SHIPPED = ["เลขพัสดุ", "จัดส่งแล้ว", "ส่งของแล้ว", "ขอบคุณที่อุดหนุน"]  # shop side, only said after a sale
DEPOSIT = ["มัดจำ", "วางจอง", "จองไว้"]
CLAIM = ["เคลม", "เสียแล้ว", "เสียหาย", "ชำรุด", "พัง", "ใช้ไม่ได้", "เปิดไม่ติด", "คืนของ", "คืนเงิน"]  # not "เสีย": เสียดาย, เสียง
INSTALLMENT = ["ผ่อน", "0%", "งวด", "บัตรเครดิต"]
INTEREST = ["สนใจ", "ราคา", "เท่าไหร่", "เท่าไร", "ยังมี", "ลดได้", "ขอคิด", "ลังเล", "เทียบ", "ต่างกัน", "ดีไหม", "แนะนำ", "มือสอง", "ประกัน"]
SHIPPING_DAYS = 7  # "shipped" counts as on the way for this long, then as done

# order = how the page lists them. "ผ่อน-เลยกำหนด" is not a stage: it is a flag on ผ่อน from the ledger.
STAGE_LABEL = {
    "not_bought": "ยังไม่ซื้อ",
    "interested": "สนใจ",
    "reserved": "จองแล้ว/มัดจำ",
    "installment": "ผ่อน",
    "shipping": "ซื้อแล้ว [กำลังส่ง]",
    "done": "ซื้อแล้ว [เสร็จสิ้น]",
    "forfeited": "สละสิทธิ์/ยกเลิก",
    "after_sale": "เคลม/ปัญหาหลังขาย",
}
# The page shows these groups first and the stages inside a group second. Only the page groups them:
# each customer keeps their own stage, so nothing is merged in the data (a POS can still tell shipping from done).
GROUPS = {"open": "ยังไม่ซื้อ", "installment": "ผ่อน", "bought": "ซื้อแล้ว", "after": "หลังขาย"}
STAGE_GROUP = {"not_bought": "open", "interested": "open", "reserved": "open", "forfeited": "open",
               "installment": "installment", "shipping": "bought", "done": "bought", "after_sale": "after"}


def _has(texts: list[str], words: list[str]) -> bool:
    return any(w in t.lower() for t in texts for w in words)


def _norm(s: str) -> str:
    return re.sub(r"[\s\-_]", "", s.lower())


def find_models(text: str, models: list[str]) -> list[str]:
    """Models mentioned, ignoring case, spaces and dashes, with or without the brand
    ("a7iv" finds "Sony A7 IV"). Names under 3 characters need the brand ("Nikon Zf").
    shortcut: substring match, so "X-T5" also hits "X-T50"; list the longer model too if you sell both."""
    t = _norm(text)
    found = []
    for m in models:
        bare = _norm(m.split(" ", 1)[-1])
        if _norm(m) in t or (len(bare) >= 3 and bare in t):
            found.append(m)
    return found


def budget(texts: list[str]) -> int | None:
    """Largest "งบ ..." figure, e.g. "งบ 30,000", "งบ 3 หมื่น", "งบ 25k"."""
    found = []
    for t in texts:
        for num, unit in re.findall(r"งบ\D{0,10}([\d][\d,\.]*)\s*(k|K|พัน|หมื่น|แสน)?", t):
            n = float(num.replace(",", ""))
            found.append(int(n * {"k": 1e3, "K": 1e3, "พัน": 1e3, "หมื่น": 1e4, "แสน": 1e5}.get(unit, 1)))
    return max(found) if found else None


def _aware(s: str) -> datetime:
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def classify(msgs: list[dict], models: list[str], now: datetime, inst: dict | None = None) -> dict:
    """msgs: one customer's messages ({text, from_shop, at}); inst: their installments row, if any."""
    theirs = [m["text"] for m in msgs if not m["from_shop"]]
    ours = [m["text"] for m in msgs if m["from_shop"]]
    last = max((_aware(m["at"]) for m in msgs), default=now)
    shipped_at = max((_aware(m["at"]) for m in msgs if m["from_shop"] and _has([m["text"]], SHIPPED)), default=None)
    if inst and inst.get("forfeited"):
        stage = "forfeited"
    elif inst and inst.get("balance") != 0:
        stage = "installment"
    elif _has(theirs, CLAIM) and (shipped_at or inst or _has(theirs, RECEIVED)):
        stage = "after_sale"
    elif _has(theirs, RECEIVED) or inst:
        stage = "done"
    elif shipped_at:
        stage = "shipping" if now - shipped_at <= timedelta(days=SHIPPING_DAYS) else "done"
    elif _has(theirs + ours, DEPOSIT) and _has(theirs, PAID + ["โอน"]):
        stage = "reserved"
    elif _has(theirs, PAID):
        stage = "shipping"
    elif _has(theirs, INTEREST):
        stage = "interested"
    else:
        stage = "not_bought"
    return {
        "stage": stage,
        "installment": _has(theirs, INSTALLMENT),
        "models": sorted({m for t in theirs for m in find_models(t, models)}),
        "budget": budget(theirs),
        "last": last,
    }
