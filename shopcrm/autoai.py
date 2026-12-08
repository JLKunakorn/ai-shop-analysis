"""The daily AI check: sorts chats that have something new since the AI last looked, trying the shop's AI providers
in order (the free ones first); when one is out of quota or fails, the next one carries on.

The AI sets a stage + note only (core.set_label by="ai"); it never sends messages and never overrides a stage the
shop set by hand. Money (slips, balances) is never asked of it: pictures.py and ledger.py read those exactly.
Phone numbers, addresses, emails and long numbers are taken out of the text before it leaves the computer, and the
customer's name is never sent. Keys are kept in shop.db (kv "ai_providers"), never in the code, never sent to the page.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime

from . import ai, core, ledger, profile

RECENT = 30  # messages sent for a chat the AI already sorted (with its stage and note, which sum up the rest)
FULL_MAX = 300  # a chat never sorted is sent whole, up to this many newest messages
GAP = 7.0  # seconds between requests: under free tiers' requests-per-minute limits
PER_RUN = 80  # chats per run at most; the rest wait for the next run
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
GEMINI_REVISION = "2026-05-20"
OPENROUTER, GROQ = "https://openrouter.ai/api/v1", "https://api.groq.com/openai/v1"

# kind: how to call it. gemini = Google's Interactions API, openai = any OpenAI-compatible chat completions API,
# anthropic = the Claude API (official SDK). Free ones come first and are on; paid ones are optional, off until set.
DEFAULTS = [
    {"id": "gemini_free", "label": "Gemini (ฟรี)", "kind": "gemini", "free": True, "model": "gemini-3.8-flash", "base_url": ""},
    {"id": "openrouter_free", "label": "OpenRouter", "kind": "openai", "free": True, "model": "deepseek/deepseek-v4.1-flash", "base_url": OPENROUTER},
    {"id": "opencode_free", "label": "OpenCode", "kind": "openai", "free": True, "model": "deepseek-v4.1-flash-free",
     "base_url": "https://opencode.ai/inference/openai/v1"},
    {"id": "groq_free", "label": "Groq (ฟรี)", "kind": "openai", "free": True, "model": "openai/gpt-oss-120b", "base_url": GROQ},
    {"id": "claude", "label": "Claude", "kind": "anthropic", "free": False, "model": "claude-opus-5-5", "base_url": ""},
    {"id": "gpt", "label": "GPT (OpenAI)", "kind": "openai", "free": False, "model": "", "base_url": "https://api.openai.com/v1"},
    {"id": "gemini_paid", "label": "Gemini (เสียเงิน)", "kind": "gemini", "free": False, "model": "gemini-3.8-flash", "base_url": ""},
    {"id": "groq_paid", "label": "Groq (เสียเงิน)", "kind": "openai", "free": False, "model": "openai/gpt-oss-120b", "base_url": GROQ},
    {"id": "openrouter_paid", "label": "OpenRouter (เลือกโมเดล)", "kind": "openai", "free": False, "model": "", "base_url": OPENROUTER},
    {"id": "gateway", "label": "เกตเวย์ของตัวเอง (แบบ OpenAI)", "kind": "openai", "free": False, "model": "", "base_url": ""},
]
STOP_WORDS = ("HTTP 401", "HTTP 402", "HTTP 403", "HTTP 429", "quota", "credit", "API key", "API_KEY", "rate limit",
              "authentication", "permission", "insufficient")  # this provider is done for today: go to the next one

PHONE = re.compile(r"(?<!\d)(?:\+?66|0)[\s-]?\d{1,2}[\s-]?\d{3}[\s-]?\d{3,4}(?!\d)")
LONG_NUMBER = re.compile(r"(?<!\d)(?:\d[\s-]?){10,}(?!\d)")  # account, ID card, wallet, tracking numbers
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")


def redact(text: str) -> str:
    """The chat as an outside AI may see it: no phone numbers, addresses, emails, or long numbers."""
    if ledger.ADDRESS.search(text or ""):
        return "[ที่อยู่ลูกค้า]"
    text = EMAIL.sub("[อีเมล]", text or "")
    text = PHONE.sub("[เบอร์โทร]", text)
    return LONG_NUMBER.sub("[ตัวเลข]", text)


# ---- the shop's providers: order, on/off, model, address, key ----
def providers(db) -> list[dict]:
    """Every provider in the shop's order, defaults filled in. Each has "key" (secret: never send it to the page)."""
    row = db.execute("SELECT v FROM kv WHERE k='ai_providers'").fetchone()
    try:
        saved = json.loads(row[0]) if row and row[0] else []
    except ValueError:
        saved = []
    base = {d["id"]: d for d in DEFAULTS}
    out, seen = [], set()
    for s in saved:
        d = base.get(s.get("id"))
        if d and d["id"] not in seen:
            seen.add(d["id"])
            out.append(d | {"enabled": bool(s.get("enabled")), "model": s.get("model") or d["model"],
                            "base_url": s.get("base_url", d["base_url"]), "key": s.get("key", "")})
    out += [d | {"enabled": d["free"], "key": ""} for d in DEFAULTS if d["id"] not in seen]
    for p in out:
        if p["id"] == "gemini_free" and not p["key"]:
            p["key"] = os.environ.get("GEMINI_API_KEY", "").strip()  # the first version read it from the environment
    return out


