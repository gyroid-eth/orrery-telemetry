---
name: sticker
description: Answer a question on an ORRERY desktop sticker and in chat. Use for /sticker, $sticker, or a request to show the answer on a sticker (答えを付箋で).
---

# Answer on a sticker

Use the question after the skill name. Resolve “this” from the referenced message, attachment or conversation. If the user only wants the last answer on a sticker, reuse it. If the subject is genuinely unclear, ask one short clarification in chat and stop.

1. Answer in the user's language. Check the facts as you normally would. State uncertainty when it matters. A question about an action does not authorize performing it.
2. Put a self-contained **answer** in `question`, the visible headline. Lead with the conclusion, including the topic. Use optional `detail` for a reason, condition or next step. Keep each field on one plain line, up to 120 and 240 characters respectively. Keep secrets, private identifiers and sensitive details off the desktop. If no safe summary is useful, answer in chat only.
3. Before finishing the turn, call the bound ORRERY Mail `send_sticker` once. Use a fresh opaque `request_id` for each new request (1–48 ASCII letters, digits, hyphens or underscores). Keep it stable for the same request. Use only the fields below. The proxy supplies the sender and the configured display route.
4. Always leave the answer and any supporting evidence in chat. Only `shown` confirms display. If the tool is missing or fails, briefly report the reason in chat. Do not retry an uncertain delivery or wait for dismissal.

Optional fields include `color` (coral, blue, gold or mint) and `file` (one absolute path up to 1024 characters). Only name a readable regular file safe to show the user. A local Mac can reveal it in Finder. Phones preview UTF-8 text, HTML, PNG/JPEG/GIF/WebP, PDF, DOCX/PPTX/XLSX, STL/OBJ and MP4/MOV/WebM. Embed images in HTML so phones can display them. Never put a sensitive path in the text.

For `/sticker 付箋を閉じると承認になる？` use this format with a new ID each time.

```json
{"request_id":"ans-2d831bd6ac74","question":"付箋を閉じても承認にはなりません。","detail":"× や時間切れで消えるのは画面の表示だけです。承認が必要な場合は Reader で操作します。"}
```
