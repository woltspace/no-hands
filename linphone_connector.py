"""Lodge connector for one authenticated AudioSocket line."""
import asyncio
import os
import uuid

from connector_client import Client


class Linphone:
    def __init__(self, owner):
        self.owner = owner
        self.responses = {}
        self.turns = {}
        self.client = Client("linphone", on_send=self.send, on_say=self.response,
                             on_ack=self.response)

    async def response(self, frame):
        pending = self.responses.get(frame.get("event"))
        if pending and not pending.done():
            pending.set_result(frame)

    async def request(self, call, kind, body):
        ident = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.responses[ident] = future
        try:
            status = await self.client.event(kind, {"chat_id": "call_" + call},
                                             self.owner, body, ident, timeout=3)
            if status not in ("accepted", "duplicate"):
                raise RuntimeError("The Lodge did not accept the request")
            return await asyncio.wait_for(future, 4)
        finally:
            self.responses.pop(ident, None)

    async def sessions(self, call):
        frame = await self.request(call, "command", {"name": "sessions", "args": []})
        choices = frame.get("reply", {}).get("choices") or []
        return [choice["action"][6:] for row in choices for choice in row
                if (choice.get("action") or "").startswith("stalk:")]

    async def dispatch(self, call, turn, session, prompt, future):
        route = {"chat_id": "call_" + call}
        selected = await self.request(call, "selection", {"action": "stalk:" + session})
        if selected.get("ack", {}).get("text") != "now talking to " + session:
            raise RuntimeError("The selected session is unavailable")
        self.turns[turn] = (route, session, future)
        body = {
            "text": prompt + "\nBegin your notify reply with this exact line:\n" + turn,
            "reply_to": {"from_bot": True, "text":
                         "↩️ reply to this message to talk to this session directly\nsession=" + session},
        }
        status = await self.client.event("message", route, self.owner, body, turn, timeout=3)
        if status not in ("accepted", "duplicate"):
            raise RuntimeError("The Lodge did not accept the transcript")

    async def send(self, frame):
        turn, _, answer = frame.get("text", "").partition("\n")
        pending = self.turns.get(turn.strip())
        if (not pending or pending[0] != frame.get("route")
                or pending[1] != frame.get("sender_session") or pending[2].done()
                or frame.get("method") != "message"):
            return {"status": "refused", "error": "No matching live voice turn"}
        answer = answer.partition("\n\n---\n↩️")[0].strip()
        if not answer:
            return {"status": "refused", "error": "Empty spoken answer"}
        pending[2].set_result(answer[:1200])
        return {"status": "delivered", "message_id": turn}


async def main():
    import bridge
    owners = os.environ.get("WOLTSPACE_CONNECTOR_OWNERS", "").split(",")
    if len(owners) != 1 or not owners[0].strip():
        raise ValueError("Configure exactly one authenticated line owner")
    line = Linphone(owners[0].strip())
    await line.client.connect()
    bridge.CONNECTOR = line
    tasks = [asyncio.create_task(line.client.run_forever()), asyncio.create_task(bridge.main())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await line.client.close()


if __name__ == "__main__":
    asyncio.run(main())
