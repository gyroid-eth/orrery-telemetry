# Read Telemetry on your phone

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/mobile.md).

<a id="phone-notifications-optional-android-chrome"></a><a id="turn-it-on-from-cockpit-settings"></a><a id="before-you-start-you-once"></a><a id="the-first-screen"></a>
<a id="steps-1-and-2-tailscale-owner-and-address-you-once"></a><a id="step-3-serve-9443--reader-you-terminal"></a><a id="step-4-who-can-reach-it-you-admin-console"></a><a id="when-it-is-on"></a>
<a id="follow-the-work-on-your-phone"></a><a id="in-demo-mode"></a><a id="what-runs-behind-it"></a><a id="use-phone-access-on-wsl2"></a>
<a id="ask-your-agent-to-set-it-up"></a><a id="install-on-the-home-screen"></a><a id="reading-the-screen"></a><a id="restrict-the-account-and-the-phone-separately"></a>
<a id="enable-manually"></a><a id="verify-on-real-devices"></a><a id="inspect-a-pane-and-send-input-from-your-phone"></a><a id="follow-an-agents-work-in-reader"></a>
<a id="disable-and-restore"></a><a id="explicit-fresh-use"></a><a id="read-an-agents-conversation-history-on-your-phone"></a>

## Full access and worktree choices in New agent

Tap **New agent** on the rail. **Full access** lets the agent run commands and edit files without asking each time. The switch starts off for every new launch. Turning it on applies only to the standalone agent you start here. Child agents and switches to another provider do not inherit it. Reopening the same verified conversation can retain it.

Choosing a Git repository in the folder picker lets you pick **New worktree** (creates a new worktree under `AGENTSTACK_WORKTREE_ROOT`) or **Join** (joins an existing worktree). Computers that restrict spawn folders can still create new worktrees under the managed root when it passes validation. When creation is unavailable, the reason (`create_reason`) is displayed. You can still launch directly in any allowed folder.

Claude may show a warning on first use. Read it and answer it yourself in the conversation. ORRERY never answers automatically. If the full warning or choices are missing, open Terminal.

## Phone and iPad home, Settings, Activity, and usage

- **Bottom navigation and home `⋯` menu**: Compact bottom tabs (**Orbit**, **Worktrees**, **Activity**) give more room to the graph and lists. Home **⋯** contains **+ New agent**, **Find agent**, **Split view**, **Machine resources**, **Computer**, and **Settings**. Open **Usage** from the top rings (also available in conversations and split view).
- **Settings**: Home **⋯** → **Settings** groups:
  - **Demo mode**: toggle Demo on this device without changing the computer's setting. Only configured words (**Also hide these words**) and, when enabled, URLs and file paths (**Hide URLs and file paths**) are hidden; names, portraits, images, and buttons remain usable. Notifications also mask configured words and omit message bodies. When Demo is enabled on the computer, the sheet shows `On from this computer` and disables the local switch.
  - **Display**: **Theme** (`Dark`, `Light`, `Auto`), **Text size** for **Conversations** (90%–150%), **Agent faces** (`Pixel`, `Photo` when photos are available), and **Usage rings** toggles.
  - **Agent graph**: Choose Focus depth (**1 hop**, **2 hops**, or **3 hops**; default **2 hops**). While dragging a node, its name and role and those of its direct neighbors move with their faces; **Drag names** (1–30) and **Drag roles** (0–30) set how many show. Node rings use machine colors.
  - **Voice**: **Language** (`Auto`, `日本語`, `English`), **Interruption sensitivity** (`Low`, `Std`, `High`), and **Scientist voices** when supported.
  - **Notifications**: per-agent **Work finished** notifications.
  - **Pen**: **Pen wheel sound** on/off.
- **Usage rings**: The top bar shows usage as rings (on iPad, remaining numbers appear inside the rings). When an available, non-updating reading trails elapsed-time pace by 3 or more points, a thin arc and dot mark the pace on the ring and the tooltip adds `<delta>% vs pace` (for example, `-12% vs pace`). Tap to open **Provider usage**.
- **Machine resources**: **Load** / **Unload** local models (**Back** / **Confirm** in the review step) and browse **Not loaded · `<N>`**. Unreadable GPU readings appear as `—`.
- **Activity**: Phone **Activity** summarizes agents one line each at the top (agents awaiting confirmation or reply first) and lists Mail with route, subject, and excerpt, expanding inline to full text. Older peers show participants and time only. The graph pauses redraws while Activity is visible.
- **Split-view close button**: Each pane in phone/tablet split view has a top-right **×** button. If closing is refused, the reason appears in that pane.

