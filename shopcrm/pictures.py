"""Pictures customers sent in chat, downloaded to this computer, and read with OCR to tell payment slips apart.

Instagram gives a picture's link only when its chat page is read, and the link expires, so a picture is
downloaded at once. Only customer pictures: slips always come from customers. Files go to media/ next to
shop.db (never commit it: slips show names and account numbers).

Reading (OCR) needs Tesseract with the Thai model ("tha") installed; without it pictures are still downloaded
and read later (`python -m shopcrm pics read`). What is read: is it a slip, the amount, the date on it,
and who received the money. The shop lists its receivers (name as on slips) so each slip goes to one person.
"""
import json
import os
import re
import shutil
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import ledger

KINDS = tuple(ledger.SLIP_KINDS)
SCHEMA = """
CREATE TABLE IF NOT EXISTS pictures (
  message_id TEXT PRIMARY KEY, customer_id TEXT, at TEXT, file TEXT, w INTEGER, h INTEGER,
  status TEXT,            -- ok | gone (IG gave no picture, e.g. view-once) | error
  fetched_at TEXT,
  is_slip INTEGER,        -- NULL = not read yet
  amount REAL, slip_date TEXT, receiver TEXT, ocr TEXT, read_at TEXT,
  ref TEXT,               -- the transaction number printed on the slip: the same number twice = the same transfer
  checked_receiver TEXT, checked_amount REAL, checked_at TEXT);  -- set by the shop after looking at the slip; wins over OCR
"""
ADDED = ["ref TEXT", "checked_receiver TEXT", "checked_amount REAL", "checked_at TEXT"]


def ensure(db) -> None:
    db.executescript(SCHEMA)
    have = {r[1] for r in db.execute("PRAGMA table_info(pictures)")}
    for col in ADDED:  # pictures tables from the first version
        if col.split()[0] not in have:
            db.execute(f"ALTER TABLE pictures ADD COLUMN {col}")


def media_dir(db_path: str) -> Path:
    return Path(db_path).resolve().parent / "media"


# ---- which page to ask Instagram for next ----
def pending(db, skip: set | None = None, since: str | None = None) -> dict[str, list[dict]]:
    """Customer pictures not downloaded yet, per chat, newest first. skip = ids already on their way;
    since = only pictures sent at or after this time (the automatic catch-up of new ones)."""
    ensure(db)
    out: dict[str, list[dict]] = {}
    for r in db.execute(f"SELECT id, customer_id, at FROM messages WHERE from_shop=0 AND kind IN ({','.join('?' * len(KINDS))}) "
                        "AND customer_id LIKE 'ig:%' AND id NOT IN (SELECT message_id FROM pictures WHERE status != 'none') "
                        "AND at >= ? ORDER BY at DESC", KINDS + (since or "",)):
        if not skip or r["id"] not in skip:
            out.setdefault(r["customer_id"], []).append(dict(r))
    return out


PAGE = 100  # messages asked for per chat page (IG returns up to about this many; 20 is the app's usual)


def next_page(db, size: int = PAGE, skip: set | None = None, since: str | None = None) -> tuple[str, str, list[str]] | None:
    """(chat id, cursor, picture ids that page may hold) for the newest chat with pictures to fetch.
    The cursor is the id of the message just newer than the newest missing picture, so one page of
    older messages starts at that picture and often holds the next ones too. "" = newest page."""
    todo = pending(db, skip, since)
    if not todo:
        return None
    cid = max(todo, key=lambda c: todo[c][0]["at"])
    ids = [r[0] for r in db.execute("SELECT id FROM messages WHERE customer_id=? ORDER BY at DESC", (cid,))]
    first = todo[cid][0]["id"]
    i = ids.index(first)
    cursor = ids[i - 1][3:] if i > 0 else ""  # stored ids are "ig:<item id>"; IG wants the bare item id
    window = set(ids[i:i + size])
    return cid, cursor, [p["id"] for p in todo[cid] if p["id"] in window]


