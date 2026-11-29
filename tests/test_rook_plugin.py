"""The Rook plugin in rook-plugin/: its manifest as Rook's plugin loader reads it, and the steamdeck skill's send
helper, which types through `relay.py surface type` (here a fake relay.py that records its calls)."""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402

PLUGIN = support.ROOT / "rook-plugin"
SKILL = PLUGIN / "skills" / "steamdeck"
SEND = SKILL / "send.py"
LOADER = support.ROOK / "desktop" / "plugin_loader.py"

FAKE_RELAY = textwrap.dedent('''\
    import json, os, sys
    folder = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(folder, "calls.jsonl"), "a") as log:
        log.write(json.dumps(sys.argv[1:]) + "\\n")
    answers = json.load(open(os.path.join(folder, "answers.json")))
    answer = answers.pop(0) if len(answers) > 1 else answers[0]
    json.dump(answers, open(os.path.join(folder, "answers.json"), "w"))
    if "text" not in answer:
        print(json.dumps(answer))
        sys.exit(0 if answer.get("ok") else 1)
    print(answer["text"])
    sys.exit(answer["exit"])
''')


class Manifest(unittest.TestCase):
    def test_plain_shape(self):
        data = json.loads((PLUGIN / "plugin.json").read_text())
        self.assertEqual(set(data), {"name", "version", "description", "activation", "skills"})
        self.assertEqual(data["activation"], "opt-in")
        self.assertEqual(data["skills"], ["skills"])
        self.assertTrue((SKILL / "SKILL.md").read_text().startswith("---\nname: steamdeck\n"))

    @unittest.skipUnless(LOADER.is_file(), "Rook's desktop/plugin_loader.py is not checked out (set ROOK_SRC)")
    def test_rooks_loader_takes_it(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("rook_plugin_loader", LOADER)
        loader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loader)
        self.assertLessEqual(set(json.loads((PLUGIN / "plugin.json").read_text())), loader.FIELDS)
        with tempfile.TemporaryDirectory() as folder:
            # Installed as a user plugin is: a real folder named after the plugin's id.
            target = Path(folder) / "steamdeck"
            subprocess.run(["cp", "-R", str(PLUGIN), str(target)], check=True)
            notes = []
            manifest = loader._manifest("steamdeck", target, "user", notes)
        self.assertEqual(notes, [])
        self.assertEqual((manifest["name"], manifest["activation"], manifest["skill_names"]),
                         ("Steam Deck", "opt-in", ["steamdeck"]))

    def test_skill_reaches_relay_through_rooks_rendering(self):
        """No token and no URL: the skill names Rook's relay.py by the path Rook fills in when it renders a
        plugin's skills, and the helper only through that one command form."""
        text = (SKILL / "SKILL.md").read_text()
        self.assertIn("send.py --relay ${CLAUDE_PLUGIN_ROOT}/../desktop/relay.py", text)
        for gone in ("ROOK_DECK", "TOKEN", "wow_focused"):
            self.assertNotIn(gone, text + SEND.read_text())


class SendHelper(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.dir = Path(self.folder.name)
        self.relay = self.dir / "rook" / "desktop" / "relay.py"
        self.relay.parent.mkdir(parents=True)
        self.relay.write_text(FAKE_RELAY)
        self.answer({"ok": True, "status": 200, "device": "Steam Deck", "error": None})

    def tearDown(self):
        self.folder.cleanup()

    def answer(self, *answers):
        (self.relay.parent / "answers.json").write_text(json.dumps(list(answers)))

    def calls(self):
        path = self.relay.parent / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def send(self, *args, relay=True):
        argv = [sys.executable, str(SEND), *(("--relay", str(self.relay)) if relay else ()), *args]
        env = {**os.environ, "XDG_RUNTIME_DIR": str(self.dir)}
        done = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=30)
        return done.returncode, done.stdout.strip()

    def test_sends_through_relay_surface_type(self):
        self.assertEqual(self.send("reply", "on my way"), (0, "sent: /r on my way"))
        self.assertEqual(self.send("whisper", "Thrall-Forever", "sure, 2 min"), (0, "sent: /w Thrall-Forever sure, 2 min"))
        self.assertEqual(self.send("party", "pulling   in 5"), (0, "sent: /p pulling in 5"))
        self.assertEqual(self.calls(), [["surface", "type", "/r on my way"], ["surface", "type",
                                        "/w Thrall-Forever sure, 2 min"], ["surface", "type", "/p pulling in 5"]])

    def test_checks_before_anything_is_sent(self):
        for args, why in ((("reply", "/dance"), "must not start with /"), (("reply", "café"), "cannot type"),
                          (("reply", "x" * 253), "over 255"), (("say", "hi"), "reply, whisper, or party"),
                          (("whisper", "Bob Smith", "hi"), "cannot be typed"), (("reply", "  "), "empty")):
            code, out = self.send(*args)
            self.assertEqual(code, 2, args)
            self.assertIn(why, out, args)
        self.assertEqual(self.send("reply", "x" * 252)[0], 0, "255 characters with /r is the most")
        self.assertEqual(len(self.calls()), 1)

    def test_check_sends_nothing(self):
        self.assertEqual(self.send("--check", "reply", "on my way", relay=False), (0, "would send: /r on my way"))
        self.assertEqual(self.calls(), [])

    def test_needs_rooks_relay(self):
        code, out = self.send("reply", "hi", relay=False)
        self.assertEqual(code, 2)
        self.assertIn("relay.py", out)
        self.assertEqual(self.calls(), [])

    def test_refuses_the_same_line_within_a_minute(self):
        self.assertEqual(self.send("reply", "on my way")[0], 0)
        code, out = self.send("reply", "on my way")
        self.assertEqual(code, 1)
        self.assertIn("the same line went", out)
        self.assertEqual(self.send("reply", "on my way now")[0], 0, "another line goes")
        self.assertEqual(len(self.calls()), 2)

    def test_busy_deck_is_tried_once_more(self):
        self.answer({"ok": False, "status": 409, "device": "Steam Deck", "error": "busy"},
                    {"ok": True, "status": 200, "device": "Steam Deck", "error": None})
        self.assertEqual(self.send("party", "ok"), (0, "sent: /p ok"))
        self.assertEqual(len(self.calls()), 2)
        self.answer({"ok": False, "status": 409, "device": "Steam Deck", "error": "busy"})
        code, out = self.send("party", "still busy")
        self.assertEqual((code, out), (1, "not sent: the Deck was still typing an earlier line, twice."))

    def test_failures_are_said_and_not_retried(self):
        self.answer({"ok": False, "status": None, "device": None, "error": "No device with a surface is in use."})
        self.assertEqual(self.send("reply", "hi"), (1, "not sent: No device with a surface is in use."))
        self.answer({"text": "relay.py: unknown command surface", "exit": 2})
        self.assertEqual(self.send("reply", "hi again"), (1, "not sent: relay.py: unknown command surface."))
        self.assertEqual(len(self.calls()), 2)
        code, out = self.send("reply", "hi")
        self.assertEqual(code, 1, "a failed line is not remembered as sent, but goes only when run again")


if __name__ == "__main__":
    unittest.main()
