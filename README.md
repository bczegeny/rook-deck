# Rook on the Steam Deck

A [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin that makes a Steam Deck a thin client for
[Rook](https://github.com/topmass/rook), the voice assistant that runs on your PC. Rook's brain, memory, voice and
agent stay on the PC; the Deck pairs with Rook the way Rook's phone app does and gives push-to-talk, spoken answers,
Rook's presence and text over the game, and Rook a look at what is on the Deck's screen.

It speaks Rook's thin-client protocol, version 4, as Rook's
[docs/thin-clients.md](https://github.com/topmass/rook/blob/main/docs/thin-clients.md) describes it: pairing and the
event stream, typed and spoken requests, speech, and a **surface**, a small HTTP API on the Deck (port 47330) that
Rook may call while a turn from the Deck runs. With it, a request from the Deck carries the Deck's focused window as
its picture, the way a request at the desk carries the desk's.

## Install

1. **On the Deck**: build the zip (below) or take a release's `rook-deck.zip`, and install it with Decky's
   *Install plugin from ZIP* (Decky settings > Developer).
2. **On the PC**: Rook must listen on the home network so the Deck can reach it: set `ROOK_PHONE_LISTEN` to the PC's
   LAN address (or `0.0.0.0`), as Rook's thin-client docs say, and restart Rook.
3. **Pair**: in the Deck's Quick Access menu, open Rook, enter Rook's address (`http://<the PC's address>:47326`) and a
   pairing code: ask Rook to pair a device, or run `relay.py device pair` on the PC.
4. **Optional, for chat replies typed into a game**: copy this repository's `rook-plugin/` folder to the PC as
   `~/.config/rook/plugins/steamdeck/`, turn it on with `relay.py plugin enable steamdeck` (Rook keeps a plugin you
   add off until you turn it on), and restart Rook. It adds Rook's `steamdeck` skill.

There is no token to copy. Once paired, the Deck registers its surface with Rook every time it connects (its port,
a secret token it made, and its abilities: `window`, `capture`, `note`; `type` too, if the `allow_typing` setting
is on), and takes it back when you unpair.
The panel's *Surface* line says whether Rook took it. A Rook older than protocol 4 still works for talking and
typing; the line then says that this Rook doesn't support surfaces yet.

### World of Warcraft (optional)

The Deck works with any game. Its WoW extras need two more things: the **WoWFriend** add-on installed in the WoW on
the Deck (for notes from Rook into the game, and the data strip Rook reads), and Rook's private **`--wow` mode** on the
PC. Without them the `note` ability answers 404 (no WoWFriend) or 503 (no note slots) and nothing else changes; the
panel shows the AddOns folder it found and whether WoWFriend is there.

Chat replies approved by the player go out the same way: the `note` ability takes a `rook-chat:` note and the
WoWFriend add-on's **chat API** sends it as a whisper or party line in the player's name, with no simulated
keystrokes, so nothing is ever typed into the game. That makes the `/type` route unnecessary, and it is **off by
default** (the surface offers no `type` ability, and `POST /type` answers 404); the `allow_typing` setting turns it
back on if you want it.

The add-on must be current: chat replies need its newer **Channel.lua**, which reads the note's `chat` field and
sends it through the game's chat API (holding it up to 2 minutes during dungeon encounters, keystone runs and PvP
matches). Update the add-on from Rook's checkout (its `wow/addon/WoWFriend` folder) into the game's AddOns folder,
then restart WoW fully, so the game finds the new files.

## Parts

- **Backend** (`main.py`, `py_modules/rook_deck/`): pairs with Rook's phone server, records and sends speech, plays
  answers, reads the talk chord from the controller, registers and serves the surface API (`0.0.0.0:47330`) and the
  overlay feed (`127.0.0.1:47331`), and starts the overlay process. Python standard library only, for Decky's
  Python 3.11.
- **Frontend** (`src/`): the Quick Access panel and the toasts.
- **Overlay** (`overlay/`): a transparent, click-through window over the game (gamescope's external overlay) that
  draws Rook's gold dust and the answer. See `overlay/README.md`.
- **Rook plugin** (`rook-plugin/`): installed on the PC, not the Deck. Its `steamdeck` skill drafts a chat reply,
  reads it aloud, and only after the player's yes sends it through Rook (`relay.py surface note`) as a note the
  WoWFriend add-on's chat API sends into the game on the Deck, with no keystrokes. It runs no code inside Rook.

## The surface API

Every route but `/health` needs `Authorization: Bearer <the token the Deck registered>`; a wrong token gets a plain 401.

| route | answer |
|-------|--------|
| `GET /window` | `{"app", "title", "width", "height"}`: the focused app's process name (such as `Wow.exe`), its window title, and gamescope's output size |
| `GET /capture?x=&y=&w=&h=&scale=&kind=jpeg\|png` | that region of the screen (png is exact pixels; `ppm` is still accepted); 503 with no frame |
| `POST /type {"text", "approved": true}` | off by default: 404 until the `allow_typing` setting is on; then types Enter, the line, Enter (printable ASCII, at most 255); 400, or 409 while still typing |
| `POST /note {"text"}` | a note into WoWFriend; 404 without the add-on, 503 without its note slots. Text starting with `rook-chat:` is a chat reply: the add-on's chat API sends it in game (`{"ok": true, "chat": true}`) |

## The Quick Access panel

Every control is a `@decky/ui` one, so the D-pad and A reach it; text fields open the Deck keyboard.

- **Status**: a small gold-dust presence (a 2D canvas after Rook's desktop dust: loop at rest, halo listening, lattice
  thinking, globe speaking, open ring waiting), Rook's state, the server and connection, overlay problems, errors.
- **Pairing** (when not paired): Rook's address (the phone server URL) and the 6-character code → `pair(url, code)`.
- **Talk**: *Hold to talk* (hold A on it, or a finger: `talk_start()` on press, `talk_stop()` on release; a short tap
  latches, press again to send), *Type a request* + *Send* (`send_text`), *Stop* (`stop`).
- **Waiting card**: what Rook asks, with Allow / Decline (`answer_card(id, "allow"|"decline")`); a desk-only card
  says to answer at the PC.
- **History**, newest first: the request, its activity lines with Rook's gold line icons (from the phone app's
  sprite), the answer (A expands it), plus the live turn's activity and draft.
- **Settings**: talk hotkey (`set_hotkey`, choices from `get_status().hotkeys`), overlay position (five anchors,
  default right below the minimap: `set_overlay_position`), the surface's status (registered or not, its
  abilities, the last error), the WoW AddOns folder with its WoWFriend status and a path field (`set_addons_dir`,
  empty = search again), Unpair (with a confirmation).
- **Toasts** while the panel is shut: answers, errors, a new waiting card, chat messages.

The frontend listens to `rook_event` (`{"type": "state"|"activity"|"draft"|"answer"|"card"|"error"|"chat"|"surface",
...}`)
from plugin load, so toasts work with the panel closed, and re-reads `get_status()` / `get_history()` after changes
and every 5 s while the panel shows. Fields read leniently (see `src/api.ts`): status `paired, connected, server_url,
state, talking, hotkey, hotkey_active, hotkeys, card, draft, error, overlay{running,mode,error,others},
wow{addons_dir,wowfriend,slots}, surface{registered,supported,abilities,offered,port,listening,error}`; history items `turn|id, request|text, answer, state, at, error, activity[]`
(sorted newest first by `at`).

## Build

```sh
npx --yes pnpm@9 install
npx --yes pnpm@9 build        # rollup → dist/index.js
npx --yes pnpm@9 typecheck    # tsc --noEmit
```

`pnpm` runs through `npx` (no global install); the lockfile is pnpm 9's (`lockfileVersion: '9.0'`).

`scripts/package.sh` builds the frontend and writes `out/rook-deck.zip` for Decky.

## Tests

```sh
uv run --no-project --python 3.11 python -m unittest
```

Some tests run against parts of a Rook checkout: its phone stand-in, its phone server and its plugin loader. They
look for it at `$ROOK_SRC` (default `~/src/rook`) and skip when it is not there.

## Overlay screenshots (`overlay/screenshots/`, 1280×800, over a bright stand-in game frame)

- `page-middle-right-*.png` (the default anchor) and `page-bottom-center-*.png` – the overlay page in headless
  Chromium with WebGL (what the webengine renderer shows): listening, thinking, speaking (streaming), answer,
  waiting (with a draft), resting (nothing drawn).
- `native-middle-right-*.png`, `native-bottom-center-*.png` – the native cairo renderer's window (answer, waiting),
  read back from a nested headless gamescope and composited at its window position.
- `game-frame.png` – the stand-in frame, with a mock WoW data strip in the top-centre 1024×6 px.

All are checked to leave the strip and the middle third of the screen fully transparent.

## Verify on a real Deck

- The overlay shows over a game in Game Mode (the external-overlay compositing itself could not be seen in a nested
  headless gamescope here), and which renderer runs (`overlay.log`: webengine needs qmlscene + QtWebEngine on that
  SteamOS release; otherwise native). Its clash with the performance overlay.
- Hold-to-talk with A: whether Steam delivers `onButtonDown`/`onButtonUp` to the panel button (the tap-to-latch and
  click fallbacks cover it if not); the keyboard opening on the text fields; the hotkey from the back paddles.
- Toast look and timing; the panel's layout in the real Quick Access width.

## Licence

Rook is MIT (Copyright (c) 2026 topmass). The copied Rook files (`overlay/page/presence.js`, `forms.json`, the icons in
`src/icons.tsx`) keep that notice; see `overlay/page/LICENSE-rook.txt`. `LICENSE` is still the plugin template's
BSD-3-Clause text: put the plugin's own licence above it before publishing.
