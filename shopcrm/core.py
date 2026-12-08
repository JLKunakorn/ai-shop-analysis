"""Queries shared by the command line and the web app."""
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import ledger
from . import pictures
from . import profile
from .classify import GROUPS, STAGE_GROUP, STAGE_LABEL, classify, find_models

def load_models(path: str) -> list[str]:
    p = Path(path)
    return [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")] if p.exists() else []


UNSORTED = "unsorted"  # no stage yet: only the AI (after reading the whole chat) or the shop sets one
CHASE_DAYS = 7  # a late instalment the shop messaged within this many days counts as chased, not waiting


def customers(db, models: list[str], now: datetime) -> list[dict]:
    """Every customer. The stage comes only from the shop or the AI; nothing is guessed from keywords.
    Models, budget and installment numbers are facts read from the chat and shown alongside."""
    labels = {r["customer_id"]: dict(r) for r in db.execute("SELECT * FROM labels")}
    insts = {r["customer_id"]: dict(r) for r in db.execute("SELECT * FROM installments")}
    for cid, inst in shop_balances(db, insts).items():
        insts[cid] = inst
    queued = {r[0] for r in db.execute("SELECT customer_id FROM ai_queue")}
    known = stages(db)
    slip_rows = slips_by_year(db)["rows"] if db.execute("SELECT 1 FROM sqlite_master WHERE name='pictures'").fetchone() else []
    paid_to = slip_receivers(slip_rows)
    unposted = _unposted_slips(slip_rows)
    chats: dict[str, list[dict]] = {}
    for m in db.execute("SELECT id, customer_id, text, from_shop, at, kind FROM messages ORDER BY customer_id, at"):  # one query, not one per chat
        chats.setdefault(m["customer_id"], []).append(dict(m))
    rows = []
    for c in db.execute("SELECT * FROM customers"):
        msgs = chats.get(c["id"])
        if not msgs:
            continue
        inst = insts.get(c["id"])
        if inst and inst.get("balance"):
            inst = _less_unposted(inst, unposted.get(c["id"], []))
        facts = classify(msgs, models, now, inst)
        del facts["stage"]  # a keyword guess; not used as a stage any more
        r = {"id": c["id"], "name": c["name"], "username": c["username"], "pic": c["pic"], "messages": len(msgs),
             "history_done": bool(c["history_done"]), "preview": msgs[-1]["text"][:80], "preview_from_shop": bool(msgs[-1]["from_shop"]),
             "ai_queued": c["id"] in queued, "stage": UNSORTED, "set_by": "", "note": "", "unsure": False, "extra": [],
             "receivers": paid_to.get(c["id"], []),
             "slips": len(ledger.find_slips(msgs))} | facts  # pictures that look like payment slips: a hint, never a stage
        lab = labels.get(c["id"])
        if lab:
            r["note"] = lab["note"] or ""
            if lab["stage"] in known:
                r |= {"stage": lab["stage"], "set_by": lab["by"], "unsure": bool(lab["unsure"]) and lab["by"] == "ai"}
            r["extra"] = [k for k in _extra(lab) if k in known and k != r["stage"]]
        # installment numbers are facts from the shop's cards, so overdue shows even before anyone sorts the chat;
        # once the chat is sorted, only an installment label gets overdue and a reminder (done/shipping/after_sale paid up)
        active = inst and not inst["forfeited"] and inst["balance"] != 0 and (r["stage"] == UNSORTED or known[r["stage"]]["group"] == "installment")
        if inst:
            last_customer = max((m["at"] for m in msgs if not m["from_shop"]), default=None)
            st = ledger.status(inst, last_customer, now)
            r["plan"] = inst | st | {"draft": ledger.reminder(inst, st) if active else None}
            late = bool(active and (st["late_days"] or st["past_end"]))
            # chased: the shop wrote after the last payment (not the card posted that day) within the past week
            paid = inst.get("last_paid_at") or inst.get("card_at")
            r["chased"] = late and any(m["from_shop"] and (not paid or m["at"][:10] > paid[:10]) and (now - ledger._aware(m["at"])).days <= CHASE_DAYS for m in msgs)
            r["overdue"] = late and not r["chased"]
        else:
            r["plan"], r["overdue"], r["chased"] = None, False, False
        rows.append(r)
    return sorted(rows, key=lambda r: r["last"], reverse=True)


def shop_balances(db, insts: dict) -> dict[str, dict]:
    """Installments with the balance the shop set by hand. The shop's number holds until the shop posts a newer
    card in the chat; payments read from the chat after it (running totals) come off it."""
    out = {}
    for ov in db.execute("SELECT * FROM balance_set"):
        inst = dict(insts.get(ov["customer_id"]) or {})
        if inst.get("card_at") and inst["card_at"] > ov["at"]:
            continue  # a card written after the shop's number: the card is newer
        later = db.execute("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE customer_id=? AND at > ?", (ov["customer_id"], ov["at"])).fetchone()[0]
        price = ov["price"] if ov["price"] is not None else inst.get("price")
        balance = max(0, ov["balance"] - later)
        base = {"customer_id": ov["customer_id"], "item": "", "price": None, "paid": None, "start": None, "end": None, "every": None,
                "min_amount": None, "card": "", "card_at": ov["at"], "last_paid_at": None, "forfeited": 0}
        out[ov["customer_id"]] = base | inst | {"item": ov["item"] or inst.get("item") or "", "price": price, "balance": balance,
                                                "paid": price - balance if price else inst.get("paid"), "set_at": ov["at"], "forfeited": 0}
    return out


def set_balance(db, customer_id: str, balance: int | None, now: datetime, price: int | None = None, item: str = "") -> None:
    """The shop sets what is still owed (and the price, when no card says it). balance None = back to the chat's card."""
    if balance is None:
        db.execute("DELETE FROM balance_set WHERE customer_id=?", (customer_id,))
    else:
        if balance < 0 or (price is not None and (price < 0 or balance > price)):
            raise ValueError("ยอดคงเหลือต้องไม่ติดลบ และไม่เกินราคา")
        db.execute("INSERT OR REPLACE INTO balance_set VALUES (?, ?, ?, ?, ?)", (customer_id, balance, price, item.strip()[:60], now.isoformat()))
    db.commit()


def _extra(lab) -> list[str]:
    """More stages the shop ticked for this customer besides the main one (a JSON list in labels.extra)."""
    try:
        v = json.loads(lab["extra"] or "[]")
    except (ValueError, IndexError, KeyError):
        return []
    return [k for k in v if isinstance(k, str)] if isinstance(v, list) else []


def _unposted_slips(rows: list[dict]) -> dict[str, list[dict]]:
    """customer id -> slips the shop surely got (a receiver of the shop's, an amount read or checked), oldest first."""
    out: dict[str, list[dict]] = {}
    for r in rows:
        if r["status"] in ("auto", "checked") and r["sure"] and r["amount"]:
            out.setdefault(r["customer_id"], []).append(r)
    return out


def _less_unposted(inst: dict, slips: list[dict]) -> dict:
    """The balance minus slips sent after the shop last wrote one (card, running total, "เหลือยอด", or a number set
    on the page): the shop got the money but has not written a new card yet."""
    marks = [inst.get(k) for k in ("card_at", "last_paid_at", "balance_at", "set_at") if inst.get(k)]
    if not marks:
        return inst
    since = max(ledger._aware(t) for t in marks)
    later = [s for s in slips if datetime.fromisoformat(s["at"]) > since]
    if not later:
        return inst
    got = sum(s["amount"] for s in later)
    paid = inst.get("paid")
    return inst | {"balance": max(0, inst["balance"] - int(got)), "paid": paid + int(got) if paid is not None else None,
                   "unposted": got, "unposted_n": len(later),
                   "last_paid_at": max(later, key=lambda s: s["at"])["at"]}


def slip_receivers(rows: list[dict]) -> dict[str, list[str]]:
    """customer id -> the shop's receivers their counted slips went to (matched by the system or checked by the shop)."""
    out: dict[str, list[str]] = {}
    for r in rows:
        if r["status"] in ("auto", "checked") and r["receiver"] and r["receiver"] not in out.setdefault(r["customer_id"], []):
            out[r["customer_id"]].append(r["receiver"])
    return {k: v for k, v in out.items() if v}


def stages(db) -> dict[str, dict]:
    """Every stage a customer can have: the built-in ones, then the ones the shop added on the page.
    key -> {"label", "group" (a GROUPS key, or "" = shown as its own group), "custom"}."""
    names = profile.get(db)["labels"] if db is not None else {}  # a top-up shop has nothing to ship: "รอเติม", not "กำลังส่ง"
    out = {k: {"label": names.get(k, v), "group": STAGE_GROUP[k], "custom": False} for k, v in STAGE_LABEL.items()}
    for r in db.execute("SELECT key, label, grp FROM custom_stages ORDER BY at, key"):
        out[r["key"]] = {"label": r["label"], "group": r["grp"] if r["grp"] in GROUPS else "", "custom": True}
    return out


def stage_labels(db=None) -> dict:
    return {UNSORTED: "ยังไม่ได้วิเคราะห์"} | ({k: s["label"] for k, s in stages(db).items()} if db is not None else STAGE_LABEL)


def add_stage(db, label: str, group: str, now: datetime) -> str:
    """A stage the shop made on the page. Returns its key."""
    label = " ".join(label.split())[:40]
    if not label:
        raise ValueError("ใส่ชื่อหมวดก่อน")
    if label in stage_labels(db).values():
        raise ValueError(f"มีหมวด {label} อยู่แล้ว")
    key = "c" + now.strftime("%y%m%d%H%M%S%f")
    db.execute("INSERT INTO custom_stages VALUES (?, ?, ?, ?)", (key, label, group if group in GROUPS else "", now.isoformat()))
    db.commit()
    return key


def rename_stage(db, key: str, label: str) -> None:
    label = " ".join(label.split())[:40]
    if not label:
        raise ValueError("ใส่ชื่อหมวดก่อน")
    if db.execute("UPDATE custom_stages SET label=? WHERE key=?", (label, key)).rowcount != 1:
        raise ValueError("แก้ได้เฉพาะหมวดที่ร้านเพิ่มเอง")
    db.commit()


def delete_stage(db, key: str) -> int:
    """Removes a shop-made stage. Its customers go back to "not sorted yet" (notes stay). Returns how many."""
    if db.execute("DELETE FROM custom_stages WHERE key=?", (key,)).rowcount != 1:
        raise ValueError("ลบได้เฉพาะหมวดที่ร้านเพิ่มเอง")
    n = db.execute("UPDATE labels SET stage=NULL, by='', unsure=0 WHERE stage=?", (key,)).rowcount
    for r in db.execute("SELECT customer_id, extra FROM labels WHERE extra LIKE ?", (f'%"{key}"%',)).fetchall():
        db.execute("UPDATE labels SET extra=? WHERE customer_id=?", (json.dumps([k for k in _extra(r) if k != key]), r["customer_id"]))
    db.commit()
    return n


KEEP = object()  # set_label(stage=KEEP): change only the note


def set_label(db, customer_id: str, stage, note: str | None, by: str, now: datetime, unsure: bool = False,
              extra: list[str] | None = None) -> None:
    """by = 'manual' (the shop) or 'ai'. The AI never overwrites a stage the shop set by hand.
    unsure = the AI's best guess, to be checked by the shop (shown as its own group); a shop edit clears it.
    stage None = back to the rules, KEEP = leave it; note None = keep the note.
    extra = more stages the shop ticked besides the main one; None = keep them."""
    if stage not in (None, KEEP) and stage not in stages(db):
        raise ValueError(f"ไม่มีหมวด {stage}")
    old = db.execute("SELECT * FROM labels WHERE customer_id=?", (customer_id,)).fetchone()
    old_stage, old_by = (old["stage"], old["by"]) if old else (None, "")
    if stage is KEEP or (by == "ai" and old_by == "manual" and old_stage):
        stage, set_by = old_stage, old_by
    else:
        set_by = by if stage else ""
    flag = int(unsure) if by == set_by == "ai" else 0
    if stage == old_stage and set_by == old_by == "ai" and by == "manual":
        flag = old["unsure"]  # the shop edited only the note: the AI's doubt stays visible
    known = stages(db)
    more = [k for k in (extra if extra is not None else (_extra(old) if old else [])) if k in known and k != stage]
    db.execute("INSERT OR REPLACE INTO labels (customer_id, stage, note, by, at, unsure, extra) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (customer_id, stage, note if note is not None else (old["note"] if old else ""), set_by, now.isoformat(), flag,
                json.dumps(list(dict.fromkeys(more)))))
    if by == "ai":  # done by the AI, whether or not the shop's stage won
        db.execute("DELETE FROM ai_queue WHERE customer_id=?", (customer_id,))
    db.commit()


