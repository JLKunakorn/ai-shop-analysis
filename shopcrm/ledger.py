"""Installments read from the shop's own messages. No AI: the shop writes them in a fixed shape.

  card (shop):           Canon ixus 65   [4690฿]
                         1450  เหลือยอด  3240
                         ┈┈┈┈┈┈┈┈┈┈┈┈
                         19/09/69 - 19/11/69
  running total (shop):  Ixus 65 ( 750 )        -> paid so far 750
  slip (customer):       a picture the customer sends; its amount is the next rise in the running total

Each kind goes in its own table (see db.py) so balances, cards and slips never mix.
"""
import re
from datetime import date, datetime, timedelta, timezone

NUM = r"(\d[\d,]*)"
CARD = re.compile(r"\[\s*" + NUM + r"\s*฿?\s*\][\s\S]*?" + NUM + r"\s*เหลือยอด\s*" + NUM)
ITEM = re.compile(r"([^\n\[]{2,60}?)\s*\[\s*\d")
PERIOD = re.compile(r"(\d{1,2})\s*/\s*([^\s/\-]{1,6})\s*/\s*(\d{2,4})\s*[-–]\s*(\d{1,2})\s*/\s*([^\s/\-]{1,6})\s*/\s*(\d{2,4})")
TOTAL = re.compile(r"^\s*([^\n()\[\]]{2,40}?)\s*\(\s*" + NUM + r"\s*\)?\s*$")
THAI_MONTHS = ["มค", "กพ", "มีค", "เมย", "พค", "มิย", "กค", "สค", "กย", "ตค", "พย", "ธค"]
SLIP_KINDS = {"media", "raven_media"}  # a picture; stickers and reels are other kinds
SLIP_WINDOW = timedelta(hours=48)  # a slip counts for the next running total within this time
FORFEIT = ["ถือว่าสละสิทธิ์", "สละสิทธิ์แล้ว", "ขอยกเลิกในการผ่อน", "ยกเลิกการผ่อนแล้ว"]  # said once it is final, not as a warning
PERIOD_DAYS = {"day": 1, "week": 7, "month": 31}
EVERY = [("day", re.compile(r"รายวัน|ทุกวัน(?!ที่)")), ("week", re.compile(r"รายอาทิตย์|รายสัปดาห์|ทุกอาทิตย์|ทุกสัปดาห์")), ("month", re.compile(r"รายเดือน|ทุกเดือน"))]

# A customer picture that looks like a payment slip: something that follows it says money came in.
# Only a flag for the shop or the AI to check; it never sets a stage.
SLIP_NEAR = timedelta(hours=3)
SHOP_GOT = re.compile(r"รับยอด|ได้รับยอด|รับเงิน|ยอดเข้า|เงินเข้าแล้ว|❌|✅")
SHOP_ASKS_ADDRESS = re.compile(r"^.{0,6}ที่อยู่.{0,12}$")
NOT_PAID = re.compile(r"ยังไม่เข้า|ไม่เข้า|ตัดต่อ")
CUSTOMER_PAID = re.compile(r"โอนแล้ว|โอนให้แล้ว|โอนเรียบร้อย|^เรียบร้อย|ส่งยอด|สลิป|โอนยอด|โอนจอง|มาผ่อน")
ADDRESS = re.compile(r"\b\d{5}\b[\s\S]*\b0\d{1,2}[-\s]?\d{3}[-\s]?\d{4}\b|\b0\d{1,2}[-\s]?\d{3}[-\s]?\d{4}\b[\s\S]*\b\d{5}\b"
                     r"|(ต\.|ตำบล|แขวง)[\s\S]*(อ\.|อำเภอ|เขต|จ\.|จังหวัด)|(บ้านเลขที่|หมู่บ้าน|ม\.\s*\d|ซอย|ซ\.)[\s\S]*\d")


def _n(s: str) -> int:
    return int(s.replace(",", ""))