def public(p: dict) -> dict:
    """A provider as the page may see it: whether a key is set and its last 4 characters, never the key."""
    k = p.get("key") or ""
    return {x: p[x] for x in ("id", "label", "kind", "free", "model", "base_url", "enabled")} | {"has_key": bool(k), "key_end": k[-4:] if len(k) > 8 else ""}


def save_providers(db, rows: list[dict]) -> list[dict]:
    """rows: the page's list in the new order: {id, enabled, model, base_url, key?, clear_key?}. A key left empty stays."""
    old = {p["id"]: p for p in providers(db)}
    keep = []
    for r in rows:
        p = old.get(r.get("id"))
        if not p:
            continue
        key = "" if r.get("clear_key") else (str(r.get("key") or "").strip() or p["key"])
        keep.append({"id": p["id"], "enabled": bool(r.get("enabled")), "model": str(r.get("model") or "").strip()[:120],
                     "base_url": str(r.get("base_url") or "").strip().rstrip("/")[:300], "key": key[:400]})
    keep += [{"id": p["id"], "enabled": p["enabled"], "model": p["model"], "base_url": p["base_url"], "key": p["key"]}
             for p in old.values() if p["id"] not in {k["id"] for k in keep}]
    db.execute("INSERT OR REPLACE INTO kv VALUES ('ai_providers', ?)", (json.dumps(keep, ensure_ascii=False),))
    db.commit()
    return providers(db)


def ready(p: dict) -> bool:
    return p["enabled"] and bool(p["key"]) and bool(p["model"]) and (p["kind"] != "openai" or bool(p["base_url"]))


# ---- which chats, and what is sent ----
def due(db) -> list[dict]:
    """Chats to look at: the customer wrote after the AI last looked (or it never did), or the shop queued it
    ("ให้ AI จัดประเภท"); never one whose stage the shop set by hand. Newest first."""
    labels = {r["customer_id"]: dict(r) for r in db.execute("SELECT * FROM labels")}
    queued = {r[0] for r in db.execute("SELECT customer_id FROM ai_queue")}
    out = []
    for r in db.execute("SELECT c.id, MAX(m.at) AS last FROM customers c JOIN messages m ON m.customer_id=c.id "
                        "WHERE m.from_shop=0 GROUP BY c.id ORDER BY last DESC"):
        lab = labels.get(r["id"])
        if lab and lab["by"] == "manual" and lab["stage"]:
            continue  # the shop's choice stands
        looked = lab["at"] if lab and lab["by"] == "ai" else ""
        if not looked or r["last"] > looked or r["id"] in queued:
            out.append({"id": r["id"], "stage": lab["stage"] if looked else None, "note": (lab["note"] or "") if lab else ""})
    return out


def chat_for(db, c: dict, plan: dict | None) -> str:
    msgs = [dict(m) for m in db.execute("SELECT text, from_shop, at, kind FROM messages WHERE customer_id=? ORDER BY at", (c["id"],))]
    for m in msgs:
        m["text"] = redact(m["text"] or "")
    head = []
    if c["stage"]:
        head.append(f"หมวดเดิม (AI ตั้งจากการอ่านทั้งแชทก่อนหน้า): {c['stage']} · ลักษณะลูกค้าเดิม: {redact(c['note']) or '-'}")
        head.append(f"(แสดงเฉพาะ {RECENT} ข้อความล่าสุด ถ้าข้อความใหม่ไม่ได้เปลี่ยนอะไร ให้คงหมวดเดิม)")
    body = ai.chat_text("ลูกค้า", msgs, plan, RECENT if c["stage"] else FULL_MAX)  # the name stays on this computer
    return "\n".join(head + [body])


