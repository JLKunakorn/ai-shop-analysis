"""What an AI may do here: read chats and set a stage + note. Nothing else.

Two ways to run it: an AI agent on the command line (`python -m shopcrm ai ...`), or the daily check with an
API provider (autoai.py). Both use prompt() below. Money (balances, slips, cards) is never asked of the AI:
ledger.py and pictures.py read those exactly.
"""
from .classify import STAGE_LABEL
from .profile import PROFILES, STAGE_HELP


def prompt(labels: dict, shop: dict | None = None) -> str:
    """labels: key -> name, including the stages the shop added on the page ("unsorted" is left out).
    shop: profile.get(db) - what kind of shop this is; a general online shop when None."""
    shop = shop or {"type": "general", "about": "", **PROFILES["general"]}
    stages = []
    for k, name in labels.items():
        if k == "unsorted":
            continue
        help_ = STAGE_HELP.get(k)
        stages.append(f"- {k} = {name}" + (f": {help_}" if help_ else " (หมวดที่ร้านตั้งเอง ใช้เมื่อชื่อหมวดตรงกับแชท)"))
    about = f" ({shop['about']})" if shop.get("about") else ""
    return "\n".join([
        f"คุณช่วย{shop['name']}{about} จัดหมวดลูกค้าจากแชทขายของทาง Instagram",
        "R = ร้าน, C = ลูกค้า, [รูป] = ลูกค้าส่งรูป (มักเป็นสลิปโอนเงินหรือรูปสินค้า)",
        "",
        "หมวด (key = ชื่อ: ความหมาย)",
        *stages,
        "",
        f"ลักษณะของร้านประเภทนี้: {shop['hints']}",
        "",
        "กฎ",
        "1. อ่านทั้งแชทที่ให้มา แล้วเลือกหมวดตามสถานะล่าสุดของการซื้อขาย ไม่ใช่ดูแค่ข้อความสุดท้ายหรือคำสำคัญคำเดียว",
        "2. บรรทัด \"ระบบผ่อน\" ด้านบนมาจากโปรแกรมที่อ่านการ์ดผ่อนของร้าน เชื่อตัวเลขนี้ ถ้าคงเหลือ 0 แปลว่าจ่ายครบแล้ว",
        "3. ถ้าแชทกำกวมหรือข้อมูลไม่พอ ให้เลือกหมวดที่ใกล้ที่สุดและตั้ง unsure = true ร้านจะตรวจเอง",
        "4. note = ลักษณะลูกค้าสั้นๆ ภาษาไทย ไม่เกิน 15 คำ เช่น ความต้องการ นิสัยการจ่าย สิ่งที่รออยู่",
        "   ห้ามใส่ยอดเงิน เบอร์โทร ที่อยู่ หรือชื่อจริง",
        "5. [เบอร์โทร] [ที่อยู่ลูกค้า] [ตัวเลข] [อีเมล] คือข้อมูลที่โปรแกรมซ่อนไว้ ไม่ต้องเดา",
        "",
        'ตอบ JSON อย่างเดียว: {"stage":"<key>","note":"<ลักษณะลูกค้า>","unsure":false}',
    ])


PROMPT = prompt({"unsorted": "", **STAGE_LABEL})


def chat_text(name: str, msgs: list[dict], plan: dict | None, last: int = 0) -> str:
    """Compact chat for the AI: the whole chat (or the newest `last`), R = ร้าน, C = ลูกค้า, pictures as [รูป]."""
    lines = [f"ลูกค้า: {name}"]
    if plan:
        lines.append(f"ระบบผ่อน: {plan.get('item')} คงเหลือ {plan.get('balance')} เลยกำหนด {plan.get('late_days', 0)} วัน")
    for m in (msgs[-last:] if last else msgs):
        body = (m.get("text") or "").replace("\n", " / ")[:300] or ("[รูป]" if m.get("kind") in ("media", "raven_media") else f"[{m.get('kind') or 'อื่นๆ'}]")
        lines.append(f"{m['at'][:10]} {'R' if m['from_shop'] else 'C'}: {body}")
    return "\n".join(lines)
