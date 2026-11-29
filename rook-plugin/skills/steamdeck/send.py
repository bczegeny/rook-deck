#!/usr/bin/env python3
"""Sends one approved chat reply into World of Warcraft on the Steam Deck, through Rook: relay.py surface note.

    send.py --relay RELAY whisper NAME TEXT   the reply, as a whisper to NAME
    send.py --relay RELAY party TEXT          the reply, to party chat
    send.py --check ...                       prints the note it would send, and sends nothing

It builds one note, rook-chat:{"kind": ..., "to": ..., "text": ...}, that Rook hands to the Deck's surface. The
Deck writes it into the WoWFriend note slots, and the add-on's chat API sends the reply in the player's name: no
keystrokes, so nothing is typed into the game, and during dungeon encounters, keystone runs and PvP matches the
add-on holds the reply up to 2 minutes and sends it when the game takes input again.

RELAY is Rook's own relay.py. The skill names it as ${CLAUDE_PLUGIN_ROOT}/../desktop/relay.py, which Rook fills in
with its live checkout when it renders a plugin's skills, so this plugin needs no path to Rook of its own and no
token: Rook sends the note through the surface of the device whose turn is running (or where the game was last
seen), with the token the Deck registered.

It refuses the same note again within REPEAT_SECONDS. It reads Rook's one JSON line answer. It prints one line:
"sent: ...", "not sent: ...", or "would send: ...". Exit status 0 means sent (or checked), 1 not sent, 2 bad input.
Standard library only."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

# The game's chat API counts bytes: a reply is 1 to 255 bytes, and Rook's note takes 300 characters at most.
MAX_BYTES, MAX_NOTE = 255, 300
REPEAT_SECONDS, TIMEOUT = 60, 15
SENT = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "rook-steamdeck-sent.json"


def note_of(args):
    """(the rook-chat: note, None), or (None, why) when the arguments are wrong. The checks are the add-on's: the
    text is 1 to 255 bytes, one line, no control characters, no '|'; the whisper's name is 2 to 48 bytes with no
    spaces; the whole note stays within Rook's 300-character note limit."""
    if not args or args[0] not in ("whisper", "party"):
        return None, "the first word must be whisper or party"
    kind, rest = args[0], args[1:]
    if kind == "whisper":
        if len(rest) != 2:
            return None, "whisper takes a name and the text"
        name, text = rest
        if not 2 <= len(name.encode()) <= 48:
            return None, "the name is 2 to 48 bytes"
        if " " in name or "|" in name or "_" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
            return None, "the name is letters, digits and '-': no spaces, no '|' and no control characters"
        to = name
    else:
        if len(rest) != 1:
            return None, "party takes only the text"
        text, to = rest[0], None
    if not text:
        return None, "the text is empty"
    if len(text.encode()) > MAX_BYTES:
        return None, f"the text is {len(text.encode())} bytes; the game takes {MAX_BYTES} at most"
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        return None, "the text is one line: no control characters"
    if "|" in text:
        return None, "the text may not contain a '|', the game reads it as a colour or link code"
    note = "rook-chat:" + json.dumps({"kind": kind, "to": to, "text": text}, separators=(",", ":"))
    if len(note) > MAX_NOTE:
        return None, f"the note is {len(note)} characters; Rook's note takes {MAX_NOTE} at most"
    return note, None


def surface_note(relay, note):
    """Rook's answer to relay.py surface note TEXT: {"ok", "status", "device", "error"}. Raises OSError when Rook
    did not answer in time. A relay that prints no JSON is read by its exit status."""
    done = subprocess.run([sys.executable, relay, "surface", "note", note], capture_output=True, text=True,
                          timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    out = done.stdout.strip()
    for text in (out, out.splitlines()[-1] if out else ""):
        try:
            answer = json.loads(text)
        except ValueError:
            continue
        if isinstance(answer, dict):
            return answer
    said = (out or done.stderr.strip()).splitlines()
    return {"ok": done.returncode == 0, "status": None, "device": None,
            "error": None if done.returncode == 0 else (said[-1] if said else f"relay.py exited {done.returncode}")}


def recent(note):
    """Seconds since this same note was sent, or None."""
    try:
        sent = json.loads(SENT.read_text())
        key = hashlib.sha256(note.encode()).hexdigest()
        return time.time() - sent["at"] if sent.get("line") == key else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def remember(note):
    try:
        SENT.write_text(json.dumps({"line": hashlib.sha256(note.encode()).hexdigest(), "at": time.time()}))
        SENT.chmod(0o600)
    except OSError:
        pass  # Only the repeat guard is lost.


def main(argv):
    relay = None
    check = argv[:1] == ["--check"]
    if check:
        argv = argv[1:]
    if argv[:1] == ["--relay"]:
        if len(argv) < 2:
            print("not sent: --relay needs the path to Rook's relay.py.")
            return 2
        relay, argv = argv[1], argv[2:]
    note, why = note_of(argv)
    if not note:
        print(f"not sent: {why}.")
        return 2
    if check:
        print(f"would send: {note}")
        return 0
    if not relay or Path(relay).name != "relay.py" or not Path(relay).is_file():
        print("not sent: Rook's relay.py was not given, or is not there. Is Rook installed on this computer?")
        return 2
    ago = recent(note)
    if ago is not None and ago < REPEAT_SECONDS:
        print(f"not sent: the same note went {ago:.0f} s ago.")
        return 1
    try:
        answer = surface_note(relay, note)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"not sent: Rook or the Deck did not answer ({error}). Check the chat before trying again.")
        return 1
    if answer.get("ok") is True:
        remember(note)
        print(f"sent: {note}")
        return 0
    status = answer.get("status")
    words = {400: "the Deck refused the note", 401: "Rook's token for the Deck is wrong; pair the Deck again",
             404: "WoWFriend is not installed on the Deck", 503: "the game's note slots are not on the Deck"}
    reason = words.get(status) or answer.get("error") or (f"the Deck answered {status}" if status else "no reason given")
    print(f"not sent: {str(reason).rstrip('.')}.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