def model_counts(db, people: list[dict], models: list[str]) -> list[tuple[str, int, int]]:
    """(model, customers asking in chat, mentions in comments), most popular first."""
    chat = Counter(m for p in people for m in p["models"])
    comments = Counter(m for (t,) in db.execute("SELECT text FROM comments") for m in find_models(t, models))
    return sorted(((m, chat[m], comments[m]) for m in set(chat) | set(comments)), key=lambda x: -(x[1] + x[2]))


def top_posts(db, models: list[str], limit: int = 20) -> list[dict]:
    shared = Counter(l.rstrip("/") for (l,) in db.execute("SELECT link FROM messages WHERE link != ''"))
    out = []
    for p in db.execute("SELECT * FROM posts ORDER BY likes + comments DESC LIMIT ?", (limit,)):
        said = " ".join(t for (t,) in db.execute("SELECT text FROM comments WHERE post_id=?", (p["id"],)))
        out.append(dict(p) | {"shared": shared[p["url"].rstrip("/")], "models": find_models(p["caption"] + " " + said, models)})
    return out


THAI_TZ = timezone(timedelta(hours=7))  # the shop's year and dates are Thai time
PRICE = re.compile(r"(?<![\d/.:,])(\d{1,3}(?:,\d{3})+|\d{3,6})(?![\d/:])")
PRICE_LOOKBACK = timedelta(hours=24)