## Worktrees on phone and iPad

**Worktrees** on phone and iPad shows who is working on what and how far each task has come. A worktree is another working folder created from the same Git repository on its own branch, so multiple agents can work at the same time without overwriting each other's files.

- Search stays pinned to the right end of the header; unreachable machine names and sync status appear underneath. Add local or connected full-access peer repositories from **All repos** (up to 12); restore ones hidden with the eye button from **Hidden**.
- Active work is grouped by state (**Needs you**: waiting for you, **Working**: in progress, **Idle**: waiting, **Uncommitted**: uncommitted changes, **First changes**: changes before the first commit). Outside search, unassigned items and overflow rows fold into one per-day **`<N> more branches`** button (expanding to **Show fewer branches**). Assigned worktrees stay visible. Uncommitted changes appear as hollow yellow circles with dashed lines, and skipped rows connect straight to the visible ancestor.
- The right edge shows where each commit stands with an icon and label:
  - **Local**: uncommitted changes, a repository with no remote, or a commit not yet pushed to a remote.
  - **Pushed**: a commit pushed to a non-default branch or unmerged PR on the remote (such as GitHub) and not yet in the default branch.
  - **Default branch name** (**Main** for `main`, **Master** for `master`): a commit already in the remote default branch or a merged PR.
  - **Unknown**: a commit whose remote state cannot be fetched or lies outside the history walk limit.
- Active rows add **Needs you** / **Working**, and committed rows with a PR add `#<N>` (or `#<N> open` while open).
- Manual titles take precedence (falling back to **Untitled work**), and `exp/` branch prefixes are omitted from row labels. Duplicate commit subjects in the same repository show an 8-character short SHA, and live agents keep their current portrait on past rows. Open **Git details** on any row to inspect branch, merge, and commit details.
- Live agents open in one tap (**Open Reader**; otherwise **Agent unavailable**). History rows show **Open Reader** / **Read conversation** only when the target can be opened.
- The `● Your turn` banner appears on phones and tablets only.

### Worktrees title translation (off by default)

- Open **⋯** → **Settings** → **Worktrees** and toggle **Translate titles** (**off by default**). Pick from `Claude`, `Codex`, `DeepSeek`, `OpenCode Go`, or `Local` (keyless, plus running `strata` servers with OS keychain/secret-service credentials) and tap **Use model**. No choices appear only when running directly on native Windows (WSL works normally).
- **Translation uses quota from the selected service.** Even opening on a view-only phone runs once when untranslated titles are visible.
- Supports `ja` and `en` browser languages, showing cached titles first and requesting up to 40 untranslated visible titles per batch. Destination notes, skipped titles, and pauses (10 minutes for permission errors, 1 minute otherwise) match [desktop Worktrees](dashboard.en.md).

## Desktop sticker voice and mobile voice

- **Desktop sticker cards**: Voice input on Mac and Windows desktop sticker cards runs in the cockpit desktop app, not the mobile relay.
- **Mobile sticker cards**: Sticker cards on the phone have their own microphone button (**Dictate reply**).
- **Cross-machine voice relay**: Cockpit voice across machines uses telemetry's authenticated Peer Mail WebSocket routes (`/api/peer-relay/<machine>/voice/status` and `/voice/ws`, subprotocol `orrery-voice-v1`).
- **Deferred speech during a call**: Speech spoken while an agent is busy stays in order until it is ready. Hanging up while speech is waiting appends it to the draft for the same agent.

## Stickers on your phone

Tap the count near the bottom of Reader to open the latest sticker. Swipe left or right (outside the 24 px screen edges) or use the arrows to move between cards, or open the list and tap a summary; drafts and attachments stay intact as you move. The book opens the sender’s Reader. Use the back arrow to return. Incoming stickers leave the current input focused. The down arrow folds the deck and keeps the question pending.

Drag the folded count anywhere on the screen. It stays where you let go, on this phone, and moves only to stay visible after a rotation or above the keyboard. Until you move it, it sits above the reply field and the voice controls.

