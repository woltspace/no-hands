"""Synthetic AudioSocket call and Lodge connector traffic. No phone or provider."""
import asyncio
import struct
from pathlib import Path
import voice

import test_noise_gate
from linphone_connector import Linphone
from connector_broker import Broker, SendFailed, new_token, socket_path
from connector_contract import Ack, Choice, Reply


class ConnectorCall(test_noise_gate.NoiseGate):
    async def test_reply_during_same_wolt_session_switch(self):
        line = Linphone("test-owner")
        self.m.CONNECTOR = line
        spoken = []
        def speech(text, voice):
            spoken.append(text)
            return struct.pack("<h", 1000) * 960
        self.m.speech = speech
        first, second = "softie-first-session", "softie-second-session"
        self.m.ROUTER.add("first", first, "cosette")
        self.m.ROUTER.add("second", second, "cosette")
        self.m.ROUTER.switch("first")
        messages = []
        async def handler(frame, out):
            kind, route, body = frame["kind"], frame["route"], frame["body"]
            if kind == "selection":
                await out.ack(Ack("now talking to " + body["action"][6:]))
            elif kind == "message":
                messages.append((frame["id"], route, body))
            else:
                await out.say(Reply("sessions", ((Choice("talk", action="stalk:" + second),),)))
        run = Path(self.tmp.name) / "broker"
        broker = Broker(run, lambda *_: True)
        broker.add("linphone", handler)
        line.client.token = new_token(run, "linphone")
        line.client.socket_path = str(socket_path(run, "linphone"))
        await broker.start()
        self.addAsyncCleanup(broker.stop)
        await line.client.connect()
        self.addAsyncCleanup(line.client.close)
        from routing import control_path
        control = await asyncio.start_unix_server(self.m.control, str(control_path(self.m.P)))
        self.addCleanup(control.close)
        await self.connect()
        await self.audio(0, 10)
        self.assertIn("No Hands. Selected session " + first + ".", spoken)
        self.assertEqual(await line.sessions(self.m.CALL_ID), [second])
        self.m.transcribe = lambda pcm: "How is the weather?"
        await self.audio(1800, 30)
        await self.audio(0, 80)
        old, route, body = messages[-1]
        self.assertIn("How is the weather?", body["text"])
        self.assertTrue(body["reply_to"]["text"].endswith(first))
        await asyncio.to_thread(voice.call, self.m.P, {"action": "pick", "session": first, "target": second})
        await self.audio(0, 35)
        new, same_route, body = messages[-1]
        self.assertEqual(route, same_route)
        self.assertNotEqual(old, new)
        self.assertTrue(body["reply_to"]["text"].endswith(second))
        async def reply(turn, sender, text):
            try:
                result = await broker.send("linphone", route, "message", turn + "\n" + text, sender_session=sender)
                return result["status"]
            except SendFailed as exc:
                return exc.status
        self.assertEqual(await reply(old, first, "late answer"), "refused")
        self.assertEqual(await reply(new, first, "wrong writer"), "refused")
        self.assertEqual(await reply(new, second, "Hello from the second session."), "delivered")
        self.assertEqual(await reply(new, second, "duplicate"), "refused")
        await self.audio(0, 65)
        self.assertIn("Switched to " + second + ".", spoken)
        self.assertIn("Hello from the second session.", spoken)
        self.assertNotIn("late answer", spoken)
        self.assertFalse(self.sent, "connector mode used direct session send")
