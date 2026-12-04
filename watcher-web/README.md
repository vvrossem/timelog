# aw-watcher-web with call tabs

timelog counts a call while its tab sits behind another window, even when no sound reaches it (you
speak, the others listen). The official
[aw-watcher-web](https://github.com/ActivityWatch/aw-watcher-web) only reports the tab in front, so
the patch here adds a second bucket next to `web.tab.current`:

| Bucket | What it holds |
|---|---|
| `web.tab.call` | the tabs of a Google Meet room, the Zoom web client or a Microsoft Teams meeting (join links, `?meetingjoin=true`, pre-join) that are open, in front or not, with or without sound |

The active-tab bucket and the permissions are unchanged. Without the patch timelog still works; it
just counts calls only while their tab is in front.

The patch is made on upstream commit `88ec6ea` (0.6.1). It is MPL-2.0, like the extension.

## Build and load (Chrome, Chromium, Edge)

```sh
git clone https://github.com/ActivityWatch/aw-watcher-web.git
cd aw-watcher-web
git checkout 88ec6ea
git am /path/to/timelog/watcher-web/*.patch
npm ci
VITE_TARGET_BROWSER=chrome npx vite build
```

Then open `chrome://extensions`, turn on Developer mode, **Load unpacked** and pick the `build`
folder. If the Web Store version is installed, turn it off so two watchers don't send the same tab.
Keep the `build` folder where it is: Chrome reads it from there, and reloads it from the extensions
page after a rebuild.

Check it works: `curl -s localhost:5600/api/0/buckets/ | grep -o 'aw-watcher-web-[a-z]*-call'`
prints a bucket once a Meet, Zoom or Teams meeting tab has been open.

## Tests

```sh
node --test tests/*.test.ts tests/*.test.mjs
npx tsc --noEmit
```

## Known limits

- A call tab left open after the call counts until it is closed; a waiting room counts too.
- A Teams call started from a chat has no meeting link, so it isn't seen. Neither are other call
  sites (Jitsi, Whereby, Slack huddles): add their address to `CALL_URL` in `heartbeat.ts`.
- Firefox and Safari: not tried.