def _aware(s: str) -> datetime:
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _date(d: str, m: str, y: str) -> str | None:
    """'19','09','69' or '19','พย','69' -> '2026-11-19'. Thai years (69 = 2569) become AD."""
    mm = m.replace(".", "")
    month = int(mm) if mm.isdigit() else next((i + 1 for i, t in enumerate(THAI_MONTHS) if mm.startswith(t)), 0)
    year = int(y) + (2500 if len(y) == 2 else 0)
    year -= 543 if year > 2400 else 0
    try:
        return date(year, month, int(d)).isoformat()
    except ValueError:
        return None


# other ways the shop writes a card:
#   S3000 [สีชมพู]  2790฿ / 300 เหลือยอด 2490          (a colour in the brackets, the price after it)
#   ixus 230 hs (5900฿) / 3550 ยอดเหลือ 2350          (the price in brackets, "ยอดเหลือ")
#   📍Samsung es30 / 2,690.- / 22/10/69 ยอด 2,690-300 = 2,390 / 01/11/69 ยอด 2,390-300=2,090   (a running subtraction)
PRICE_TAG = re.compile(r"\[\s*" + NUM + r"\s*฿?\s*\]|\(\s*" + NUM + r"\s*฿\s*\)|" + NUM + r"\s*(?:฿|\.-)")
LEFT = re.compile(NUM + r"\s*(?:เหลือยอด|ยอดเหลือ)\s*" + NUM)
STEP = re.compile(r"ยอด\s*" + NUM + r"\s*-\s*" + NUM + r"\s*=\s*" + NUM)
SAYS_LEFT = re.compile(r"^\s*(?:จะ)?(?:เหลือยอด|ยอดเหลือ|ยอดที่เหลือ(?:เป็น)?|คงเหลือ)\s*" + NUM + r"\s*(?:฿|บาท)?\s*\S{0,12}\s*$")


def _first_line_item(text: str) -> str:
    """The item as the card's first line names it, without the price, emoji and slashes around it."""
    line = text.strip().splitlines()[0] if text.strip() else ""
    tag = PRICE_TAG.search(line)
    name = line[:tag.start()] if tag else line
    return re.sub(r"^[^\w฀-๿]+|[\s/]+$", "", name).strip()[:60]


def parse_card(text: str) -> dict | None:
    text = (text or "").replace("‎", "").replace("‏", "")  # direction marks pasted in from the phone
    m = CARD.search(text)
    p = PERIOD.search(text)
    every = next((k for k, pat in EVERY if pat.search(text)), None)  # "รายอาทิตย์" under the dates
    period = {"start": _date(*p.groups()[:3]) if p else None, "end": _date(*p.groups()[3:]) if p else None}
    extra = {"every": every} if every else {}
    if m:
        item = ITEM.search(text)
        return {"item": item.group(1).strip(" /") if item else "",
                "price": _n(m.group(1)), "paid": _n(m.group(2)), "balance": _n(m.group(3))} | period | extra
    left = LEFT.search(text)
    if left:
        tag = PRICE_TAG.search(text[:left.start()])
        if tag:
            return {"item": _first_line_item(text), "price": _n(next(g for g in tag.groups() if g)),
                    "paid": _n(left.group(1)), "balance": _n(left.group(2))} | period | extra
    steps = STEP.findall(text)
    if steps:
        price, balance = _n(steps[0][0]), _n(steps[-1][2])
        return {"item": _first_line_item(text), "price": price, "paid": price - balance, "balance": balance} | period | extra
    return None