def _price_before(msgs: list[dict], i: int) -> int | None:
    """The last amount the shop wrote within a day before message i (a price quote or "รวมยอด 3000"), or None."""
    at = ledger._aware(msgs[i]["at"])
    for m in reversed(msgs[:i]):
        if at - ledger._aware(m["at"]) > PRICE_LOOKBACK:
            break
        if m["from_shop"] and m.get("text"):
            found = [int(x.replace(",", "")) for x in PRICE.findall(m["text"])]
            # not laughter ("555", "56555") and not a Thai year ("2569")
            found = [n for n in found if 100 <= n <= 200000 and not set(str(n)) <= {"5", "6"} and not 2550 <= n <= 2600]
            if found:
                return found[-1]
    return None


def slips_by_year(db, year: int | None = None) -> dict:
    """Every picture that looks like a payment slip, in all stored chats, for one year (Thai time), oldest first.
    amount: the shop's installment running total for that slip when there is one (exact), else the last price the
    shop wrote within a day before it (a guess), else None. The pictures stay on Instagram; this lists them."""
    paid = {r["slip_id"]: r["amount"] for r in db.execute("SELECT slip_id, amount FROM payments WHERE slip_id IS NOT NULL")}
    who = {r["id"]: dict(r) for r in db.execute("SELECT id, name, username FROM customers")}
    labels = stage_labels(db)
    stage = {r["customer_id"]: r["stage"] for r in db.execute("SELECT customer_id, stage FROM labels") if r["stage"] in labels}
    chats: dict[str, list[dict]] = {}
    for m in db.execute("SELECT id, customer_id, text, from_shop, at, kind FROM messages ORDER BY customer_id, at"):
        chats.setdefault(m["customer_id"], []).append(dict(m))
    pictures.ensure(db)
    read = {r["message_id"]: dict(r) for r in db.execute("SELECT * FROM pictures WHERE read_at IS NOT NULL OR checked_at IS NOT NULL")}
    people = pictures.receivers(db)
    rows, years = [], set()
    for cid, msgs in chats.items():
        index = {m["id"]: i for i, m in enumerate(msgs)}
        guessed = {s["id"]: s["why"] for s in ledger.find_slips(msgs)}
        ocr_slips = {m["id"] for m in msgs if read.get(m["id"], {}).get("is_slip")}
        for mid in sorted(set(guessed) | ocr_slips, key=index.get):
            pic = read.get(mid)
            checked = (pic or {}).get("checked_at")
            if pic and not pic["is_slip"] and mid not in paid and not checked:
                continue  # the picture was read and it is not a slip (a product photo, a screenshot of a post)
            at = ledger._aware(msgs[index[mid]]["at"]).astimezone(THAI_TZ)
            if checked and pic["checked_amount"] is not None:
                amount, source = pic["checked_amount"], SURE_SHOP
            elif pic and pic["amount"]:
                amount, source = pic["amount"], SURE_OCR
            elif mid in paid:
                amount, source = paid[mid], SURE_CARD
            else:
                amount = _price_before(msgs, index[mid])
                source = "ราคาที่ร้านบอกก่อนโอน (เดา)" if amount else "หายอดไม่เจอ"
            day = (pic or {}).get("slip_date") or at.date().isoformat()  # the date printed on the slip, when it was read
            years.add(int(day[:4]))
            if year and int(day[:4]) != year:
                continue
            c = who.get(cid, {})
            printed = (pic or {}).get("receiver") or ""
            auto = pictures.who_received(((pic or {}).get("ocr") or "").split(pictures.ENG_MARK)[0], printed, people)
            mark = (pic or {}).get("checked_receiver") if checked else None
            rows.append({"id": mid, "customer_id": cid, "name": c.get("name", ""), "username": c.get("username") or "",
                         "stage": labels[stage.get(cid, UNSORTED)], "at": at.isoformat(), "day": day,
                         "why": "อ่านจากรูปแล้วเป็นสลิป" if pic else guessed.get(mid, ""), "amount": amount, "source": source,
                         "receiver": mark if mark not in (None, NOT_SHOP, NOT_SLIP) else ("" if mark else auto), "receiver_printed": printed,
                         "ref": (pic or {}).get("ref") or "", "pic": bool(pic and pic.get("file")), "checked": bool(checked),
                         "excluded": {NOT_SHOP: "โอนให้คนอื่น ไม่นับ", NOT_SLIP: "ไม่ใช่สลิป ไม่นับ"}.get(mark, "")})
    rows.sort(key=lambda r: r["at"])
    seen: dict[str, str] = {}
    for r in rows:  # the same transaction number again = the same transfer sent twice: counted once
        key = pictures.same_ref(r["ref"]) if r["ref"] else ""
        r["dup_of"] = seen.get(key, "") if key and not r["excluded"] else ""
        if key and not r["dup_of"] and not r["excluded"]:
            seen[key] = r["id"]
    counted = [r for r in rows if not r["dup_of"] and not r["excluded"]]
    sure = [r for r in counted if r["source"] in (SURE_OCR, SURE_CARD, SURE_SHOP)]
    for r in rows:
        r["sure"] = r in sure
        r["receiver_key"] = r["receiver"] or ("ยังไม่รู้ผู้รับ" if r["pic"] else "ยังไม่ได้ดึงรูป")
        r["group"] = group_label(db, stage.get(r["customer_id"], UNSORTED))
        r["status"] = ("dup" if r["dup_of"] else "excluded" if r["excluded"] else "checked" if r["checked"]
                       else "unknown" if not r["receiver"] else "guess" if not r["sure"] else "auto")
    return {"years": sorted(years, reverse=True), "year": year, "rows": rows, "count": len(counted),
            "sure": sum(r["amount"] for r in sure), "guess": sum(r["amount"] or 0 for r in counted if r not in sure),
            "no_amount": sum(r["amount"] is None for r in counted), "read": sum(r["source"] in (SURE_OCR, SURE_SHOP) for r in counted),
            "dups": sum(bool(r["dup_of"]) for r in rows), "excluded": sum(bool(r["excluded"]) for r in rows),
            "with_ref": sum(bool(r["ref"]) for r in counted), "to_check": sum(r["status"] in ("unknown", "guess") for r in rows),
            "receivers": [p["name"] for p in people],
            "by_receiver": _totals(counted, "receiver_key"), "by_month": dict(sorted(_totals(counted, "month").items())),
            "by_group": _totals(counted, "group")}


