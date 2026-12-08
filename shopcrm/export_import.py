"""Reads Instagram's official "Download your information" export (JSON). No login, no risk to the account."""
import json
import re
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


def fix_text(s: str) -> str:
    """Instagram exports UTF-8 text as if it were Latin-1, so Thai comes out garbled. Undo that."""
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def _threads(source: str) -> list[dict]:
    """Every message_*.json in an unzipped export folder, or straight from the .zip Meta sends."""
    if zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as z:
            names = sorted(n for n in z.namelist() if re.search(r"(^|/)message_\d+\.json$", n))
            return [json.loads(z.read(n).decode("utf-8")) | {"_dir": PurePosixPath(n).parent.name} for n in names]
    return [json.loads(f.read_text(encoding="utf-8")) | {"_dir": f.parent.name} for f in sorted(Path(source).rglob("message_*.json"))]


def read_export(source: str, shop: str | None = None) -> tuple[list[dict], list[dict]]:
    """Returns (customers, messages) from an export folder or .zip.
    shop: the shop's display name; guessed as the one participant found in the most chats if not given."""
    threads = _threads(source)
    if not threads:
        raise ValueError("ไม่เจอไฟล์ message_*.json (ตอนขอไฟล์จาก IG ต้องเลือกรูปแบบ JSON และเลือก 'ข้อความ')")

    if not shop:
        seen = Counter(n for t in threads for n in {fix_text(p["name"]) for p in t.get("participants", [])})
        shop = seen.most_common(1)[0][0] if seen else ""

    customers, messages = {}, []
    for t in threads:
        cid = t["_dir"]
        others = [fix_text(p["name"]) for p in t.get("participants", []) if fix_text(p["name"]) != shop]
        customers[cid] = {"id": cid, "name": fix_text(t.get("title", "")) or ", ".join(others) or cid}
        for i, m in enumerate(t.get("messages", [])):
            at = datetime.fromtimestamp(m["timestamp_ms"] / 1000, timezone.utc).isoformat()
            messages.append({
                "id": f"export:{cid}:{m['timestamp_ms']}:{i}",
                "customer_id": cid,
                "from_shop": int(fix_text(m.get("sender_name", "")) == shop),
                "text": fix_text(m.get("content", "")),
                "link": (m.get("share") or {}).get("link", ""),
                "at": at,
                "source": "export",
            })
    return list(customers.values()), messages
