# Network label harness (manual, not CI)

A synthetic check for the shared parts (`dashboard/network_graph.css`,
`network_node.js`, `network_core.js`). It builds two machine clouds, 14 agents
on `MachineA` and one on `MachineB`, with long fictional names and long role
pills. All names, machines and roles are generic; nothing here comes from a
person or a real host.

It answers three questions the real cockpit page also asks:

1. Is every name in `.node-labels-layer` above every medallion?
2. Do names, role pills and neighbouring medallions stop overlapping?
3. Does only a real rename keep the amber `.nlab-subst` mark (a hyphen-only
   request must stay ink)?

## Run it

From this worktree, open the file directly in Chromium:

```sh
open tests/fixtures/network_labels_harness.html        # macOS
# or: chromium tests/fixtures/network_labels_harness.html
```

No server, fetch or dashboard port is involved; the page loads the shared
files from `dashboard/` by relative path.

1. The default is **Desktop 1280×800**. Wait for `PASS · names, role pills and
   medallions do not overlap`.
2. Click **Phone 412×860** and confirm `PASS` again. The page sets the same
   `#net` class and the shared physics to a 412×860 container.
3. Confirm there is exactly one amber label: `WorkerNovember` (requested as
   `WorkerNovemberRenamed`). `WorkerBravo` was requested as `Worker-Bravo`;
   it must stay in the normal ink colour with no amber mark.

`#result` prints up to 20 conflicts on failure, and the verdict is also on the
body for a headless run:

```sh
chromium --headless=new --disable-gpu --no-sandbox \
  --window-size=1280,900 \
  --dump-dom "file://$PWD/tests/fixtures/network_labels_harness.html" \
  | grep -o 'data-verdict="[a-z]*"'

# phone container: append ?phone=1
chromium --headless=new --disable-gpu --no-sandbox \
  --window-size=412,900 \
  --dump-dom "file://$PWD/tests/fixtures/network_labels_harness.html?phone=1" \
  | grep -o 'data-verdict="[a-z]*"'
```

## What this does not cover

This is the shared renderer and stylesheet, not the cockpit shell. The parent
still needs to run the real page with the same shape (two machines, 14 agents
on one) at both widths to confirm the cockpit's own overlays do not cover the
label layer.
