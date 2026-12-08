# Api AI Shop analysis

**A local assistant for shops that sell through chat:** it keeps the chats on the shop's computer, sorts customers, reads bank transfer slips with OCR, tracks installment balances, and has an AI look over new chats every day.

> A personal study project in building an end-to-end data checking system on real chat data: ingest → read images (OCR) → verify and match → report.
> Not tied to one kind of product: clothing stores, game top-up services, camera shops or any online shop (pick the shop type on the page).
> Channels: **Instagram** today; the data model is ready for more, such as Facebook Messenger and LINE.

[ภาษาไทย](README.th.md) · **Not technical? Copy [AI_README.md](AI_README.md) into an AI assistant: it interviews you about your shop and walks you through setup step by step.**

---

## How it fits together

```mermaid
flowchart LR
  IG[Customer chats<br/>Instagram today<br/>Facebook / LINE later] -->|data export or API| DB[(Local SQLite)]
  DB --> CLS[Customer stages<br/>set by the shop or the AI]
  DB --> PIC[Pictures customers sent]
  PIC -->|Tesseract OCR| SLIP[Slip reading<br/>amount, date, receiver, reference]
  SLIP --> MATCH[Receiver matching + duplicate check]
  DB --> LED[Installment cards the shop writes]
  MATCH --> LED
  LED --> WEB[Web page, desktop and phone]
  MATCH --> WEB
  CLS --> WEB
  AI[Daily AI check of new chats<br/>chain of providers] --> CLS
```

## Screenshots

> Every image uses a **made-up demo shop** (customer names, slips and account numbers are all invented). Build it yourself with `python tools/make_demo.py demo-shop`.

**1. Chat list:** filter by group or by who received the money (💰). Each chat shows its stage, receiver, slip count, balance owed and the AI's short note; chats the AI is unsure about get a yellow "check this" badge.

![Chat list](docs/screenshots/01-chats.png)

**2. A chat and the customer panel:** slips in the chat are tagged with the amount and receiver OCR read. On the right: tick one or more stages, and the installment card read from the shop's messages (owed, paid, period, days overdue).

![Chat and customer panel](docs/screenshots/02-chat-and-customer-info.png)

**3. Money:** the year's transfers from slips, by receiver, by month or by customer stage.

![Money by receiver](docs/screenshots/03-money-by-receiver.png)

**4. Slips as cards:** a folder per receiver, plus "to check" and "duplicate / not counted"; "แก้" picks the receiver or fixes the amount. Below: the words that match each receiver.

![Slip cards](docs/screenshots/04-slip-cards.png)

**5. Settings:** online link (Cloudflare), fetching chats with no page open, shop type, and the AI check.

![Settings](docs/screenshots/05-settings-online-and-ai.png)

**6. AI providers:** free ones first, the next one takes over when one runs out; set the interval, reorder, and test each. The page only ever sees a key's last 4 characters.

![AI providers](docs/screenshots/06-ai-providers.png)

**7. On a phone:** the same page, laid out for a small screen.

<img src="docs/screenshots/07-phone.png" alt="On a phone" width="320">

## How it works, briefly

1. **Chats in:** new IG messages are fetched every 15 seconds while the page is open (or every few minutes with no page open, if turned on) and stored in local SQLite.
2. **Pictures read:** pictures customers send are downloaded and read with Tesseract; slips give the amount, date, receiver name and transaction reference.
3. **Checked and matched:** the receiver is matched to the shop's people (name, account tail or wallet), duplicates are caught by reference, and installment balances are updated from the shop's cards.
4. **Sorted:** on its schedule, the AI reads only chats with something new (personal data removed first) and picks a stage and a short note; when unsure, a person checks.
5. **Summed up:** the page shows who to follow up, money in, and slips to check. The shop can correct anything, and its corrections are never overwritten.

## Features by area

### 1. Chat ingestion (today: Instagram)
- Import Instagram's "Download your information" export (safe, no login), or fetch live with instagrapi (unofficial, see caveats)
- New messages arrive while the page is open (optionally also with no page open); older history is crawled page by page and stops on any IG warning
- Everything lives in SQLite on the shop's computer; a list of hundreds of chats opens in a fraction of a second

### 2. Customer stages
- Built-in stages (not bought / interested / reserved / installment / shipping / done / cancelled / after-sale) plus the shop's own
- Several stages per customer; filter by group, by who received the money, or "still owes"
- A **shop type** setting (general / clothing / game top-up / camera) adapts the AI's instructions and a few stage names
- A stage the shop sets by hand always wins over the AI