def _totals(rows: list[dict], key: str) -> dict:
    """{value: {"amount", "count", "sure"}} for rows with an amount, biggest first. key "month" = the slip's month."""
    out: dict[str, dict] = {}
    for r in rows:
        if r["amount"]:
            k = r["day"][:7] if key == "month" else r[key]
            t = out.setdefault(k, {"amount": 0.0, "count": 0, "sure": 0.0})
            t["amount"] += r["amount"]
            t["count"] += 1
            t["sure"] += r["amount"] if r["sure"] else 0
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["amount"]))


def group_label(db, stage: str) -> str:
    """The page's group for a stage, by name: ผ่อน, ซื้อแล้ว, ... ("ยังไม่ได้จัดหมวด" for none)."""
    if stage == UNSORTED:
        return "ยังไม่ได้จัดหมวด"
    s = stages(db).get(stage)
    return GROUPS.get(s["group"], s["label"]) if s else "ยังไม่ได้จัดหมวด"


SURE_OCR, SURE_CARD, SURE_SHOP = "อ่านจากสลิป", "ยอดผ่อนที่ร้านลง", "ร้านตรวจแล้ว"
NOT_SHOP, NOT_SLIP = "-", "!"  # what the shop can mark a slip as: paid to someone else / not a slip; neither is counted
SLIP_STATUS = {"auto": "ระบบจับคู่ผู้รับ", "checked": "ร้านตรวจแล้ว", "unknown": "ยังไม่รู้ผู้รับ", "guess": "ยอดเดา/หายอด",
               "dup": "ซ้ำ (ไม่นับ)", "excluded": "ไม่นับ"}