Finish composing and tap the up arrow to reply. Enter never sends. On stickers without choices, you can also tap **OK** (`Reply OK`) to send “OK” in one tap (disabled while typing or attaching files). The automatic sticker that tells you an agent is stopped at a confirmation has no **OK**, because a reply does not approve anything. Use the paperclip (**`Attach`** → **`Choose a photo`** (JPEG, PNG or WebP) or **`Choose a file`**) to attach up to 8 images or files to your reply. Each attachment shows its progress. If one fails, tap **Retry** on its row to upload only that item again. The × dismisses a sticker without replying or approving anything. Both actions require phone input access. **Replies and dismissals still take effect in Demo.** If the result is uncertain, retry with the same text. The list refreshes if another device acted first.

- Mail verifies the sender and saves the request before attempting desktop display. WSL works without the desktop app. Update Mail, the dashboard and the phone relay together. Desktop synchronization also requires an app that implements the contract below.
- The ledger retains the question, the detail and the attachment’s path until resolution. A reply, a dismissal, a close by the sender or the end of the sender’s registration erases the path. The ledger never stores the file’s contents. A reply persists as ordinary Mail addressed to the originating agent itself. A receipt remains after resolution to prevent duplicates.
- If a sticker closes before your reply is sent, your words stay with “Closed · Not sent” and can be copied. Pressing × or reloading the page discards them. “Unconfirmed · Retry” means the phone could not tell whether the reply arrived. Sending again never delivers it twice.
- When the sender offers choices, they appear on one sheet with the reply field. If you can pick one, tapping it sends it. If you can pick several, tick them and tap the up arrow. Words you have already written go along. You can also ignore the choices and just write.
- A sticker with a file shows its name. Tap it to read the file inside the sticker, above the reply field, and tap again to close it. Tap an image for full screen. Only the file attached to that open sticker can be read, and its path never reaches the phone. For a `.md` file in an Obsidian vault, the list also carries the vault’s folder name and the place inside it. A sticker on another computer uses this to open the same note in its own vault. The phone does not show it.
  - Markdown and text longer than 32 KiB show only the start. Markdown inside a vault can show more. PDFs open up to 16 MiB and videos up to 512 MiB. On Android, iPhone and iPad, PDFs open inside the screen with vertical scrolling and zoom; desktop browsers keep their built-in PDF viewer for selection, search and print. Local images inside Markdown and links to other notes do not open. A file that cannot be shown gives a reason, and you can still reply.
  - HTML (up to 8 MiB), Word, PowerPoint and Excel (docx, pptx and xlsx, up to 16 MiB each) and 3D models (STL and OBJ, up to 4 MiB) also open. To add comments or draw, open the file and tap the expand button at the top right. It opens large in the sender’s conversation. Closing it returns you to the sticker with your unfinished reply intact. You can keep sending comments for one hour after expanding it, even once you have answered the sticker.
    - Word and PowerPoint are shown as PDF. The computer that holds the file needs LibreOffice.
    - You can switch sheets in Excel and turn a 3D model with your finger. Local images used by an HTML file do not appear.
    - For Word, PowerPoint, Excel and 3D, cockpit on the computer that holds the file must also be up to date.
  - The relay from another computer limits each response to 16 MiB. Videos arrive in small parts when the browser requests byte ranges. A video requested in one go or a file that grows during conversion or encoding may exceed this limit. Animated GIFs are view-only. The phone preview is limited to 300 frames and 16 million pixels across all frames.
  - Files on a paired computer appear only when its Mail, dashboard and phone relay are also up to date. An older computer, or a sticker sent before the update, shows neither the name nor a reason.
- The existing roster carries peer counts. The local snapshot carries the count. Stale marks the last known count while a machine is disconnected and actions on that machine are disabled. More loads the next 50 per machine.
- Enable Reply needed on the originating computer for background notifications. The first observation skips the backlog. With previews off, Demo on, or Demo status unavailable, the notification shows only ORRERY and Reply needed. When Demo status is unavailable, the question is hidden because the relay cannot check whether Demo should mask it. Opening it fetches pending stickers after owner authentication. Failed notifications leave the ledger intact.

### Integration contract

Run the relay and dashboard under the same user with the same runtime directory. The internal sticker API verifies requests with a private key generated at relay startup. It rejects replies and dismissals in read-only mode. Cached summaries omit sender names and question text.

