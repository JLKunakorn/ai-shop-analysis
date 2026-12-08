# Api AI Shop analysis Terms of Use

Last updated: 7 December 2026 · [ภาษาไทย](TERMS.th.md)

Api AI Shop analysis is MIT-licensed open-source software that you install and run on your own computer. By pressing "Confirm, connect IG" or otherwise using the program, you agree to these terms.

## 1. Not an Instagram or Meta service
This program is not affiliated with, endorsed by, or authorized by Instagram or Meta. "Instagram" is a trademark of Meta Platforms, Inc.

## 2. The Instagram connection is unofficial
- Connecting, fetching, replying and posting use instagrapi, which talks to Instagram through a method that is not the official API.
- **This goes against Instagram's Terms of Use.** Instagram may ask you to verify, restrict, lock or disable your account.
- You accept this risk entirely. The developers are not responsible for restricted or disabled accounts.
- For long-term, low-risk use, switch to the official Instagram API.

## 3. Your obligations
- Use it only with **your own Instagram account** or one you are authorized to manage.
- **No bulk messaging, spam or automated sending.** Every message and post must be typed and sent by you.
- Follow Instagram's Terms of Use and Community Guidelines and applicable law.
- Do not use the program to deceive, harass, or collect other people's data without the right to do so.

## 4. Data and privacy
- **Password:** the program never asks for or stores your Instagram password. You connect by pasting the `sessionid` cookie from your own logged-in browser.
- **Session cookie:** after connecting, the program keeps the session (including the `sessionid` cookie) in `session.json` on your computer only, so you don't have to log in every time. Delete it any time with "Disconnect and delete session". Anyone who gets this file may be able to access your account; never share it.
- **Chats and customer data:** stored in `shop.db` on your computer only. Nothing is sent to the developers; there is no usage tracking.
- **AI check (optional, off until you add a key):** chats with something new are sent to the AI providers you set up, in your order, to pick a stage and a short note. Phone numbers, addresses, emails and account numbers are removed first and the customer's name is not sent, but the rest of the chat text is. Some free AI tiers may use what they receive to improve their products: read each provider's terms. API keys are kept in `shop.db` on your computer.
- Chats contain your customers' personal data. You are the data controller under data protection law (e.g. Thailand's PDPA) and must keep it secure, use it for its purpose, and delete it when no longer needed.

## 5. What the program can do once connected
- Read recent chats, posts and comments of the connected account when you press "Fetch latest" or "Refresh chat".
- Send a message you typed when you press "Send" (at least 4 seconds between messages).
- Post a photo you chose when you confirm the post.
- It never likes, follows, or sends anything on its own.

## 6. Disconnecting
Press "Disconnect and delete session" in the program, and, to be sure, log out other devices in Instagram's security settings. To delete all customer data, delete `shop.db`.

## 7. No warranty
The software is provided "as is", without warranty of any kind, under the MIT license. The developers are not liable for any damage arising from its use, including restricted accounts, lost data, or messages sent in error.

## 8. Changes
These terms may change with new versions. The latest are in `TERMS.md` and `TERMS.th.md` in the project.
