"""Shared test helpers: the package on sys.path, Rook's phone stand-in, a small Ogg file, and waiting on a condition.

Some tests run against parts of a Rook checkout (https://github.com/topmass/rook): its phone stand-in
(phone/standin.py), its phone server (desktop/server.py) and its plugin loader (desktop/plugin_loader.py). They find
it at $ROOK_SRC, by default ~/src/rook, and skip when it is not there.

Nothing here plays a sound, opens a microphone or touches a real controller, and nothing reaches beyond 127.0.0.1.
"""

import asyncio
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py_modules"))
ROOK = Path(os.path.expanduser(os.environ.get("ROOK_SRC") or "~/src/rook"))
STANDIN = ROOK / "phone" / "standin.py"

log = logging.getLogger("rook-deck-tests")
log.addHandler(logging.NullHandler())
logging.getLogger("asyncio").setLevel(logging.ERROR)  # IsolatedAsyncioTestCase's debug mode reports slow steps.


def load_standin():
    """phone/standin.py from Rook's checkout, imported as a module so a test can drive its fake. Without a checkout
    the test (or, called at import, the whole module) is skipped."""
    if not STANDIN.is_file():
        raise unittest.SkipTest(f"Rook's phone stand-in is not at {STANDIN}; set ROOK_SRC to a Rook checkout")
    spec = importlib.util.spec_from_file_location("rook_standin", STANDIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def has(program: str) -> bool:
    return shutil.which(program) is not None


def make_ogg(seconds: float = 1.0) -> bytes:
    """A short Ogg/Opus tone made with ffmpeg (or GStreamer when ffmpeg is missing)."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "tone.ogg")
        if has("ffmpeg"):
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                            "-ac", "1", "-c:a", "libopus", "-b:a", "32k", path], check=True)
        else:
            subprocess.run(["gst-launch-1.0", "-q", "audiotestsrc", f"num-buffers={int(seconds * 100)}",
                            "samplesperbuffer=480", "!", "audioconvert", "!", "opusenc", "!", "oggmux", "!",
                            "filesink", f"location={path}"], check=True)
        return Path(path).read_bytes()


async def until(condition, timeout: float = 8.0, step: float = 0.02, what: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        await asyncio.sleep(step)
    raise AssertionError(f"timed out waiting for {what}")


class Events:
    """Collects what the backend would send the frontend with decky.emit."""

    def __init__(self):
        self.items = []

    def __call__(self, *args):
        event = args[-1]
        self.items.append(event)

    def of(self, kind):
        return [e for e in self.items if e.get("type") == kind]


class FakeRecorder:
    """Stands in for the microphone: start/stop hand back a fixed recording."""

    def __init__(self, data: bytes, seconds: float = 1.2, content_type: str = "audio/ogg"):
        self.data, self.seconds, self.content_type = data, seconds, content_type
        self.recording = False
        self.starts = 0

    async def start(self):
        self.recording = True
        self.starts += 1

    async def stop(self):
        from rook_deck.audio import Recording
        if not self.recording:
            return None
        self.recording = False
        return Recording(self.data, self.content_type, self.seconds)

    async def cancel(self):
        self.recording = False


class FakePlayer:
    """Stands in for the speaker: keeps every clip it was given, and plays each for a short while."""

    def __init__(self, seconds: float = 0.05):
        self.seconds = seconds
        self.clips = []
        self.stopped = False
        self._stop = asyncio.Event()

    async def play(self, data, content_type):
        self.stopped = False
        self._stop = asyncio.Event()
        self.clips.append((content_type, data))
        try:
            await asyncio.wait_for(self._stop.wait(), self.seconds)
            return False
        except asyncio.TimeoutError:
            return True

    async def stop(self):
        self.stopped = True
        self._stop.set()


SURFACE_ABILITIES = {"window", "capture", "type", "note"}


def serve_surfaces(standin, protocol=4, refuse=False, fail_first=0):
    """Rook's phone stand-in with protocol 4's surface registration in front of it (docs/thin-clients.md, "Offering a
    surface"), so the tests do not depend on which protocol phone/standin.py itself speaks.

    POST /command kind:"surface" is checked as Rook checks it and recorded in fake.surfaces; every other request goes
    on to the stand-in. protocol is the snapshot's protocol field (None leaves it out, as versions 1 to 3 do); refuse
    answers 400 as a Rook that does not know the command; fail_first answers that many 503s first.
    Returns (server, fake)."""
    import http.server
    import io
    import json
    import threading
    from urllib.parse import urlsplit

    fake = standin.Fake("empty")
    fake.surfaces = []  # Every surface command received, retries included.
    fake.surface_fail = fail_first
    plain = fake.snapshot

    def snapshot():
        found = plain()
        found.pop("protocol", None)
        if protocol is not None:
            found["protocol"] = protocol
        return found
    fake.snapshot = snapshot

    class Handler(standin.Handler):
        def do_POST(self):
            if urlsplit(self.path).path == "/command":
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    data = json.loads(raw)
                except ValueError:
                    data = None
                if isinstance(data, dict) and data.get("kind") == "surface":
                    return self.surface(data)
                self.rfile = io.BytesIO(raw)
            return super().do_POST()

        def surface(self, data):
            if self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
                return self.error(403, "This request came from another site.")
            if not self.token():
                return self.error(401, "This device is not paired.")
            fake.surfaces.append(data)
            if refuse:
                return self.error(400, "Rook does not know that command.")
            if fake.surface_fail > 0:
                fake.surface_fail -= 1
                return self.error(503, "Rook is busy.")
            port, token, abilities = data.get("port"), data.get("token"), data.get("abilities", [])
            if not isinstance(data.get("id"), str) or not data["id"]:
                return self.error(400, "A command needs its id.")
            if port is not None:
                if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
                    return self.error(400, "The surface's port is a number from 1 to 65535.")
                if not isinstance(token, str) or not 32 <= len(token) <= 128:
                    return self.error(400, "The surface's token is 32 to 128 characters.")
                if not isinstance(abilities, list) or not set(abilities) <= SURFACE_ABILITIES:
                    return self.error(400, "Rook does not know one of those abilities.")
            return self.reply(200, {"ok": True})

    handler = type("SurfaceHandler", (Handler,), {"fake": fake})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, fake