def save_page(db, folder: Path, cid: str, rows: list[dict], wanted: list[str], now: datetime, read=None, workers: int = 8) -> dict:
    """Download the wanted pictures this page returned (several at once, from IG's picture server, not its API).
    Returned without a link (view-once, removed) = gone, not asked for again. Not on the page at all = still
    pending for a later page, except the first one, which the page should have started at: gone, so it never loops.
    read(path) -> dict reads a slip (optional)."""
    from concurrent.futures import ThreadPoolExecutor
    got = {"ok": 0, "gone": 0, "error": 0}
    links = {r["id"]: r.get("pic") for r in rows}
    here = [mid for mid in wanted if mid in links or mid == wanted[0]]

    def fetch(mid):
        row = {"message_id": mid, "customer_id": cid, "at": None, "file": None, "w": None, "h": None, "status": "gone", "fetched_at": now.isoformat()}
        if links.get(mid):
            try:
                path = folder / cid[3:][-12:] / f"{mid[3:]}.jpg"
                download(links[mid], path)
                w, h = size(path)
                row |= {"file": str(path.relative_to(folder)), "w": w, "h": h, "status": "ok"}
            except Exception as e:  # one bad picture must not stop the rest
                row["status"] = "error"
                print(f"  [pics] {mid}: {e}", flush=True)
        return row

    with ThreadPoolExecutor(max_workers=workers) as pool:
        done = list(pool.map(fetch, here))
    for row in done:
        row["at"] = db.execute("SELECT at FROM messages WHERE id=?", (row["message_id"],)).fetchone()[0]
        # an upsert, not a replace: a check the shop made before the picture came down stays
        db.execute("INSERT INTO pictures (message_id, customer_id, at, file, w, h, status, fetched_at) VALUES (?,?,?,?,?,?,?,?) "
                   "ON CONFLICT(message_id) DO UPDATE SET file=excluded.file, w=excluded.w, h=excluded.h, status=excluded.status, "
                   "fetched_at=excluded.fetched_at", tuple(row.values()))
        got[row["status"]] += 1
        if read and row["status"] == "ok":
            save_reading(db, row["message_id"], read(folder / row["file"]), now)
    db.commit()
    return got