def schema(labels: dict) -> dict:
    return {"type": "object", "properties": {
        "stage": {"type": "string", "enum": [k for k in labels if k != core.UNSORTED]},
        "note": {"type": "string"},
        "unsure": {"type": "boolean"}}, "required": ["stage", "note", "unsure"], "additionalProperties": False}


def instructions(labels: dict, shop: dict | None = None) -> str:
    return ai.prompt(labels, shop)


# ---- calling one provider ----
def _post(url: str, headers: dict, body: dict, timeout: int = 120) -> dict:
    # Providers behind Cloudflare (Groq, OpenRouter) refuse Python's default User-Agent with "error code: 1010"
    headers = {"User-Agent": "ApiAIShopAnalysis/1.0 (+https://github.com/JLKunakorn/ai-shop-analysis)", "Accept": "application/json"} | headers
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"เชื่อมต่อไม่ได้: {e}") from None


def _gemini_text(resp: dict) -> str:
    """The model's text in an Interactions response, wherever this API revision puts it."""
    if isinstance(resp.get("output_text"), str):
        return resp["output_text"]
    found = []

    def walk(v, in_output=False):
        if isinstance(v, dict):
            out = in_output or v.get("type") in ("model_output", "output_text", "text") or "outputs" in v
            if out and isinstance(v.get("text"), str):
                found.append(v["text"])
            for k, x in v.items():
                if k not in ("input", "system_instruction"):
                    walk(x, out or k in ("outputs", "output", "steps", "content"))
        elif isinstance(v, list):
            for x in v:
                walk(x, in_output)
    walk(resp)
    return found[-1] if found else ""


def _json_in(raw: str) -> dict:
    """The JSON object in a reply, also when a model wraps it in ```json fences or a sentence."""
    raw = (raw or "").strip()
    try:
        return json.loads(raw)
    except ValueError:
        m = re.search(r"\{[\s\S]*\}", raw)
        if m:
            try:
                return json.loads(m.group(0))
            except ValueError:
                pass
    raise RuntimeError(f"ตอบไม่เป็น JSON: {raw[:200]}")


