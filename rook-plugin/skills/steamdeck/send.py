#!/usr/bin/env python3
"""Types one approved chat line into World of Warcraft on the Steam Deck, through Rook: relay.py surface type.

    send.py --relay RELAY reply TEXT          /r TEXT, to the last person who whispered the player
    send.py --relay RELAY whisper NAME TEXT   /w NAME TEXT
    send.py --relay RELAY party TEXT          /p TEXT
    send.py --check ...                       prints the line it would type, and sends nothing

RELAY is Rook's own relay.py. The skill names it as ${CLAUDE_PLUGIN_ROOT}/../desktop/relay.py, which Rook fills in
with its live checkout when it renders a plugin's skills, so this plugin needs no path to Rook of its own and no
token: Rook types through the surface of the device whose turn is running (or where the game was last seen), with
the token the Deck registered.

It retries once after a 409 (the Deck is still typing an earlier line) and never retries anything else, because a
line that timed out may already be typed. It refuses the same line again within REPEAT_SECONDS. It prints one line:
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

# The Deck types at most this many characters, each printable ASCII: a uinput keyboard has no keys for other
# letters, and the game's chat box holds 255.
MAX_CHARS = 255
CHANNELS = {"reply": "/r", "whisper": "/w", "party": "/p"}
REPEAT_SECONDS, RETRY_WAIT, TIMEOUT = 60, 2, 15
SENT = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "rook-steamdeck-sent.json"


def printable(text):
    return all(" " <= c <= "~" for c in text)


def line_of(args):
    """(the line to type, None), or (None, why) when the arguments are wrong."""
    if not args or args[0] not in CHANNELS:
        return None, "the first word must be reply, whisper, or party"
    channel, rest = args[0], args[1:]
    if channel == "whisper":
        if len(rest) != 2:
            return None, "whisper takes a name and the text"
        name, text = rest
        if not name or not printable(name) or " " in name or name.startswith("/"):
            return None, (f"the name {name!r} cannot be typed on the Deck's keyboard; "
                          "use reply if this is the last person who whispered")
        prefix = f"/w {name} "
    else:
        if len(rest) != 1:
            return None, f"{channel} takes only the text"
        text, prefix = rest[0], CHANNELS[channel] + " "
    text = " ".join(text.split())
    if not text:
        return None, "the text is empty"
    if text.startswith("/"):
        return None, "the text must not start with /"
    if not printable(text):
        bad = "".join(sorted({c for c in text if not " " <= c <= "~"}))
        return None, f"the Deck's keyboard cannot type {bad!r}; use plain ASCII"
    line = prefix + text
    if len(line) > MAX_CHARS:
        return None, f"the line is {len(line)} characters, over {MAX_CHARS}"
    return line, None


def surface_type(relay, line):
    """Rook's answer to relay.py surface type LINE: {"ok", "status", "device", "error"}. Raises OSError when Rook
    did not answer in time. A relay that prints no JSON is read by its exit status."""
    done = subprocess.run([sys.executable, relay, "surface", "type", line], capture_output=True, text=True,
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


def recent(line):
    """Seconds since this same line was sent, or None."""
    try:
        sent = json.loads(SENT.read_text())
        key = hashlib.sha256(line.encode()).hexdigest()
        return time.time() - sent["at"] if sent.get("line") == key else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def remember(line):
    try:
        SENT.write_text(json.dumps({"line": hashlib.sha256(line.encode()).hexdigest(), "at": time.time()}))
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
    line, why = line_of(argv)
    if not line:
        print(f"not sent: {why}.")
        return 2
    if check:
        print(f"would send: {line}")
        return 0
    if not relay or Path(relay).name != "relay.py" or not Path(relay).is_file():
        print("not sent: Rook's relay.py was not given, or is not there. Is Rook installed on this computer?")
        return 2
    ago = recent(line)
    if ago is not None and ago < REPEAT_SECONDS:
        print(f"not sent: the same line went {ago:.0f} s ago.")
        return 1
    try:
        answer = surface_type(relay, line)
        if answer.get("status") == 409:
            time.sleep(RETRY_WAIT)
            answer = surface_type(relay, line)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"not sent: Rook or the Deck did not answer ({error}). It may have typed part of it, so check before "
              "trying again.")
        return 1
    status = answer.get("status")
    if answer.get("ok") is True:
        remember(line)
        print(f"sent: {line}")
        return 0
    words = {400: "the Deck refused the line", 401: "Rook's token for the Deck is wrong; pair the Deck again",
             409: "the Deck was still typing an earlier line, twice"}
    reason = words.get(status) or answer.get("error") or (f"the Deck answered {status}" if status else "no reason given")
    print(f"not sent: {str(reason).rstrip('.')}.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
