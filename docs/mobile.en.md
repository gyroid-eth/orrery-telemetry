# Read Telemetry on your phone

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/mobile.md).

<a id="phone-notifications-optional-android-chrome"></a><a id="turn-it-on-from-cockpit-settings"></a><a id="before-you-start-you-once"></a><a id="the-first-screen"></a>
<a id="steps-1-and-2-tailscale-owner-and-address-you-once"></a><a id="step-3-serve-9443--reader-you-terminal"></a><a id="step-4-who-can-reach-it-you-admin-console"></a><a id="when-it-is-on"></a>
<a id="follow-the-work-on-your-phone"></a><a id="in-demo-mode"></a><a id="what-runs-behind-it"></a><a id="use-phone-access-on-wsl2"></a>
<a id="ask-your-agent-to-set-it-up"></a><a id="install-on-the-home-screen"></a><a id="reading-the-screen"></a><a id="restrict-the-account-and-the-phone-separately"></a>
<a id="enable-manually"></a><a id="verify-on-real-devices"></a><a id="inspect-a-pane-and-send-input-from-your-phone"></a><a id="follow-an-agents-work-in-reader"></a>
<a id="disable-and-restore"></a><a id="explicit-fresh-use"></a><a id="read-an-agents-conversation-history-on-your-phone"></a>

## Stickers on your phone

Tap the count near the bottom of Reader to open the latest sticker. Step through cards with the arrows or open the list and tap a summary. The book opens the sender’s Reader. Use the back arrow to return. Incoming stickers leave the current input focused. The down arrow folds the deck and keeps the question pending.

Finish composing and tap the up arrow to reply. Enter never sends. The × dismisses a sticker without replying or approving anything. Both actions require phone input access. Demo hides the sender, machine, question, details and draft. **Replies and dismissals still take effect in Demo.** If the result is uncertain, retry with the same text. The list refreshes if another device acted first.

- Mail verifies the sender and saves the request before attempting desktop display. WSL works without the desktop app. Update Mail, the dashboard and the phone relay together. Synchronizing dismissal with desktop displays is separate work.
- The ledger retains question and detail until resolution. It excludes the attachment and its path. A reply persists as ordinary Mail addressed to the originating agent itself. A receipt remains after resolution to prevent duplicates.
- The existing roster carries peer counts. The local snapshot carries the count and latest summary. Stale marks the last known count while a machine is disconnected and actions on that machine are disabled. More loads the next 50 per machine.
- Enable Reply needed on the originating computer for background notifications. The first observation skips the backlog. With previews off or Demo on, the notification shows only ORRERY and Reply needed. Opening it fetches pending stickers after owner authentication. Failed notifications leave the ledger intact.

### Integration contract

Run the relay and dashboard under the same user with the same runtime directory. The internal sticker API verifies requests with a private key generated at relay startup. It rejects replies and dismissals in read-only mode. Cached summaries omit sender names and question text.

`GET /view/stickers` returns an opaque origin_instance, key, revision, summary and detail. Use before for the next page. Both `POST /view/stickers/reply` and `POST /view/stickers/dismiss` take origin_instance, key, revision and operation_id (UUID v4). Only a reply includes text (up to 2,000 characters). Callers cannot select a recipient. Reusing an operation ID with another sticker, text or revision returns 409. Retrying a committed operation returns its result. A competing action or stale generation returns 409. The dashboard reads the database in read-only mode. The originating Mail service authenticates writes and resolves the sticker in the same transaction as the reply and recipient records.