`GET /view/stickers` returns an opaque origin_instance, key, revision, summary and detail. Use before for the next page. Both `POST /view/stickers/reply` and `POST /view/stickers/dismiss` take origin_instance, key, revision and operation_id (UUID v4). Only a reply includes text (up to 2,000 characters). Callers cannot select a recipient. Reusing an operation ID with another sticker, text or revision returns 409. Retrying a committed operation returns its result. A competing action or stale generation returns 409. The dashboard reads the database in read-only mode. The originating Mail service authenticates writes and resolves the sticker in the same transaction as the reply and recipient records.

### Desktop resolution protocol for Part 2B

The originating Mail ledger owns the state. The desktop talks only to its local Mail service. The caller cannot choose a peer. The opaque phone key and phone origin_instance are incompatible with this API.

#### Connection and display

1. During a verified Mac or Windows session, atomically publish the owner-only (0600) descriptor `$AGENTSTACK_HOME/runtime/sticker-bridge.json`. The default home is `~/.agentstack`. Its only fields are integers `version=1` and `sync=1`, and strings generation (1–128 ASCII letters, digits, dots, underscores or hyphens), secret (32 random bytes in hex) and url (HTTP with a numeric loopback address, explicit port and path `/telemetry/sticker/display`). Use real directories owned by the same user for the stack home and runtime. Neither may allow group or other writes. The descriptor must be a regular file. Rotate the key and generation on reconnect. Remove only your generation's descriptor on exit.
2. The signed display POST on Windows and on a Mac receiving a remote sticker, or each local Mac `orrery-annotate` item carries `sync = {key, revision}`. Preserve it through the Mac helper. Include sync and the positive sender ID in the display signature. Store both values with the displayed sticker. The key object has exactly these fields. Preserve integer precision through signed 64 bits.

| Field | Meaning |
| --- | --- |
| origin_instance | Raw originating Mail instance ID, 1–64 ASCII letters, digits, underscores or hyphens |
| sender_id | Positive integer agent ID at the origin |
| request_id | Original request ID, 1–48 ASCII letters, digits, underscores or hyphens |

The revision is the positive integer from the display request. Never reconstruct the key from a forwarded display ID or display name. Keep identifiers out of UI, notifications and logs. Demo uses the same identifiers for reconciliation.

#### Desktop receipts and checks

Send `POST /telemetry/sticker/sync` at the configured local Mail HTTP root, without the MCP prefix. Omit query parameters, Origin, browser Fetch headers, compression and chunked encoding. Supply `Content-Type: application/json` and a single Content-Length of 1–2048 bytes. Duplicate keys and extra fields are rejected.

- Common fields are `version=1`, `kind="sticker-sync-v1"`, the current generation, nonce (16 fresh random bytes as 32 lowercase hex characters), expires (integer Unix seconds from now through five seconds ahead), action, key and mac.
- For `action="check"`, send only the common fields. Check each retained key on startup and reconnect, and check before rendering a delayed display. Show only verified pending stickers. Close replied or dismissed stickers. A close received during a check supersedes an earlier pending result.
- Send `action="reply"` after cockpit delivery succeeds or `action="dismiss"` on ×. Include the original revision and operation_id (canonical lowercase UUID v4). Omit text and recipient. On uncertainty, sign a fresh receipt with the same operation ID, key, revision and action. Never repeat cockpit delivery when retrying a receipt.
- Compute mac as 64 lowercase hex characters of HMAC-SHA256 with the hex-decoded secret over the whole JSON object excluding only its top-level mac. Use UTF-8, recursively sorted keys, no whitespace and unescaped non-ASCII characters, equivalent to Python `json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)`.
- Authenticated responses carry kind, generation, the request nonce, integer code, state when known, and mac computed the same way. Verify the signature, nonce, generation and agreement between code and HTTP status. Pre-authentication failures carry only code. An unverified response cannot confirm resolution. The nonce correlates responses with requests. The same signed request may arrive again within the five-second window. A ledger compare-and-swap on state and revision together with operation_id guarantees idempotency.

| Code | Meaning |
| --- | --- |
| 200 | Check, committed action or identical retry. State is pending, replied or dismissed |
| 400 | Malformed envelope, unexpected fields or invalid UUID |
| 403 | Invalid caller, signature, time, display route or current peer permission |
| 409 | Competing action, stale revision or sender generation, or reused operation ID. Reconcile current state |
| 503 | Storage or transport unavailable. Treat as uncertain, as with timeouts and unsigned responses |

The origin checks pending state and revision under `BEGIN IMMEDIATE`, clears the content and advances the revision. A desktop receipt creates no Mail or approval. The next existing phone snapshot reflects the new revision. Cockpit delivery and ledger commit are separate transactions. A concurrent reply that has already been delivered cannot be recalled.

