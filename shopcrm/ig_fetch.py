"""
UNOFFICIAL: reads your own Instagram through instagrapi (Instagram's private mobile API).

This breaks Instagram's Terms of Use. Instagram may ask you to verify, lock or ban the account.
Use it only on your own account, rarely and in small amounts. Sending messages and posting are
riskier than reading: every send here is one a person typed and clicked, never automatic or bulk.
Move to the official Instagram API (see README) once the project is worth keeping.
"""
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path

SESSION = Path("session.json")  # the connected session; reused so the shop isn't asked again. Never commit it


def new_client():
    from instagrapi import Client

    cl = Client()
    cl.delay_range = [0.5, 1.5]  # short pause between requests; a full fetch is only a handful of them
    if SESSION.exists():
        cl.load_settings(SESSION)
    return cl


def parse_sessionid(text: str) -> str:
    """Accepts the bare cookie value or a whole pasted cookie line ("...; sessionid=123%3Aabc; ...")."""
    m = re.search(r"sessionid=([^;\s]+)", text)
    value = (m.group(1) if m else text).strip().strip('"')
    if not re.match(r"^\d+(%3A|:)", value) or len(value) < 30:
        raise ValueError("นี่ไม่ใช่คุกกี้ sessionid คัดลอกจากแถวชื่อ sessionid ในช่อง Value")
    return value


def login_session(cookie: str):
    """Connect with the sessionid cookie copied from the shop's own logged-in browser.
    It is a key to the account; it is kept only in session.json on this computer."""
    cl = new_client()
    cl.login_by_sessionid(parse_sessionid(cookie))
    cl.dump_settings(SESSION)
    return cl


def iso(dt: datetime) -> str:
    """instagrapi gives naive local times for DMs and aware ones elsewhere; store everything as UTC."""
    return dt.astimezone(timezone.utc).isoformat()


def pause():
    time.sleep(random.uniform(1, 2.5))


def resume():
    """Reuse the saved session. Returns the client, or None if it no longer works (paste a new cookie)."""
    if not SESSION.exists():
        return None
    cl = new_client()
    try:
        cl.username = cl.account_info().username  # checks the session still works, and names the account
        return cl
    except Exception:
        pass
    try:  # IG sometimes refuses accounts/current_user (403) for a session that still works: ask the way connecting does
        cl.username = cl.user_info(cl.user_id).username
        return cl
    except Exception:
        return None


def _msg(m, me: str, cid: str) -> dict:
    return {
        "id": f"ig:{m.id}",
        "customer_id": cid,
        "from_shop": int(str(m.user_id) == me),
        "text": m.text or "",
        "link": f"https://www.instagram.com/p/{m.media_share.code}/" if m.media_share else "",
        "at": iso(m.timestamp),
        "source": "instagrapi",
        "kind": m.item_type or "",  # "media" from a customer is usually a payment slip (see ledger.py)
    }


def _customer(t) -> dict:
    """One chat as a customers row. pic is Instagram's picture link; it expires, so each inbox check refreshes it."""
    cid = f"ig:{t.id}"
    u = t.users[0] if t.users else None
    return {"id": cid, "name": (u.full_name or u.username) if u else t.thread_title or cid,
            "username": u.username if u else None, "pic": str(u.profile_pic_url) if u and u.profile_pic_url else None}


def thread_id(customer_id: str) -> str:
    """Only chats pulled with fetch carry an IG thread id; chats from the export file cannot be answered."""
    if not customer_id.startswith("ig:"):
        raise ValueError("แชทนี้มาจากไฟล์ดาวน์โหลดของ IG ตอบไม่ได้ กด 'ดึงข้อมูลล่าสุด' แล้วตอบจากแชทที่ดึงมา")
    return customer_id[3:]


def picture_url(item: dict) -> str:
    """The largest picture's link in one raw chat item (a photo, or a view-once photo while it can still be seen).
    The link expires after a while: download at once, never store it."""
    for media in (item.get("media"), (item.get("visual_media") or {}).get("media")):
        if isinstance(media, dict):
            cands = (media.get("image_versions2") or {}).get("candidates") or []
            if cands:
                return max(cands, key=lambda c: c.get("width", 0) * c.get("height", 0)).get("url", "")
    return ""