SLIP_CSV_HEADER = ["วันที่ในสลิป", "วันที่ส่งในแชท", "เวลา", "ชื่อ", "IG", "หมวด", "ยอด (บาท)", "ที่มาของยอด", "ผู้รับเงิน (ของร้าน)",
                   "ชื่อผู้รับที่อ่านได้", "เลขที่รายการ", "สถานะ", "ซ้ำกับรหัสข้อความ", "ทำไมคิดว่าเป็นสลิป", "รหัสข้อความ"]


def slip_csv_rows(report: dict) -> list[list]:
    return [[r["day"], r["at"][:10], r["at"][11:16], r["name"], r["username"], r["stage"], r["amount"] if r["amount"] is not None else "",
             r["source"], r["receiver"], r["receiver_printed"], r["ref"], r["excluded"] or SLIP_STATUS[r["status"]], r["dup_of"],
             r["why"], r["id"]] for r in report["rows"]]


CSV_HEADER = ["ชื่อ", "IG", "กลุ่ม", "เลยกำหนด(วัน)", "สินค้าผ่อน", "ราคา", "จ่ายแล้ว", "คงเหลือ", "รุ่นที่สนใจ", "งบ", "ลักษณะลูกค้า", "คุยล่าสุด"]


def csv_rows(people: list[dict], labels: dict | None = None) -> list[list]:
    labels = labels or stage_labels()
    out = []
    for p in people:
        plan = p["plan"] or {}
        out.append([p["name"], p["username"] or "", labels.get(p["stage"], p["stage"]), plan.get("late_days", "") if p["overdue"] else "",
                    plan.get("item", ""), plan.get("price") or "", plan.get("paid") or "", plan.get("balance") if plan.get("balance") is not None else "",
                    " / ".join(p["models"]), p["budget"] or "", p["note"], f"{p['last']:%Y-%m-%d}"])
    return out