def _claude(p: dict, system: str, text: str, sch: dict) -> str:
    try:
        import anthropic
    except ImportError:
        raise RuntimeError("ยังไม่ได้ติดตั้งตัวเชื่อม Claude: .\\.venv\\Scripts\\pip install anthropic") from None
    client = anthropic.Anthropic(api_key=p["key"], max_retries=1)
    try:
        resp = client.beta.messages.create(
            model=p["model"], max_tokens=4000, system=system, messages=[{"role": "user", "content": text}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": sch}},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default")  # a declined request is re-run on a fallback model
    except anthropic.RateLimitError as e:
        raise RuntimeError(f"HTTP 429: {e.message}") from None
    except anthropic.APIStatusError as e:
        raise RuntimeError(f"HTTP {e.status_code}: {e.message}") from None
    except anthropic.APIConnectionError as e:
        raise RuntimeError(f"เชื่อมต่อไม่ได้: {e}") from None
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude ไม่ตอบแชทนี้")
    return "".join(b.text for b in resp.content if b.type == "text")


def call(p: dict, text: str, labels: dict, send=None, shop: dict | None = None) -> dict:
    """One chat to one provider -> {"stage", "note", "unsure"}. send(p, url, headers, body) -> dict is for tests."""
    system, sch = instructions(labels, shop), schema(labels)
    post = (lambda url, headers, body: send(p, url, headers, body)) if send else _post
    if p["kind"] == "gemini":
        resp = post(GEMINI_URL, {"x-goog-api-key": p["key"], "Content-Type": "application/json", "Api-Revision": GEMINI_REVISION},
                    {"model": p["model"], "input": text, "system_instruction": system, "store": False,
                     "response_format": {"type": "text", "mime_type": "application/json", "schema": sch}})
        raw = _gemini_text(resp)
    elif p["kind"] == "openai":
        resp = post(p["base_url"] + "/chat/completions", {"Authorization": f"Bearer {p['key']}", "Content-Type": "application/json"},
                    {"model": p["model"], "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
                     "response_format": {"type": "json_object"}})
        try:
            raw = resp["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(f"คำตอบผิดรูปแบบ: {json.dumps(resp, ensure_ascii=False)[:200]}") from None
    elif p["kind"] == "anthropic":
        raw = send(p, "claude", {}, {"system": system, "text": text}) if send else _claude(p, system, text, sch)
        raw = raw if isinstance(raw, str) else json.dumps(raw)
    else:
        raise RuntimeError(f"ไม่รู้จักชนิด {p['kind']}")
    got = _json_in(raw)
    if got.get("stage") not in labels or got["stage"] == core.UNSORTED:
        raise RuntimeError(f"ตอบหมวดที่ไม่มี: {got.get('stage')}")
    return {"stage": got["stage"], "note": redact(str(got.get("note", "")))[:300], "unsure": bool(got.get("unsure"))}


SAMPLE = ("2026-12-01 C: สนใจตัวนี้ค่ะ ยังมีอยู่ไหมคะ\n2026-12-01 R: ยังมีค่ะ ราคา 1,290 บาท จองก่อน 300 ได้นะคะ\n"
          "2026-12-01 C: โอเคค่ะ เดี๋ยวโอนจองพรุ่งนี้นะคะ")  # made up: a test never sends a real customer's chat


def test(p: dict, labels: dict, send=None, shop: dict | None = None) -> dict:
    """Ask one provider about a made-up chat: {"ok", "ms", "answer" or "error"}."""
    if not p.get("key"):
        return {"ok": False, "ms": 0, "error": "ยังไม่ได้ใส่คีย์"}
    t = time.time()
    try:
        answer = call(p, SAMPLE, labels, send, shop)
    except RuntimeError as e:
        return {"ok": False, "ms": int((time.time() - t) * 1000), "error": str(e)}
    return {"ok": True, "ms": int((time.time() - t) * 1000), "answer": answer}


# ---- one run ----
def run(db, models: list[str], now_fn, report=print, send=None, gap: float = GAP, limit: int = PER_RUN) -> dict:
    """One pass over the chats that are due, each tried with the providers in order until one answers.
    Returns {"due", "done", "unsure", "errors", "left", "by": {provider: n}, "last_error"}."""
    chain = [p for p in providers(db) if ready(p)]
    if not chain:
        raise RuntimeError("ยังไม่ได้ตั้ง AI สักเจ้า (ใส่คีย์และเปิดใช้ในหน้า ข้อมูล)")
    labels, shop = core.stage_labels(db), profile.get(db)
    todo = due(db)
    plans = {p["id"]: p["plan"] for p in core.customers(db, models, now_fn())} if todo else {}
    got = {"due": len(todo), "done": 0, "unsure": 0, "errors": 0, "left": max(0, len(todo) - limit), "by": {}, "last_error": ""}
    for i, c in enumerate(todo[:limit]):
        if not chain:
            got["left"] += len(todo[:limit]) - i
            report("AI ทุกเจ้าใช้โควตาหมดแล้ว ที่เหลือรอรอบหน้า")
            break
        if i and gap:
            time.sleep(gap)
        text, answer = chat_for(db, c, plans.get(c["id"])), None
        for p in list(chain):
            try:
                answer = call(p, text, labels, send, shop)
                got["by"][p["label"]] = got["by"].get(p["label"], 0) + 1
                break
            except RuntimeError as e:
                got["last_error"] = f"{p['label']}: {e}"
                report(f"{p['label']} ตอบไม่ได้: {e}")
                if any(w.lower() in str(e).lower() for w in STOP_WORDS):
                    chain.remove(p)  # out of quota or a bad key: skip it for the rest of this run
        if not answer:
            got["errors"] += 1
            continue
        core.set_label(db, c["id"], answer["stage"], answer["note"], "ai", now_fn(), answer["unsure"])
        got["done"] += 1
        got["unsure"] += answer["unsure"]
        report(f"ตรวจแล้ว {got['done']}/{min(len(todo), limit)}")
    return got


def stamp(now: datetime) -> str:
    return now.isoformat(timespec="seconds")