def find_slips(msgs: list[dict]) -> list[dict]:
    """Customer pictures that look like payment slips, oldest first: [{"id", "at", "why"}].
    Looks at what comes after each picture, up to the customer's next picture: the shop's card or running
    total (within SLIP_WINDOW), or within SLIP_NEAR the shop saying the money came in, the shop asking for the
    address, the customer sending an address, or the customer saying they paid (within 10 minutes).
    The shop saying the money did not arrive cancels it."""
    msgs = sorted(msgs, key=lambda m: m["at"])
    out = []
    for i, m in enumerate(msgs):
        if m["from_shop"] or m.get("kind") not in SLIP_KINDS:
            continue
        at, why = _aware(m["at"]), None
        for n in msgs[i + 1:]:
            gap, t = _aware(n["at"]) - at, (n.get("text") or "").strip()
            if gap > SLIP_WINDOW or (not n["from_shop"] and n.get("kind") in SLIP_KINDS):
                break
            if n["from_shop"] and NOT_PAID.search(t):
                why = None
                break
            if n["from_shop"] and (parse_card(t) or parse_total(t)):
                why = why or "ร้านลงยอด"
            elif gap > SLIP_NEAR:
                continue
            elif n["from_shop"] and SHOP_GOT.search(t):
                why = why or "ร้านรับยอด"
            elif n["from_shop"] and SHOP_ASKS_ADDRESS.search(t) and "โอน" not in t:
                why = why or "ร้านขอที่อยู่"
            elif not n["from_shop"] and ADDRESS.search(t):
                why = why or "ลูกค้าส่งที่อยู่"
            elif not n["from_shop"] and CUSTOMER_PAID.search(t) and gap <= timedelta(minutes=10):
                why = why or "ลูกค้าบอกว่าโอน"
        if why:
            out.append({"id": m["id"], "at": m["at"], "why": why})
    return out


def _key(s: str) -> str:
    return re.sub(r"[\s\-_.]", "", (s or "").lower())


def same_item(a: str, b: str) -> bool:
    """'Ixus 65' and 'Canon ixus 65' are the same item; the shop shortens names in running totals."""
    a, b = _key(a), _key(b)
    return bool(a and b) and (a in b or b in a)


def parse_total(text: str) -> tuple[str, int] | None:
    """'Ixus 65 ( 750 )' -> ('Ixus 65', 750). Shop messages only."""
    m = TOTAL.match(text or "")
    return (m.group(1).strip(), _n(m.group(2))) if m and not m.group(1).strip().isdigit() else None


def scan(customer_id: str, msgs: list[dict]) -> dict:
    """Read one chat (any order, needs id/from_shop/text/at, kind when known).
    Returns {"installment": row or None, "payments": [...], "slips": [...], "forfeited": bool}."""
    msgs = sorted(msgs, key=lambda m: m["at"])
    inst, payments, slips, open_slips = None, [], [], []
    last_total, forfeited = None, False
    for m in msgs:
        text = m.get("text") or ""
        if not m["from_shop"]:
            if m.get("kind") in SLIP_KINDS:
                open_slips.append(m)  # a slip only if a payment follows (could be a photo of the product)
            continue
        if inst and any(w in text for w in FORFEIT) and "ถ้า" not in text:  # "ถ้าไม่มา...จะถือว่าสละสิทธิ์" is only a warning
            forfeited = True
        card = parse_card(text)
        said = SAYS_LEFT.search(text) if inst and not card else None
        if said:  # "จะเหลือยอด 1400", "เหลือยอด 2700" with no card: the shop says what is left now
            inst["balance"], inst["balance_at"] = _n(said.group(1)), m["at"]
            continue
        if card:
            if inst and inst.get("card") and not same_item(card["item"], inst["item"]):
                last_total = None  # a card for another item: a new plan; earlier payments stay with the old item
            inst = (inst or {}) | card | {"card": text.strip(), "card_at": m["at"]}
            forfeited = False  # a new card after a warning means the plan goes on
            paid = card["paid"]
        else:
            t = parse_total(text)
            if not t:
                continue
            paid = t[1]
            if inst is None:
                inst = {"item": t[0], "price": None, "paid": paid, "balance": None, "start": None, "end": None, "card": "", "card_at": None}
            elif not same_item(t[0], inst["item"]) or (inst.get("price") and paid > inst["price"]):
                continue  # a price quote for something else, not this plan's running total
        if last_total is None or paid > last_total:
            at = _aware(m["at"])
            slip = next((s for s in reversed(open_slips) if timedelta(0) <= at - _aware(s["at"]) <= SLIP_WINDOW), None)
            payments.append({"id": m["id"], "customer_id": customer_id, "at": m["at"], "item": inst["item"], "paid_total": paid,
                             "amount": paid - (last_total or 0), "slip_id": slip["id"] if slip else None})
            if slip:
                slips.append({"id": slip["id"], "customer_id": customer_id, "at": slip["at"]})
            open_slips = []
            inst["last_paid_at"] = m["at"]
        if not card and inst.get("balance") is not None and paid > (inst.get("paid") or 0):
            inst["balance"] = max(0, inst["balance"] - (paid - inst["paid"]))
        inst["paid"] = max(paid, inst.get("paid") or 0)
        last_total = max(paid, last_total or 0)
    if inst and not inst["card"] and not any("ผ่อน" in (m.get("text") or "") for m in msgs):
        inst, payments, slips = None, [], []  # a "Name ( 1234 )" line alone, with no card and no ผ่อน, is not an installment
    if inst:
        inst = {"customer_id": customer_id, "every": None, "min_amount": None, "last_paid_at": None, "balance_at": None} | inst
    return {"installment": inst, "payments": payments, "slips": slips, "forfeited": forfeited}


