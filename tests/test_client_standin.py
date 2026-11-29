"""The Rook client against Rook's own phone stand-in (phone/standin.py), over plain http on 127.0.0.1: pairing, a
typed request, a recording upload, speech, the stream's reconnect and replay, stop, cards, and losing the pairing.

The stand-in checks the phone app's rules as Rook's server does: the cookie, Origin equal to http://<Host>, JSON
bodies, X-Rook-Command and the audio types.
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402

from rook_deck import httpc  # noqa: E402
from rook_deck.client import RookClient  # noqa: E402
from rook_deck.store import Store  # noqa: E402

standin = support.load_standin()


class ClientAgainstStandin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server, self.fake = standin.serve("empty", 0)
        self.fake.answer_delay = 0.4
        self.fake.tone_seconds = 0.05
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.folder = tempfile.TemporaryDirectory()
        self.store = Store(self.folder.name)
        self.events = support.Events()
        self.overlay = []
        self.player = support.FakePlayer()
        self.recorder = support.FakeRecorder(support.make_ogg(1.0))
        self.client = self.make_client()
        RookClient.RETRY_SECONDS = 0.3
        RookClient.STREAM_RETRY_SECONDS = 0.2

    def make_client(self):
        return RookClient(self.store, self.events, recorder=self.recorder, player=self.player, log=support.log,
                          on_overlay=lambda *picture: self.overlay.append(picture))

    async def asyncTearDown(self):
        await self.client.close()
        self.server.shutdown()
        self.server.server_close()
        self.folder.cleanup()

    async def pair(self):
        result = await self.client.pair(self.url, "418 207")
        self.assertTrue(result["ok"], result)
        await support.until(lambda: self.client.connected, what="the event stream")
        return result

    async def test_pairing(self):
        wrong = await self.client.pair(self.url, "000000")
        self.assertFalse(wrong["ok"])
        self.assertIn("code", wrong["error"])
        result = await self.pair()
        self.assertEqual(result["device"]["name"], "Steam Deck")
        saved = json.loads((self.store.path).read_text())
        self.assertEqual(saved["server_url"], self.url)
        self.assertTrue(saved["cookie"])
        self.assertEqual(saved["device"]["id"], "dev-phone")
        self.assertEqual(oct(self.store.path.stat().st_mode & 0o777), "0o600")
        # A restart reads the cookie back and attaches without pairing again.
        await self.client.close()
        again = self.make_client()
        self.assertTrue(again.paired)
        again.start()
        try:
            await support.until(lambda: again.connected, what="a restarted client's stream")
        finally:
            await again.close()

    async def test_bad_address(self):
        result = await self.client.pair("ftp://example", "418207")
        self.assertFalse(result["ok"])
        result = await self.client.pair("http://127.0.0.1:1", "418207")
        self.assertFalse(result["ok"])
        self.assertIn("did not answer", result["error"])

    async def test_typed_request(self):
        await self.pair()
        sent = await self.client.send_text("How is the build?")
        self.assertTrue(sent["ok"])
        exchange = await support.until(lambda: next((x for x in self.client.exchanges if x.get("answer")), None),
                                       what="the answer")
        self.assertIn("How is the build?", exchange["answer"])
        self.assertIn(sent["id"], self.fake.command_ids)
        self.assertEqual(self.fake.command_ids.count(sent["id"]), 1)
        kinds = {e["type"] for e in self.events.items}
        self.assertTrue({"activity", "draft", "answer", "state"} <= kinds, kinds)
        self.assertEqual(self.store.load_outbox(), [])
        history = self.client.history()
        self.assertEqual(history[-1]["request"], "How is the build?")
        self.assertTrue(history[-1]["answer"])
        # The overlay saw Rook think and then rest with the answer's words.
        states = [picture[0] for picture in self.overlay]
        self.assertIn("thinking", states)
        self.assertEqual(self.overlay[-1][0], "resting")
        self.assertIn("You asked", self.overlay[-1][1])

    async def test_outbox_waits_for_rook(self):
        self.store.set(server_url="http://127.0.0.1:1", cookie="x" * 40, device={"id": "dev-phone"})
        offline = self.make_client()
        sent = await offline.send_text("Queued while away")
        self.assertTrue(sent["queued"])
        self.assertEqual([m["text"] for m in self.store.load_outbox()], ["Queued while away"])
        await offline.close()
        # Pairing for real later sends what waited, once.
        self.client = self.make_client()
        await self.pair()
        await support.until(lambda: sent["id"] in self.fake.command_ids, what="the queued request")
        await support.until(lambda: not self.store.load_outbox(), what="an empty outbox")

    async def test_spoken_request_and_speech(self):
        await self.pair()
        started = await self.client.talk_start()
        self.assertTrue(started["ok"])
        self.assertEqual(self.client.mood(), "listening")
        result = await self.client.talk_stop()
        self.assertTrue(result["sent"], result)
        await support.until(lambda: self.fake.audio_uploads, what="the upload")
        command, content_type, size = self.fake.audio_uploads[0]
        self.assertEqual((command, content_type, size), (result["id"], "audio/ogg", len(self.recorder.data)))
        await support.until(lambda: len(self.player.clips) == 3, timeout=10, what="three pieces of speech")
        self.assertTrue(all(kind == "audio/wav" and data.startswith(b"RIFF") for kind, data in self.player.clips))
        exchange = next(x for x in self.client.exchanges if x.get("turn"))
        self.assertEqual(exchange["text"], standin.HEARD)
        await support.until(lambda: not self.client.voice.playing, what="speech to end")

    async def test_upload_retries_after_a_lost_answer(self):
        await self.pair()
        self.fake.test({"do": "set", "drop_next_audio": True})
        await self.client.talk_start()
        await self.client.talk_stop()
        await support.until(lambda: len(self.fake.audio_uploads) >= 2, what="the retry")
        ids = {upload[0] for upload in self.fake.audio_uploads}
        self.assertEqual(len(ids), 1, "a retry reuses the recording's command id")
        await support.until(lambda: self.client.voice.pending is None, what="the upload to be taken")

    async def test_too_short_is_not_sent(self):
        await self.pair()
        self.recorder.seconds = 0.2
        await self.client.talk_start()
        result = await self.client.talk_stop()
        self.assertFalse(result["ok"])
        self.assertEqual(self.fake.audio_uploads, [])
        self.assertTrue(self.events.of("error"))

    async def test_stream_reconnects_and_replays_once(self):
        await self.pair()
        starts = self.client.stream_starts
        cursor = self.client.last_id
        self.assertGreater(cursor, 0, "the snapshot's cursor")
        self.fake.test({"do": "cut_streams"})
        seq = self.fake.emit("request", {"turn": "t-900", "state": "accepted", "text": "while away"})
        await support.until(lambda: self.client.stream_starts > starts, what="the reconnect")
        await support.until(lambda: self.client.find("t-900"), what="the replayed event")
        self.assertEqual(self.fake.stream_starts[-1], cursor, "the reconnect resumes from the last id applied")
        self.assertGreaterEqual(self.client.last_id, seq)
        # The stand-in sends a stored event again under its old id: it applies once.
        before = len([x for x in self.client.exchanges if x.get("turn") == "t-900"])
        self.fake.test({"do": "emit", "kind": "request", "seq": seq,
                        "data": {"turn": "t-900", "state": "closed", "answer": "late"}})
        await asyncio.sleep(0.3)
        x = self.client.find("t-900")
        self.assertEqual(x["state"], "accepted", "an event under an id already applied is skipped")
        self.assertEqual(before, 1)

    async def test_refused_stream_backs_off_and_recovers(self):
        RookClient.BACKOFF_START = 0.1
        try:
            await self.pair()
            self.fake.test({"do": "set", "refuse_streams": True})
            self.fake.test({"do": "cut_streams"})
            await support.until(lambda: not self.client.connected, what="the drop")
            await asyncio.sleep(0.4)
            self.fake.test({"do": "set", "refuse_streams": False})
            await support.until(lambda: self.client.connected, what="the recovery")
        finally:
            RookClient.BACKOFF_START = 1.0

    async def test_snapshot_event_reads_everything_again(self):
        await self.pair()
        self.fake.test({"do": "emit", "kind": "request", "live": False,
                        "data": {"turn": "t-950", "state": "accepted", "text": "x"}})
        starts = self.client.stream_starts
        self.fake.test({"do": "emit", "kind": "snapshot", "data": {}})
        await support.until(lambda: self.client.stream_starts > starts, what="the re-attach")

    async def test_stop_ends_the_running_turn(self):
        await self.pair()
        self.fake.test({"do": "set", "hold": True})
        await self.client.send_text("Hold this one")
        await support.until(lambda: self.client.running_turn(), what="a running turn")
        await support.until(lambda: len(self.client.activity.get(self.client.running_turn(), [])) >= 4,
                            what="the held turn's steps")
        result = await self.client.stop()
        self.assertTrue(result["ok"] and result["stopped_turn"], result)
        self.assertEqual(self.fake.stop_commands[0]["kind"], "stop")
        await support.until(lambda: any(x.get("state") == "interrupted" for x in self.client.exchanges),
                            what="the interrupted turn")

    async def test_card_answer(self):
        await self.pair()
        await self.client.send_text("open a card please")
        card = await support.until(lambda: self.client.card, what="the card")
        self.assertEqual(self.client.mood(), "waiting")
        result = await self.client.answer_card(card["id"], "allow")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.fake.card_answers[0]["allow"], True)
        self.assertEqual(self.fake.card_answers[0]["card"], card["id"])
        stale = await self.client.answer_card(card["id"], "decline")
        self.assertTrue(stale.get("stale"))
        refused = await self.client.answer_card(card["id"], "Option B")
        self.assertFalse(refused["ok"])

    async def test_lost_pairing(self):
        await self.pair()
        self.fake.tokens.clear()
        await self.client.send_text("anyone there?")
        await support.until(lambda: not self.client.paired, what="the unpairing")
        self.assertIsNone(json.loads(self.store.path.read_text())["cookie"])
        self.assertTrue(any(e.get("paired") is False for e in self.events.of("state")))

    async def test_unpair(self):
        await self.pair()
        result = await self.client.unpair()
        self.assertTrue(result["ok"])
        self.assertFalse(self.client.paired)


OFFER = {"port": 47330, "token": "s" * 43, "abilities": ["window", "capture", "type", "note"]}


class SurfaceRegistration(unittest.IsolatedAsyncioTestCase):
    """Protocol 4: the Deck offers Rook its surface after pairing and on every reconnect, and takes it back when it
    unpairs; a Rook older than protocol 4 is not asked again and again."""

    async def asyncSetUp(self):
        RookClient.RETRY_SECONDS = 0.2
        RookClient.STREAM_RETRY_SECONDS = 0.2
        self.folder = tempfile.TemporaryDirectory()
        self.store = Store(self.folder.name)
        self.events = support.Events()
        self.offer = dict(OFFER)
        self.client = RookClient(self.store, self.events, player=support.FakePlayer(), log=support.log,
                                 surface=lambda: self.offer)
        self.server = None

    def serve(self, **kwargs):
        self.server, self.fake = support.serve_surfaces(standin, **kwargs)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    async def asyncTearDown(self):
        await self.client.close()
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        self.folder.cleanup()
        RookClient.RETRY_SECONDS = 3.0
        RookClient.STREAM_RETRY_SECONDS = 1.0

    async def pair(self):
        result = await self.client.pair(self.url, "418207")
        self.assertTrue(result["ok"], result)
        await support.until(lambda: self.client.connected, what="the event stream")

    async def test_registers_after_pairing(self):
        self.serve()
        await self.pair()
        await support.until(lambda: self.client.surface["registered"], what="the registration")
        self.assertEqual(len(self.fake.surfaces), 1)
        sent = self.fake.surfaces[0]
        self.assertEqual(set(sent), {"id", "kind", "port", "token", "abilities"})
        self.assertEqual((sent["kind"], sent["port"], sent["token"], sent["abilities"]),
                         ("surface", 47330, "s" * 43, ["window", "capture", "type", "note"]))
        self.assertEqual(self.client.surface, {"registered": True, "supported": True, "port": 47330, "error": None,
                                               "abilities": ["window", "capture", "type", "note"]})
        self.assertTrue(any(e.get("surface", {}).get("registered") for e in self.events.of("surface")))
        # The surface is no request: nothing else reached the command record.
        self.assertEqual(self.fake.command_ids, [])

    async def test_registers_again_after_a_reconnect(self):
        self.serve()
        await self.pair()
        await support.until(lambda: len(self.fake.surfaces) == 1, what="the first registration")
        starts = self.client.stream_starts
        self.fake.test({"do": "cut_streams"})
        await support.until(lambda: self.client.stream_starts > starts, what="the reconnect")
        await support.until(lambda: len(self.fake.surfaces) == 2, what="the registration after the reconnect")
        first, second = self.fake.surfaces
        self.assertNotEqual(first["id"], second["id"], "each attach registers with a new command id")
        self.assertEqual({k: v for k, v in first.items() if k != "id"}, {k: v for k, v in second.items() if k != "id"})
        # A restart of the plugin attaches with the saved cookie and registers too, without pairing again.
        await self.client.close()
        self.client = RookClient(self.store, self.events, log=support.log, surface=lambda: self.offer)
        self.client.start()
        await support.until(lambda: len(self.fake.surfaces) == 3, what="the registration after a restart")

    async def test_retries_reuse_the_id_while_rook_is_busy(self):
        self.serve(fail_first=2)
        await self.pair()
        await support.until(lambda: self.client.surface["registered"], what="the registration")
        self.assertEqual(len(self.fake.surfaces), 3)
        self.assertEqual(len({c["id"] for c in self.fake.surfaces}), 1, "a retry reuses the command id")

    async def test_gives_up_after_a_few_tries(self):
        self.serve(fail_first=100)
        await self.pair()
        await support.until(lambda: self.client.surface["error"], what="the error")
        await asyncio.sleep(0.5)
        self.assertEqual(len(self.fake.surfaces), RookClient.SURFACE_TRIES)
        self.assertFalse(self.client.surface["registered"])
        self.assertIn("reconnects", self.client.surface["error"])

    async def test_unpair_removes_the_surface(self):
        self.serve()
        await self.pair()
        await support.until(lambda: self.client.surface["registered"], what="the registration")
        result = await self.client.unpair()
        self.assertTrue(result["ok"])
        self.assertEqual(len(self.fake.surfaces), 2)
        removal = self.fake.surfaces[-1]
        self.assertEqual(set(removal), {"id", "kind", "port"})
        self.assertEqual((removal["kind"], removal["port"]), ("surface", None))
        self.assertFalse(self.client.paired)
        self.assertFalse(self.client.surface["registered"])

    async def test_unpair_without_rook_still_unpairs(self):
        self.serve()
        await self.pair()
        await support.until(lambda: self.client.surface["registered"], what="the registration")
        self.server.shutdown()
        self.server.server_close()
        self.server = None
        result = await asyncio.wait_for(self.client.unpair(), RookClient.SURFACE_REMOVE_SECONDS + 2)
        self.assertTrue(result["ok"])
        self.assertFalse(self.client.paired)
        self.assertIsNone(json.loads(self.store.path.read_text())["cookie"])

    async def test_old_rook_that_refuses_is_not_asked_again(self):
        self.serve(protocol=None, refuse=True)  # Versions 1 to 3: no protocol field, and the command is unknown.
        await self.pair()
        await support.until(lambda: self.client.surface["error"], what="the refusal")
        self.assertEqual(self.client.surface["error"], "This Rook doesn't support surfaces yet. Update Rook on the PC.")
        self.assertIs(self.client.surface["supported"], False)
        self.assertEqual(len(self.fake.surfaces), 1, "a 4xx is not retried")
        starts = self.client.stream_starts
        self.fake.test({"do": "cut_streams"})
        await support.until(lambda: self.client.stream_starts > starts, what="the reconnect")
        await asyncio.sleep(0.4)
        self.assertEqual(len(self.fake.surfaces), 1, "the same old Rook is not asked again on a reconnect")
        # Typed requests still work as before.
        sent = await self.client.send_text("still there?")
        await support.until(lambda: sent["id"] in self.fake.command_ids, what="the request")
        # Unpairing does not try to remove a surface this Rook never took.
        await self.client.unpair()
        self.assertEqual(len(self.fake.surfaces), 1)

    async def test_old_rook_by_its_protocol_is_not_asked(self):
        self.serve(protocol=3)
        await self.pair()
        await support.until(lambda: self.client.surface["error"], what="the status")
        self.assertIn("doesn't support surfaces yet", self.client.surface["error"])
        await asyncio.sleep(0.3)
        self.assertEqual(self.fake.surfaces, [], "a Rook whose snapshot reads protocol 3 is never sent one")

    async def test_refusal_from_a_v4_rook_shows_its_reason(self):
        self.serve()
        self.offer["token"] = "short"
        await self.pair()
        await support.until(lambda: self.client.surface["error"], what="the refusal")
        self.assertEqual(self.client.surface["error"], "Rook refused the surface: The surface's token is 32 to 128 "
                                                       "characters.")
        self.assertIs(self.client.surface["supported"], True)
        self.assertEqual(len(self.fake.surfaces), 1)

    async def test_nothing_offered_without_a_surface(self):
        self.serve()
        self.offer = None  # The surface API did not start.
        await self.pair()
        await asyncio.sleep(0.4)
        self.assertEqual(self.fake.surfaces, [])
        await self.client.unpair()
        self.assertEqual(self.fake.surfaces, [])


class SecureCookieOverHttp(unittest.TestCase):
    def test_cookie_kept_whatever_its_attributes(self):
        response = httpc.Response(200, {"set-cookie": [
            "other=1; Path=/", "rook_device=abc_DEF-123; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict; Secure"]})
        self.assertEqual(httpc.cookie_from(response, "rook_device"), "abc_DEF-123")


if __name__ == "__main__":
    unittest.main()