#### Mail close events

After commit, attempt one close per recorded display destination except the reporting one. POST to the display URL with the signed common fields and `action="close"`. The only application data is key. Omit revision, text and terminal state. Verify the signature, generation, expiry and nonce. Close only the exact three-field match. Return HTTP 200 with `{"status":"closed"}` even when already closed. Never echo a received close as a user dismissal. Delivery failure leaves the commit intact. There is no periodic check or background retry. The origin applies one shared one-second deadline to all close destinations. Committed actions wait at most 100 milliseconds for delivery. Limit the response body to 4096 bytes and the entire HTTP response, including headers and chunk framing, to 8192 bytes.

Never identify a physical device solely by a self-reported ID or label. A receiving Mail service reserves the display and records the route in one transaction. Retries must match the original key and revision. The route stores the peer certificate SHA-256 fingerprint. Mail verifies the current pin in both directions for checks, actions and closes. Changing the certificate under an existing label cannot transfer older routes to the newly paired device. Legacy peer routes without a pin are also rejected.

Paired Mail services use the existing pinned mTLS `POST /v1/deliver`. Display extends sticker-v1 with sync. Checks, receipts and closes carry kind, action and key, plus revision and operation_id for mutations. Responses use HTTP 200 with code and optional state. Mail checks the certificate-bound peer, the recorded route, the origin's sticker_target or sticker_targets and the destination's sticker_sources. Further forwarding is forbidden.

Upgrade Mail first and omit sync from the descriptor until support is known. Legacy displays remain display-only. Only an explicit invalid response to an extended display permits one fallback without sync. A timeout does not trigger an application-level display retry.

## Comment on a file or listen to it

Open a file from its card in a conversation, or tap its path in a message. Paths work in conversations on the computer your phone connects to. To send comments, first enable input for that conversation on the phone.

1. Select text in Markdown or a PDF, or use the pencil to box a PDF figure or still image.
2. Enter a comment and tap **Add** or **Save**. To reply with just the quote, tap **Reply with quote** before typing if the button is available.
3. Tap a number to edit or the count to list comments. Choose **Return to draft**, check the recipient and count, then tap the up arrow to send the batch. Drafts remain until accepted.

When you add photos or files to a reply or a file comment, each one gets a row with its progress. If one fails, **Retry** uploads only that item again and **×** drops it. Until every row is finished, sending, **Add** and **Save** do not go through and your draft stays.

One tap sends attachments, quoted replies, commands, dictated text and terminal input. Tapping an answer or approval choice sends it immediately. For multiple selections, tap **Send choices** when ready. If the recipient or request changes, sending stops. Check the terminal if delivery is uncertain. When a message may already have arrived, **Send again** confirms a repeat attempt.

If the connection drops, you can still review the parts already loaded in the open preview. Send after reconnecting. Yellow marks show changed text in PDFs, Word and PowerPoint, changed passages in Markdown and changed cells in Excel.

Word (.docx) and PowerPoint (.pptx) open as PDFs with LibreOffice on the computer holding the file. In Excel (.xlsx), select cells to inspect formulas, then tap the pencil. Add comments across sheets and return to a cell from the list. Only recalculating missing results needs LibreOffice, which works on a copy.