def status(inst: dict, last_customer_at: str | None, now: datetime) -> dict:
    """Overdue facts for one installment. every/min_amount come from the shop (default: weekly)."""
    days = PERIOD_DAYS.get(inst.get("every") or "week", 7)
    last_paid = inst.get("last_paid_at") or inst.get("card_at")
    since_paid = (now - _aware(last_paid)).days if last_paid else None
    late = max(0, since_paid - days) if since_paid is not None else 0
    past_end = bool(inst.get("end") and inst.get("balance") and date.fromisoformat(inst["end"]) < now.date())
    if past_end:
        late = max(late, (now.date() - date.fromisoformat(inst["end"])).days)
    bal, least = inst.get("balance"), inst.get("min_amount")
    due = bal if past_end or not least else min(least, bal) if bal is not None else least
    return {
        "late_days": late,
        "past_end": past_end,
        "silent_days": (now - _aware(last_customer_at)).days if last_customer_at else None,
        "due": due,
        "done": inst.get("balance") == 0,
    }


def baht(n) -> str:
    return f"{n:,}" if isinstance(n, int) else "-"


def thai_date(iso: str | None) -> str:
    """'2026-11-19' -> '19/11/69', the way the shop writes it."""
    if not iso:
        return ""
    d = date.fromisoformat(iso)
    return f"{d.day:02d}/{d.month:02d}/{(d.year + 543) % 100:02d}"


def card(inst: dict) -> str:
    """The shop's card rebuilt from the current numbers, so a draft never shows an old balance."""
    period = f"{thai_date(inst.get('start'))} - {thai_date(inst.get('end'))}" if inst.get("end") else ""
    price = f"   [{inst['price']}฿]" if inst.get("price") else ""
    lines = [f"{inst.get('item') or ''}{price}", f"{inst.get('paid') or 0}  เหลือยอด  {inst['balance'] if inst.get('balance') is not None else '-'}"]
    return "\n".join(lines + (["┈┈┈┈┈┈┈┈┈┈┈┈", period] if period else []))


REMINDER = "อย่าลืมมาผ่อนนะคะ🙇🏻‍♀️{due_line}\n\n{card}"
REMINDER_END = "ครบกำหนดปิดยอด {end} แล้วนะคะ รบกวนลูกค้าแจ้งทางร้านด้วยนะคะว่าจะผ่อนต่อยังไง🙇🏻‍♀️\n\n{card}"


def reminder(inst: dict, st: dict) -> str | None:
    """A draft in the shop's own wording; the shop reads it and presses send.
    None for plans that need no reminder (paid off, forfeited, or not late)."""
    if st["done"] or inst.get("forfeited") or not (st["late_days"] or st["past_end"]):
        return None
    due_line = f" งวดนี้ขั้นต่ำ {baht(st['due'])}฿" if inst.get("min_amount") and not st["past_end"] else ""
    return (REMINDER_END if st["past_end"] else REMINDER).format(end=thai_date(inst.get("end")), due_line=due_line, card=card(inst))