### 3. Transfer slip checking (OCR)
- Downloads the pictures customers send and reads them with Tesseract (Thai + English), several at once
- Tells slips from other photos and reads **amount, date, receiver name and transaction reference**
- Reading rules tuned on many real slip layouts: several banks, wallet top-ups, apps that print `1.200.00`, and phone photos of screens (enlarge, add contrast, read again)
- Matches the receiver by name (ignoring the Thai vowel and tone marks OCR tends to drop), masked account tails (`xxx-x-x1234-x`) and wallet numbers
- Counts a transaction reference once (allowing for O/0 and l/1 misreads); the shop can check or correct any slip, and its checks are never overwritten
- Totals by receiver, month and customer stage; CSV export

### 4. Installments
- Reads the installment cards the shop types, in several shapes: `[price฿] paid เหลือยอด X`, `(price฿) paid ยอดเหลือ X`, and running subtractions `ยอด 2,690-300 = 2,390`
- Takes off slips sent after the latest card, lets the shop set a balance by hand, and counts days overdue
- Drafts a reminder; the shop reads it and presses send

### 5. AI check
- Every N minutes (once a day by default, 15 minutes at the shortest) or on demand, only for **chats with new messages**: nothing new means no request at all
- Tries providers in order and moves to the next when one is out of quota or fails
  - Free: Gemini, OpenRouter, OpenCode, Groq
  - Paid, optional: Claude, GPT, Gemini, Groq, OpenRouter, or your own OpenAI-compatible gateway
- Configure, reorder and test each provider on the page (tests use a made-up chat)
- The AI can only set a stage and a short note: **it cannot message customers** and never computes money

### 6. Online from anywhere (free Cloudflare tunnel)
- Press "เปิดออนไลน์" to get a random `https://….trycloudflare.com` address that works from any phone, not just the shop's Wi-Fi
- Encrypted with HTTPS, no Cloudflare account and no router port needed; the data stays on the shop's computer
- Can open automatically with the program; the address changes on every start, and a PIN of at least 8 characters is required

### 7. Privacy and safety
- Customer data stays on the shop's computer; the page needs a PIN (locks after 5 wrong tries)
- Before a chat goes to an outside AI, phone numbers, addresses, emails and account numbers are removed, and the customer's name is never sent
- API keys are stored in the local database; the page only sees the last 4 characters
- `.gitignore` keeps databases, slip pictures, cookies and exports out of git

## Measured on one shop's real data

| | |
|---|---|
| Pictures fetched from chats | ~1,500 in about 9 minutes |
| OCR speed | ~0.65 s per picture (8 in parallel: ~6-7 pictures/s) |
| Slips found | ~650, amount read on every one, reference on ~97% |
| Receiver matched automatically | over 99% of counted slips; the few left are mostly pictures IG no longer serves |
| Installment plans read | 63 (4 card shapes) |
| Automated tests | 46, all on made-up data |

## Install and run

Python 3.11+. For slip reading, install [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) with the Thai (`tha`) language.

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python.exe -m shopcrm --db demo.db import sample     # try it on made-up chats first
$env:SHOPCRM_PIN='choose-a-pin'; .\.venv\Scripts\python.exe -m shopcrm --db demo.db web --port 8765
```

Open `http://localhost:8765` (phones on the same Wi-Fi use the address the program prints).

**Windows, no typing:** double-click a launcher in the program folder and type the PIN (it is not stored in the file).
- `OpenLocal.bat`: this computer and phones on the same Wi-Fi; opens the browser for you
- `OpenOnline.bat`: opens the Cloudflare link right away; the link and a QR code appear in the window (PIN of 8+ characters)
- Keep the window open while you use it; closing it stops the program and the online link

Other commands: `report`, `csv`, `pics status|read`, and `ai prompt|list|read|set` for an AI agent on the command line.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

## Roadmap
- More chat channels: Facebook Messenger and LINE (live-fetched chats are stored with a channel prefix, e.g. `ig:`, so a new channel can sit in the same tables)
- Read the QR code on slips (Slip Verify standard) for an exact bank code and transaction reference

## ⚠️ Cookie warning (sessionid)

Live fetching uses the `sessionid` cookie from a browser logged in to Instagram. **That cookie is as good as being logged in:** anyone who has it can use the account without the password.
- **Never share the cookie or `session.json`**: not in chats, emails, or issues on this repo
- **Never commit `session.json`** (it is in `.gitignore`); check `git status` before every push
- The program never asks for or stores the Instagram password; the shop pastes the cookie itself, and it is only ever sent to Instagram
- When you stop using it, press "Disconnect and delete session", then log out other devices in Instagram's security settings so the old cookie stops working
- If you think the cookie leaked, log out all devices and change the password right away
- Try it on a test account first; to avoid cookies altogether, import the "Download your information" file instead

## Caveats
- instagrapi uses Instagram's unofficial API; heavy use can get an account limited or suspended (see [TERMS.md](TERMS.md))
- OCR makes mistakes: anything uncertain goes to the "to check" folder for a person to confirm
- Some free AI tiers may use what you send to improve their products; read each provider's terms first

## License
MIT, see [LICENSE](LICENSE)