def thread_page(cl, customer_id: str, cursor: str = "", limit: int = 20) -> tuple[list[dict], str]:
    """One page (about 20 messages) of a chat straight from Instagram, for display only: nothing is saved.
    Empty cursor gives the newest page; pass the returned cursor to get older messages ("" = no more)."""
    from instagrapi.extractors import extract_direct_message

    params = {"visual_message_return_type": "unseen", "direction": "older", "seq_id": "40065", "limit": str(limit)}
    if cursor:
        params["cursor"] = cursor
    thread = cl.private_request(f"direct_v2/threads/{thread_id(customer_id)}/", params=params)["thread"]
    me = str(cl.user_id)
    rows = []
    for item in thread.get("items", []):
        pic = picture_url(item)  # read before extracting: the extractor replaces the raw picture data
        m = extract_direct_message(item)
        rows.append(_msg(m, me, customer_id) | ({"pic": pic} if pic else {}))
    older = thread.get("oldest_cursor", "") if thread.get("has_older") else ""
    return rows[::-1], older  # oldest first, like a chat screen


def refresh(cl, customer_id: str, amount: int = 30) -> list[dict]:
    """Latest messages of one chat."""
    return [_msg(m, str(cl.user_id), customer_id) for m in cl.direct_messages(thread_id(customer_id), amount=amount)]


def send(cl, customer_id: str, text: str) -> dict:
    """Send one message a person typed. Returns it as a message row."""
    return _msg(cl.direct_send(text, thread_ids=[int(thread_id(customer_id))]), str(cl.user_id), customer_id)


def inbox(cl, threads: int = 20, per_thread: int = 5) -> tuple[list[dict], list[dict]]:
    """One inbox request: the most recent chats with their last few messages. Used for live updates."""
    me = str(cl.user_id)
    customers, messages = [], []
    for t in cl.direct_threads(amount=threads, thread_message_limit=per_thread):
        customers.append(_customer(t))
        messages += [_msg(m, me, f"ig:{t.id}") for m in t.messages]
    return customers, messages


def inbox_page(cl, cursor: str = "", pending: bool = False, per_thread: int = 20) -> tuple[list[dict], list[dict], str]:
    """One request: one page (about 20 chats) of the inbox, or of message requests when pending.
    Message requests are only read, never accepted (accepting shows the customer). Returns next cursor ("" = end)."""
    if pending:
        threads, nxt = cl.direct_pending_chunk(cursor or None)
    else:
        threads, nxt = cl.direct_threads_chunk(thread_message_limit=per_thread, cursor=cursor or None)
    me = str(cl.user_id)
    customers = [_customer(t) for t in threads]
    messages = [_msg(m, me, f"ig:{t.id}") for t in threads for m in t.messages]
    return customers, messages, nxt or ""


def fetch(cl, threads: int = 100, per_thread: int = 20, posts: int = 30, per_post: int = 20, comments: bool = False, progress=print):
    """Pull recent chats, posts and comments (reading only).
    Chats come with their latest messages inside the inbox pages (about 1 request per 20 chats),
    so no chat is opened one by one. Comments cost one request per post, so they are off unless asked for.
    progress(text) reports each step."""
    me = str(cl.user_id)
    customers, messages = [], []
    progress("กำลังดึงรายชื่อแชท…")
    for t in cl.direct_threads(amount=threads, thread_message_limit=per_thread):
        # shortcut: ids differ from the export's folder names, so importing and fetching the same
        # chats lists those customers twice; use one source until the official API version merges them.
        customers.append(_customer(t))
        messages += [_msg(m, me, f"ig:{t.id}") for m in t.messages]
    post_rows, comment_rows = [], []
    if posts <= 0:  # instagrapi reads amount=0 as "every post": never ask it that
        progress(f"ได้ {len(customers)} แชท {len(messages)} ข้อความ")
        return customers, messages, post_rows, comment_rows
    progress(f"ได้ {len(customers)} แชท {len(messages)} ข้อความ กำลังดึงโพสต์…")
    medias = cl.user_medias(cl.user_id, amount=posts)
    for n, p in enumerate(medias, 1):
        post_rows.append({
            "id": str(p.pk), "url": f"https://www.instagram.com/p/{p.code}/", "caption": p.caption_text or "",
            "at": iso(p.taken_at), "likes": p.like_count or 0, "comments": p.comment_count or 0,
        })
        if comments and p.comment_count:
            progress(f"กำลังดึงคอมเมนต์ โพสต์ {n}/{len(medias)}…")
            for c in cl.media_comments(p.id, amount=per_post):
                comment_rows.append({"id": str(c.pk), "post_id": str(p.pk), "username": c.user.username, "text": c.text, "at": iso(c.created_at_utc)})
            pause()
    return customers, messages, post_rows, comment_rows