- **Pen**. Tap the small round button that appears after the pencil. You can draw on PDFs, Word, PowerPoint, still images, HTML, Markdown, 3D models and a paused video. Choose tools and colors from the wheel. Three dials around the center set the width (upper left), opacity (upper right) and smoothing (bottom). The color ring clicks by default as you turn it. To mute it, switch off **⋯** → **Settings** → **Pen** → **Pen wheel sound** on the home screen. The tool for drawing around a target adds a number and a comment box. Two fingers still scroll and zoom while you draw. See [how to use the pen](https://github.com/gyroid-eth/orrery/blob/master/docs/en/read-a-file.md#mark-up-a-file-with-the-pen).
  - Open the same image or PDF in the same conversation on devices connected to one computer. Each stroke appears on the other device when you lift the pen. Either device can send the combined strokes. Erase and Undo affect only strokes drawn on that device. Send pages with comments or attachments from the device where you added them.
  - **Pasted screenshot annotations**. On phone and iPad, open a pasted image to draw or add region comments and share pre-send annotations with the desktop conversation connected to the same computer (remote conversations stay local to the device; briefly leaving for a screenshot keeps the image and annotations for the same recipient and device). Expired image references recover when the original can be verified, offer sending comments and positions without images, and explain the 8-megapixel preview limit.
- **Video**. Pause and box an area with the pencil to include the time and a crop. Tap the number to return to that frame or press **▶** below the video to resume. To select a time range, drag along the bar below the video or tap the current time once for the start and once for the end. Use **‹** and **›** to adjust by 0.1 s, then **+** to comment on the range.
- **3D** (STL or OBJ, up to 4 MiB). Rotate with one finger and zoom or pan with two. Mark the surface with the pencil to send the position and viewing angle. You can also measure the distance between two points, hole diameters and sections, then comment on the value. See [how to measure a 3D model](https://github.com/gyroid-eth/orrery/blob/master/docs/en/read-a-file.md#measure-a-3d-model).
- **HTML** (up to 8 MiB). On the slide, tap the pencil, then text or blank space. To quote a passage, press and hold a word, adjust the handles and tap the pencil beside the selection. **Select area** records one box as drawn and restores normal controls. Edit text on desktop. For comments, update cockpit and Telemetry on both computers. Older versions offer **Open in browser** locally or source text on a remote computer.

Configure speech on the computer the phone connects to. Select text in a conversation or document and tap the speaker. PDFs and Markdown also support full playback and resuming on the same device. Choose a voice and speed in the playback bar. Where the device and browser allow it, playback continues with the screen off. Lock screen controls can pause, move between sentences or skip ten seconds in either direction. The document title and voice information may appear there.

## Follow work on another computer

On the home screen, pull the lower divider up to see Activity and down to return to the graph. With full access, you can change permissions and reasoning effort for agents on another computer when supported. Enable **Reply needed** for questions and approvals or **Work finished** for the end of the selected agent’s turn.

## Find a message

Tap the magnifier above a conversation, enter words and select a hit to jump to it. **Search all agents** at the end of the results includes named conversations that have ended. They open read-only. Full access peers receive your query and can also search your past conversations. Update the cockpit and ORRERY Mail on both computers. Mail-only peers receive no query.

Tap **Copy** on a message you sent to copy your words without the quoted passages or attachment details. Individual comments come in display order, followed by your overall message. A blank line separates each part. Line breaks and Markdown within each part stay intact. The button is hidden when the text was shortened, or when the Reader cannot separate your words from quotes or attachments. Text in the same form as the record's own headings, such as a line with only `Message:`, may be left out.

Use **Copy** on a reply to copy the original Markdown. If you sent more than three comments, tap the remaining count in the message to expand it. Selecting dot or Muse without a terminal opens the Mail exchanged with that agent.

## Approval cards, usage limits, and model switching

- **Approval cards (five harnesses)**: Claude Code, Codex CLI, Antigravity, dsh, and Hermes confirmation screens show supported choices as **Approval needed** cards, including Antigravity 1.6 `⚑ 1 needs you` and stacked questions, dsh approval cards, and wrapped Codex approval screens. When choices or full text cannot be verified, the card shows **Approval needs terminal review** with **Open terminal** instead of guessing keys.
- **Switching at a usage limit**: While a usage-limit screen is open, **Usage limit reached** → **Switch model** (or choosing a model in the composer) switches to the next model without treating the screen as a regular question. Real questions and approvals are never turned into model switches.
- **Live Codex Fast toggle**: Running Codex CLI conversations that support Fast show **Fast** beside the effort control in details and phone Reader. It can be toggled while Codex is working and applies from the next reply once accepted.
- **Steer with attachments and queue promotion**: Attachments, document notes, and multi-line text can be sent to the current turn (Steer). Queued items can be promoted to the current turn with **⚡** only when the target is verified.

## Close an agent after its current task

If **Exit** shows **Closes when the work is done**, the agent will close after the task finishes. The request expires if the task is still running after 30 minutes. If you see **Exit again to stop now**, press **Exit** again to interrupt the task. Check the warning before closing an agent waiting for approval or an answer.

## Load or unload a model

Tap the hexagon at the top, choose a computer and model, then select **Load** or **Unload**. Review affected models and waiting users before confirming. Active models cannot be unloaded. If the outcome is unclear, check the inventory. Requests are never automatically retried. Register for Web Push to receive results for phone requests even after closing the page. See [configuration](configuration.en.md).