def download(url: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r, open(path, "wb") as fh:  # Instagram's picture server, not its API
        shutil.copyfileobj(r, fh)


def size(path: Path) -> tuple[int | None, int | None]:
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except Exception:
        return None, None


def progress(db) -> dict:
    ensure(db)
    total = db.execute(f"SELECT COUNT(*) FROM messages WHERE from_shop=0 AND kind IN ({','.join('?' * len(KINDS))}) AND customer_id LIKE 'ig:%'", KINDS).fetchone()[0]
    st = dict(db.execute("SELECT status, COUNT(*) FROM pictures WHERE status != 'none' GROUP BY status").fetchall())  # none = a check, no file yet
    rd = db.execute("SELECT COUNT(*), SUM(is_slip), SUM(is_slip AND amount IS NOT NULL) FROM pictures WHERE read_at IS NOT NULL").fetchone()
    return {"total": total, "ok": st.get("ok", 0), "gone": st.get("gone", 0), "error": st.get("error", 0),
            "left": total - sum(st.values()), "read": rd[0] or 0, "slips": rd[1] or 0, "with_amount": rd[2] or 0,
            "unread": db.execute("SELECT COUNT(*) FROM pictures WHERE status='ok' AND read_at IS NULL").fetchone()[0],
            "ocr": ocr_ready()}


# ---- reading a slip (OCR) ----
TESSERACT_PATHS = [os.environ.get("TESSERACT", ""), r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"]
# language models kept in the project (ocr/tessdata: tha + eng), so adding Thai needs no admin rights
TESSDATA = Path(__file__).resolve().parent.parent / "ocr" / "tessdata"


def _cfg(extra: str = "") -> str:
    if (TESSDATA / "tha.traineddata").exists():  # the environment variable, not --tessdata-dir: its quoting breaks on Windows
        os.environ["TESSDATA_PREFIX"] = str(TESSDATA)
    return extra


def ocr_ready() -> str:
    """"" when slips can be read, else why not (shown on the page)."""
    try:
        import pytesseract
    except ImportError:
        return "ยังไม่ได้ติดตั้ง pytesseract (pip install pytesseract)"
    exe = next((p for p in TESSERACT_PATHS if p and Path(p).exists()), None) or shutil.which("tesseract")
    if not exe:
        return "ยังไม่ได้ติดตั้ง Tesseract OCR (ติดตั้งจาก github.com/UB-Mannheim/tesseract/wiki แล้วเลือกภาษา Thai)"
    pytesseract.pytesseract.tesseract_cmd = exe
    try:
        if "tha" not in pytesseract.get_languages(config=_cfg()):
            return "Tesseract ยังไม่มีภาษาไทย: ติดตั้งใหม่แล้วติ๊ก Additional language data → Thai"
    except Exception as e:
        return f"เรียก Tesseract ไม่ได้: {e}"
    return ""


ENG_MARK = "\n---eng---\n"  # stored OCR text: Thai reading, then (when needed) the English-only reading for the reference


def ref_pass(path: Path) -> str:
    """Reference numbers are Latin letters and digits; the Thai model turns them into Thai look-alikes
    ("4519989๒๑14อ4สล๒"), so read the picture again with the English model only."""
    return ocr(path, "--psm 6", lang="eng")


def ocr(path: Path, mode: str = "--psm 6", lang: str = "tha+eng", photo: bool = False) -> str:
    """photo: for a camera photo of a phone screen (glare, tilt, cracks): enlarge more, raise contrast, sharpen."""
    import pytesseract
    if pytesseract.pytesseract.tesseract_cmd == "tesseract":  # not pointed at the installed program yet
        why = ocr_ready()
        if why:
            raise RuntimeError(why)
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("L")
        if im.width < (1600 if photo else 1000):  # small pictures read much better enlarged
            im = im.resize((im.width * 2, im.height * 2), Image.LANCZOS if photo else Image.BICUBIC)
        if photo:
            im = ImageEnhance.Contrast(im).enhance(2.0).filter(ImageFilter.SHARPEN)
        return tidy(pytesseract.image_to_string(im, lang=lang, config=_cfg(f"{mode} -c preserve_interword_spaces=1")))


THAI = "฀-๿"


def tidy(text: str) -> str:
    """Tesseract prints Thai with a space between letters ("โอ น เง ิ น ส ํ า เร ็ จ") and splits ำ in two:
    put the letters back together so the words and dates can be found."""
    t = text.replace("ํา", "ำ").replace("ํ า", "ำ")
    t = re.sub(rf"(?<=[{THAI}])[ \t]*\.[ \t]*", ".", t)  # "ธ . ค ." -> "ธ.ค."
    t = re.sub(rf"(?<=[{THAI}.])[ \t]+(?=[{THAI}])", "", t)
    return t


# words a bank or wallet slip prints; two or more = a slip (a product photo has none)
SLIP_WORDS = ["โอนเงินสำเร็จ", "ชำระเงินสำเร็จ", "รายการสำเร็จ", "สำเร็จ", "จำนวนเงิน", "จำนวน", "ค่าธรรมเนียม", "เลขที่รายการ",
              "รหัสอ้างอิง", "ผู้รับ", "ไปยัง", "พร้อมเพย์", "promptpay", "transfer", "amount", "successful", "ref",
              "กสิกร", "k+", "kbank", "make", "ไทยพาณิชย์", "scb", "กรุงเทพ", "bangkok bank", "กรุงไทย", "krungthai", "กรุงศรี",
              "krungsri", "ttb", "ทหารไทย", "ออมสิน", "mymo", "gsb", "ธ.ก.ส", "truemoney", "ทรูมันนี่", "ยูโอบี", "uob", "ซีไอเอ็มบี", "cimb",
              # a bank app's history screen (not a slip, but the same transfer): "โอนเงิน -500.00 บาท / บัญชีปลายทาง / ช่องทาง"
              "โอนเงิน", "ปลายทาง", "ช่องทาง", "k plus"]
DEST_NAME = re.compile(r"(?:ชื่อ|หอ|ถือ)?บัญชีปลา.?ย.?ทา.?ง\s*[:：]?\s*(.*)$")  # "ชื่อบัญชีปลายทาง น.ส. ชลธร ปุญาวงศ์" (ชื่อ often misread)
MONEY = re.compile(r"(\d{1,3}(?:[,.]\d{3})+|\d+)\.(\d{2})(?!\d)")  # Krungthai/KBank OCR also prints "1.000.00"
AMOUNT_NEAR = re.compile(r"(จำนวน(?:เงิน)?|ยอด(?:เงิน|โอน|ชำระ)?|amount|total)[^\d]{0,15}?(\d{1,3}(?:[,.]\d{3})+|\d+)(?:\.(\d{2}))", re.I)  # may be on the next line
NOT_A_NAME = re.compile(r"เติมเงิน|พร้อมเพย์|promptpay|ธนาคาร|^ธ\.|บัญชี|wallet|e-?wallet|ค่าธรรมเนียม|จำนวน|ข้อมูล|ผู้ให้บริการ|รหัสอ้างอิง|เลขที่"
                        r"|สแกน|คิวอาร์|qr|ตรวจสอบ|สลิป|สามารถ"
                        r"|^\s*(?:กสิก|กรุงไทย|กรุงเทพ|กรุงศรี|ไทยพาณิชย์|ออมสิน)\S*\s*$", re.I)  # a wallet slip's "ไปยัง กสิกรไทย": the bank, not the person
OCR_WORKERS = max(2, min(8, (os.cpu_count() or 4) - 2))  # measured: about 6-7 pictures/s at 8 at once; more adds almost nothing
MIN_AMOUNT = 10 # below this a read amount is almost always OCR noise ("1.00", "0.69"): left for a person to check
BANK_LINE = re.compile(r"^(ธ\.|ธนาคาร|พร้อมเพย์|promptpay|prompt ?pay|truemoney|ทรูมันนี่|k ?plus|scb|ktb|bbl|kbank|กรุงไทย|กรุงเทพ|กรุงศรี|ไทยพาณิชย์|ออมสิน|ttb|ทหารไทย)", re.I)
THAI_MONTH = re.compile(r"(\d{1,2})\s*(ม\.?\s?ค\.?|ก\.?\s?พ\.?|มี\.?\s?ค\.?|เม\.?\s?ย\.?|พ\.?\s?ค\.?|มิ\.?\s?ย\.?|ก\.?\s?ค\.?|ส\.?\s?ค\.?|ก\.?\s?ย\.?|ต\.?\s?ค\.?|พ\.?\s?ย\.?|ธ\.?\s?ค\.?)\s*(\d{2,4})")
NUM_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
TO_WORD = re.compile(r"^\s*(ไปยัง|ไปที่|ถึง|ผู้รับ(?:เงิน)?|to|receiver|โอนให้)\s*[:：]?\s*(.*)$", re.I)
PERSON = re.compile(r"(นาย|นาง(?:สาว)?|น\.ส\.|ด\.ญ\.|ด\.ช\.|mr\.?|mrs\.?|ms\.?|miss)\s*\S+", re.I)


def is_slip(text: str) -> bool:
    t = text.lower()
    return sum(w in t for w in SLIP_WORDS) >= 3 and bool(MONEY.search(text))


def amount(text: str) -> float | None:
    """The transferred amount: the figure printed next to "จำนวน" / "Amount", else the largest x.xx figure
    that is not the fee (0.00)."""
    for m in AMOUNT_NEAR.finditer(text):
        n = float(re.sub(r"[,.]", "", m.group(2)) + "." + (m.group(3) or "00"))
        if n >= MIN_AMOUNT:
            return n
    found = [float(re.sub(r"[,.]", "", a) + "." + b) for a, b in MONEY.findall(text)]
    found = [n for n in found if n >= MIN_AMOUNT]
    return max(found) if found else None


LOOSE_DATE = re.compile(rf"(\d{{1,2}})\s*([{THAI}][{THAI}.\s]{{1,8}}?)\s*(25\d\d|20\d\d|\d\d)\b")
MONTH_SHAPE = {"มค": 1, "กพ": 2, "มีค": 3, "เมย": 4, "พค": 5, "มิย": 6, "กค": 7, "สค": 8, "กย": 9, "ตค": 10, "พย": 11, "ธค": 12}


def _month(raw: str) -> int | None:
    """A Thai month as OCR prints it, stray marks and all ("พ.ุย.", "พ.ข.", "มี.ค."): keep the letters that tell months apart."""
    s = re.sub(r"[\s.ัิ-ฺ็-๎]", "", raw.replace("มี", "มี_").replace("มิ", "มิ_"))
    s = s.replace("มี_", "มี").replace("มิ_", "มิ").replace("ข", "ย")  # ย is often read as ข
    return MONTH_SHAPE.get(s)


def slip_date(text: str) -> str | None:
    found = _slip_date(text)
    return found if found and "2015" <= found[:4] <= "2040" else None  # "0110" and the like are misreads


def _slip_date(text: str) -> str | None:
    m = THAI_MONTH.search(text)
    if m:
        found = ledger._date(m.group(1), re.sub(r"[\s.]", "", m.group(2)), m.group(3))
        if found:
            return found
    for m in LOOSE_DATE.finditer(text):
        month = _month(m.group(2))
        if month:
            found = ledger._date(m.group(1), str(month), m.group(3))
            if found:
                return found
    m = NUM_DATE.search(text)
    return ledger._date(*m.groups()) if m else None


def receiver(text: str) -> str:
    """The receiver's name as printed: the line after "ไปยัง"/"To", else the second person's name on the slip
    (slips print the sender first)."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for l in lines:  # a bank app's history screen: "ชื่อบัญชีปลายทาง น.ส. ชลธร ปุญาวงศ์" (not "เลขที่บัญชีปลายทาง xxx-x")
        m = DEST_NAME.search(l)
        if m and "เลข" not in l[:m.start() + 4] and not re.search(r"\d{3}", m.group(1)):
            name = _name(m.group(1))
            if name:
                return name
    for i, l in enumerate(lines):
        m = TO_WORD.match(l)
        if m:  # the name is on this line or one of the next few; icon noise ("2", "So") and wallet words are skipped
            for cand in [m.group(2)] + lines[i + 1:i + 4]:
                name = _name(cand) if not NOT_A_NAME.search(cand) else ""
                if name:
                    return name
    # most apps print: sender name / sender bank / account, then receiver name / receiver bank / account
    named = [_name(lines[i - 1]) for i, l in enumerate(lines) if i and BANK_LINE.match(l)]
    named = [n for n in named if n]
    if len(named) > 1:
        return named[1]
    people = [m.group(0) for l in lines for m in PERSON.finditer(l)]
    return people[1] if len(people) > 1 else ""


def _name(line: str) -> str:
    """The name part of a line OCR filled with icon noise: from a title (นาย, น.ส., ...) or the longest Thai run."""
    m = PERSON.search(line)
    if m:
        return re.sub(rf"[^{THAI}A-Za-z.]+$", "", re.sub(r"\s+", " ", line[m.start():])).strip()[:60]  # no trailing icon noise
    runs = re.findall(rf"[{THAI}][{THAI}. ]*[{THAI}.]", line)
    best = max(runs, key=len, default="")
    return best.strip()[:60] if len(best) >= 4 else ""


# labels as OCR prints them: marks get dropped or misread ("เลขทีรายการ", "รหัสอฮ้างอิง")
REF_WORD = re.compile(r"เลขที.{0,2}รายการ|รหัส.{0,3}[อฮ].{0,2}าง[อฮ]ิง|[อฮ].?้?าง[อฮ]ิง|หัส.{0,3}รายการ|หัส.{0,3}ทำ.{0,2}ายการ"
                      r"|ref(?:erence)?\s*(?:no|number|id)?|transaction\s*(?:id|no)", re.I)
# the number itself, by bank, for when OCR missed the pale label above it: (shape, least digits it must hold)
REF_SHAPES = [
    (re.compile(r"(?<![A-Za-z0-9])(\d{12}[A-Z][A-Z0-9]{5,9})(?![A-Za-z0-9])"), 12),      # KBank: 016300000002CTF02222
    (re.compile(r"(?<![A-Za-z0-9])(A[0-9A-Za-z]{16})(?![A-Za-z0-9])"), 3),               # Krungthai: A11ab001a2bc03d45 (OCR: A98c7f9t90a87485F)
    (re.compile(r"(?<![A-Za-z0-9])[A-Z]{0,3}(\d{18,30})(?![A-Za-z0-9])"), 18),          # BAAC / GSB / wallets: long digit runs
    (re.compile(r"(?<![A-Za-z0-9])(20\d{6}[A-Za-z0-9]{10,25})(?![A-Za-z0-9])"), 8),      # SCB and others: 2026112952sL...
]


def _ref_ok(tok: str, digits: int = 6) -> bool:
    """Not an account number (masked with x) or a phone number: long enough and holding enough digits."""
    return len(tok) >= 12 and "X" not in tok.upper()[:3] and sum(c.isdigit() for c in tok) >= digits


def slip_ref(text: str) -> str:
    """The transaction number printed on a slip, upper-cased; "" when there is none.
    1. after a label ("เลขที่รายการ", "รหัสอ้างอิง", ...) on that line or one of the next two, OCR noise ("|", "!") dropped
    2. else a number shaped like a bank's reference anywhere on the slip"""
    lines = text.splitlines()
    for i, l in enumerate(lines):
        m = REF_WORD.search(l)
        if not m:
            continue
        for chunk in [l[m.end():]] + lines[i + 1:i + 3]:
            for tok in re.findall(r"[A-Za-z0-9|!]{12,}", chunk):  # spaces end a token: noise after a gap is not part of it
                tok = tok.replace("|", "").replace("!", "")
                if _ref_ok(tok, 3):  # right after its label: a hex reference with few digits is still it
                    return tok.upper()
    for shape, digits in REF_SHAPES:
        for m in shape.finditer(text):
            if _ref_ok(m.group(1), digits):
                return m.group(1).upper()
    return ""


def same_ref(ref: str) -> str:
    """A reference as OCR may misread it either way (O/0, I/1, S/5): two copies of one slip give the same key."""
    return ref.upper().translate(str.maketrans({"O": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2"}))


def read_slip(path: Path) -> dict:
    text = ocr(path)
    slip = is_slip(text)
    if not slip:  # maybe a camera photo of a phone screen (glare, tilt): read again enlarged, with contrast and sharpening
        clearer = ocr(path, photo=True)
        if is_slip(clearer):
            text, slip = clearer, True
    found = amount(text) if slip else None
    if slip and not found:  # some apps print the amount big and alone (GSB): read again looking for scattered text
        more = ocr(path, "--psm 11", photo=True)
        found = amount(more) or amount(text + "\n" + more)
        text += "\n---\n" + more
    ref = slip_ref(text) if slip else ""
    thai = text
    if slip and not ref:
        eng = ref_pass(path)
        ref = slip_ref(eng)
        text += ENG_MARK + eng
    return {"is_slip": int(slip), "amount": found, "slip_date": slip_date(thai) if slip else None,
            "receiver": receiver(thai) if slip else "", "ref": ref, "ocr": text[:8000]}


def fill_refs(db, folder: Path, report=print) -> int:
    """For slips already read that have no reference number: the English-only reading, kept with the OCR text.
    Returns how many got one."""
    from concurrent.futures import ThreadPoolExecutor
    ensure(db)
    rows = db.execute("SELECT message_id, file, ocr FROM pictures WHERE is_slip=1 AND status='ok' AND (ref IS NULL OR ref='') "
                      "AND (ocr NOT LIKE ? OR ocr IS NULL)", (f"%{ENG_MARK.strip()}%",)).fetchall()
    with ThreadPoolExecutor(max_workers=OCR_WORKERS) as pool:
        eng = list(pool.map(lambda r: ref_pass(folder / r["file"]), rows))
    got = 0
    for r, e in zip(rows, eng):
        ref = slip_ref(e)
        got += bool(ref)
        db.execute("UPDATE pictures SET ocr=?, ref=? WHERE message_id=?", ((r["ocr"] or "") + ENG_MARK + e, ref, r["message_id"]))
    db.commit()
    report(f"อ่านเลขที่รายการเพิ่ม {got}/{len(rows)}")
    return got


def reparse(db) -> int:
    """Work out slip, amount, date and receiver again from the OCR text already stored: no Tesseract run,
    for after the reading rules change. Returns how many pictures."""
    ensure(db)
    rows = db.execute("SELECT message_id, ocr FROM pictures WHERE read_at IS NOT NULL").fetchall()
    for r in rows:
        text = r["ocr"] or ""
        thai = text.split(ENG_MARK)[0]  # names and dates come from the Thai reading; the English one is only for the reference
        first = thai.split("\n---\n")[0]  # the slip test uses the first reading, as when it was read
        slip = is_slip(first)
        db.execute("UPDATE pictures SET is_slip=?, amount=?, slip_date=?, receiver=?, ref=? WHERE message_id=?",
                   (int(slip), (amount(first) or amount(thai)) if slip else None, slip_date(thai) if slip else None,
                    receiver(thai) if slip else "", slip_ref(text) if slip else "", r["message_id"]))
    db.commit()
    return len(rows)


def save_reading(db, message_id: str, r: dict, now: datetime) -> None:
    ensure(db)
    db.execute("UPDATE pictures SET is_slip=?, amount=?, slip_date=?, receiver=?, ref=?, ocr=?, read_at=? WHERE message_id=?",
               (r["is_slip"], r["amount"], r["slip_date"], r["receiver"], r.get("ref", ""), r["ocr"], now.isoformat(), message_id))


def set_check(db, message_id: str, receiver: str | None, amount: float | None, now: datetime) -> None:
    """The shop looked at the slip: who got the money (a receiver's name, "" = not the shop's) and the amount.
    None leaves that part to OCR. Kept apart from what OCR read, so reading again never undoes it."""
    ensure(db)
    if not db.execute("UPDATE pictures SET checked_receiver=?, checked_amount=?, checked_at=? WHERE message_id=?",
                      (receiver, amount, now.isoformat(), message_id)).rowcount:
        # the picture is not on this computer (it came after the last download, or IG no longer gives it):
        # keep the shop's check anyway, on a row with no file; a later download fills the file in and keeps the check
        msg = db.execute("SELECT customer_id, at FROM messages WHERE id=?", (message_id,)).fetchone()
        if not msg:
            raise ValueError("ไม่มีข้อความนี้ในเครื่อง")
        db.execute("INSERT INTO pictures (message_id, customer_id, at, status, checked_receiver, checked_amount, checked_at) "
                   "VALUES (?, ?, ?, 'none', ?, ?, ?)", (message_id, msg["customer_id"], msg["at"], receiver, amount, now.isoformat()))
    db.commit()


def read_all(db, folder: Path, again: bool = False, report=print) -> int:
    """OCR every downloaded picture not read yet (or all with again). Returns how many were read."""
    why = ocr_ready()
    if why:
        raise RuntimeError(why)
    from concurrent.futures import ThreadPoolExecutor
    rows = db.execute("SELECT message_id, file FROM pictures WHERE status='ok'" + ("" if again else " AND read_at IS NULL")).fetchall()

    def one(r):  # Tesseract runs as its own process, so several pictures are read at once
        try:
            return r["message_id"], read_slip(folder / r["file"])
        except Exception as e:
            report(f"อ่านไม่ได้ {r['file']}: {e}")
            return r["message_id"], None

    with ThreadPoolExecutor(max_workers=OCR_WORKERS) as pool:
        for n, (mid, res) in enumerate(pool.map(one, rows), 1):
            if res:
                save_reading(db, mid, res, datetime.now(timezone.utc))
            if n % 20 == 0:
                db.commit()
                report(f"อ่านสลิปแล้ว {n}/{len(rows)}")
    db.commit()
    return len(rows)


# ---- the shop's receivers: who got the money ----
def receivers(db) -> list[dict]:
    """[{"name": "แอน", "match": ["ก. สมใจ", "xxx-x-x1234"]}]: words that appear on that person's slips."""
    row = db.execute("SELECT v FROM kv WHERE k='receivers'").fetchone()
    try:
        return json.loads(row[0]) if row and row[0] else []
    except ValueError:
        return []


def set_receivers(db, people: list[dict]) -> list[dict]:
    clean = []
    for p in people:
        name = " ".join(str(p.get("name", "")).split())[:40]
        words = [" ".join(str(w).split())[:60] for w in p.get("match", []) if str(w).strip()]
        if name:
            clean.append({"name": name, "match": words or [name]})
    db.execute("INSERT OR REPLACE INTO kv VALUES ('receivers', ?)", (json.dumps(clean, ensure_ascii=False),))
    db.commit()
    return clean


def _norm(s: str) -> str:
    return re.sub(r"[\s.\-_:]", "", (s or "").lower())


def _digits(s: str) -> str:
    """Account numbers as OCR reads them: O for 0, l/I for 1, masked digits as x."""
    return _norm(s).translate(str.maketrans({"o": "0", "l": "1", "i": "1", "%": "x", "×": "x"}))


MARKS = re.compile("[ัิ-ฺ็-๎]")  # Thai vowels above/below and tone marks: OCR drops or swaps them often


def _bare(s: str) -> str:
    """A name without its marks: "ปุญาวงศ์" and OCR's "สขานนท์" are the same."""
    return MARKS.sub("", _norm(s))


def who_received(text: str, printed: str, people: list[dict]) -> str:
    """The shop's receiver whose words appear on the slip (receiver line first, then the whole slip), else "".
    Names match with or without their marks. A word of digits (an account's last digits) matches only a masked
    account number on the slip ("xxx-x-x0022-x"), never digits inside the amount or the transaction number."""
    for source in (printed, text):
        t, bare, digits = _norm(source), _bare(source), _digits(source)
        for p in people:
            for w in p["match"]:
                k = _norm(w)
                if not k:
                    continue
                if k.isdigit() and len(k) >= 10:  # a wallet number ("001234567890123"): long enough to be only that person's
                    if k in digits:
                        return p["name"]
                elif k.isdigit():
                    if "x" + k in digits or k + "x" in digits:  # masked on one side: "x0022-x", "%40022-%"
                        return p["name"]
                elif k in t or (len(_bare(w)) >= 4 and _bare(w) in bare):
                    return p["name"]
    return ""
