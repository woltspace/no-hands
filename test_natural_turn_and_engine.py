"""Tests for filler suppression, pending-turn merging, Twilio WS keepalive, and Claude/Antigravity engine switching."""
import asyncio
import importlib.util
import json
import os
import struct
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import setup
import twilio_transport as tt

tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
setup.ROOT = Path(tmp.name)
p = setup.initialize('test', '100.64.0.1', '100.64.0.2', 'Milo', 'milo')
os.environ['VOICE_PROFILE'] = str(p)
os.environ['NOHANDS_SILENCE_SECONDS'] = '0.3'  # fast tests while exercising real silence gate
s = importlib.util.spec_from_file_location('bridge', Path(__file__).parent / 'bridge.py')
m = importlib.util.module_from_spec(s)
s.loader.exec_module(m)


# 1. Pure unit tests (no network/ports needed)
def test_filler_classifier():
    assert m.is_filler_only(['uh'])
    assert m.is_filler_only(['umm'])
    assert m.is_filler_only(['mm-hmm', 'um', 'uh', 'so'])
    assert m.is_filler_only(['bon', 'euh'])
    assert m.is_filler_only(['okay', 'um', 'so'])
    # Real standalone affirmatives & answers MUST still go through
    assert not m.is_filler_only(['yeah'])
    assert not m.is_filler_only(['okay'])
    assert not m.is_filler_only(['mm-hmm'])
    assert not m.is_filler_only(['uh', 'send', 'the', 'email'])
    assert not m.is_filler_only(['stop'])
    print('PASS filler classifier ignores hesitations while keeping real answers')


def test_router_engine_persistence():
    st = m.ROUTER.status()
    assert st['engine'] == 'auto'
    m.ROUTER.set_engine('opus')
    assert m.ROUTER.status()['engine'] == 'claude'
    reloaded = m.Router(p, 'Milo', 'milo')
    assert reloaded.status()['engine'] == 'claude'
    m.ROUTER.set_engine('agy')
    assert m.ROUTER.status()['engine'] == 'antigravity'
    m.ROUTER.set_engine('auto')
    assert m.ROUTER.status()['engine'] == 'auto'
    try:
        m.ROUTER.set_engine('bogus')
    except ValueError:
        pass
    else:
        raise AssertionError('invalid engine accepted')
    print('PASS router engine switching + aliases + persistence')


async def test_twilio_keepalive():
    class FakeWS:
        def __init__(self, respond_to_ping=True):
            self.closed = False
            self.last_rx = time.monotonic()
            self.pings = 0
            self.respond = respond_to_ping
            self.events = []

        async def recv(self):
            if self.events:
                self.last_rx = time.monotonic()
                return self.events.pop(0)
            await asyncio.sleep(5)
            return None

        async def ping(self, data=b'nh'):
            self.pings += 1
            if self.respond:
                self.last_rx = time.monotonic()

        async def close(self):
            self.closed = True

    # Case A: live muted socket answers pings -> survives multiple read_timeout windows
    ws_ok = FakeWS(respond_to_ping=True)
    t_ok = tt.TwilioTransport(ws_ok, 'MZtest')
    t_ok.read_timeout = 0.05
    t_ok.max_missed_pings = 2

    async def deliver_later():
        await asyncio.sleep(0.18)  # > 3x read_timeout!
        ws_ok.events.append(json.dumps({'event': 'stop'}))

    feeder = asyncio.create_task(deliver_later())
    res = await t_ok.read()
    await feeder
    assert res is None and t_ok.end_reason == 'twilio_stop', (res, t_ok.end_reason)
    assert ws_ok.pings >= 2, f'expected keepalive pings, got {ws_ok.pings}'

    # Case B: truly dead socket never answers pings -> raises TimeoutError
    ws_dead = FakeWS(respond_to_ping=False)
    t_dead = tt.TwilioTransport(ws_dead, 'MZdead')
    t_dead.read_timeout = 0.05
    t_dead.max_missed_pings = 2
    try:
        await t_dead.read()
    except asyncio.TimeoutError:
        pass
    else:
        raise AssertionError('dead socket did not time out')
    assert ws_dead.pings == 2, ws_dead.pings
    print('PASS Twilio WebSocket keepalive survives muted silence and catches dead sockets')


def test_resolve_destination():
    sessions_payload = {
        'sessions': [
            {'name': 'Milo-old-claude-111111', 'wolt': 'Milo', 'harness': 'claude', 'alive': True, 'status': 'running', 'last_activity': 100},
            {'name': 'Milo-new-claude-222222', 'wolt': 'Milo', 'harness': 'claude', 'alive': True, 'status': 'running', 'last_activity': 200},
            {'name': 'Milo-live-agy-333333', 'wolt': 'Milo', 'harness': 'antigravity', 'alive': True, 'status': 'running', 'last_activity': 300},
            {'name': 'Finn-rest-agy-444444', 'wolt': 'Finn', 'harness': 'antigravity', 'alive': False, 'status': 'resting', 'last_activity': 150},
        ]
    }
    orig_urlopen = m.urllib.request.urlopen

    class FakeResp:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self): return json.dumps(sessions_payload).encode()

    m.urllib.request.urlopen = lambda *a, **kw: FakeResp()
    try:
        assert m.resolve_destination('Milo', 'auto') == 'Milo'
        assert m.resolve_destination('Milo', 'claude') == 'Milo-new-claude-222222'
        assert m.resolve_destination('Milo', 'antigravity') == 'Milo-live-agy-333333'
        assert m.resolve_destination('Finn', 'antigravity') == 'Finn-rest-agy-444444'
        assert m.resolve_destination('Finn', 'claude') == 'Finn'  # fallback when none exists
    finally:
        m.urllib.request.urlopen = orig_urlopen
    print('PASS resolve_destination picks newest alive/resting session per engine')


async def test_filler_and_merge_in_call():
    class FakeVad:
        def __init__(self, mode): pass
        def is_speech(self, data, rate):
            return max(abs(x) for x in struct.unpack('<960h', data)) > 600

    class InMemoryTransport:
        ingress = 'twilio'
        def __init__(self):
            self.q = asyncio.Queue()
            self.end_reason = None
        async def read(self):
            item = await self.q.get()
            if item is None:
                self.end_reason = 'twilio_stop'
            return item
        async def write(self, data): pass
        async def clear(self): pass
        async def close(self): pass

    m.webrtcvad.Vad = FakeVad
    m.speech = lambda text, voice: struct.pack('<h', 5000) * (m.RATE // 2)  # 0.5 s greeting
    answers = iter([
        'Mm-hmm. Um uh so',                 # filler-only -> MUST be ignored!
        'I want to send the email',         # fragment 1 -> starts turn 1
        'um uh',                            # filler while turn 1 pending -> MUST NOT cancel turn 1!
        'to Patrick Dubois this morning',   # fragment 2 while turn 1 pending -> merges with fragment 1!
    ])
    m.transcribe = lambda pcm: next(answers)

    sent = []
    targets = []
    orig_spawn = asyncio.create_subprocess_exec
    orig_resolve = m.resolve_destination
    m.resolve_destination = lambda dest, eng: f'{dest}-{eng}'

    async def fake_spawn(*args, **kwargs):
        if args[0] != 'woltspace':
            return await orig_spawn(*args, **kwargs)
        targets.append(args[3])
        class Proc:
            returncode = 0
            async def communicate(self, prompt):
                sent.append(prompt.decode())
                return b'', b''
        return Proc()

    asyncio.create_subprocess_exec = fake_spawn
    m.ROUTER.set_engine('claude')
    tr = InMemoryTransport()
    call_task = asyncio.create_task(m.run_call({'route': 'milo', 'greeting': 'Hi.'}, tr))

    async def speak_once():
        for level, count in [(1500, 25), (0, 20)]:  # 0.5 s speech + 0.4 s silence (> 0.3 s)
            frame = struct.pack('<h', level) * 960
            for _ in range(count):
                await tr.q.put(frame)
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.15)

    try:
        await asyncio.sleep(1.4)  # greeting (0.5 s) + wolt_talking tail (0.6 s) finishes
        await speak_once()  # 'Mm-hmm. Um uh so' -> ignored
        assert len(sent) == 0, f'filler triggered turn: {sent}'

        await speak_once()  # 'I want to send the email' -> turn 1
        assert len(sent) == 1 and 'I want to send the email' in sent[0]
        assert targets[0] == 'Milo-claude', targets
        turn1 = next(iter(m.ROUTER.pending))
        await asyncio.sleep(0.9)  # let 'sent' cue beep clear wolt_talking() window

        await speak_once()  # 'um uh' -> ignored, turn 1 preserved!
        assert len(sent) == 1 and turn1 in m.ROUTER.pending, 'filler cancelled pending turn'

        await speak_once()  # 'to Patrick Dubois this morning' -> merged with fragment 1!
        assert len(sent) == 2, f'expected merged turn, got {len(sent)}'
        assert 'I want to send the email to Patrick Dubois this morning' in sent[1], sent[1]

        # Switch engine mid-call to antigravity
        m.ROUTER.set_engine('antigravity')
        turn2 = next(iter(m.ROUTER.pending))
        m.ROUTER.reply(turn2, 'On it.')
        await asyncio.sleep(0.7)
        await tr.q.put(None)
        await call_task

        logs = sorted((p / 'logs').glob('call-*.jsonl'))
        rows = [json.loads(line) for line in logs[-1].read_text().splitlines()]
        kinds = {r['event'] for r in rows}
        assert {'filler_ignored', 'turn_merged', 'turn_sent'} <= kinds, kinds
        assert all('text' not in r and 'transcript' not in r and 'audio' not in r for r in rows)
        print('PASS filler suppression, pending-turn fragment merge, engine routing, and privacy logs')
    finally:
        asyncio.create_subprocess_exec = orig_spawn
        m.resolve_destination = orig_resolve


try:
    test_filler_classifier()
    test_router_engine_persistence()
    test_resolve_destination()
    asyncio.run(test_twilio_keepalive())
    asyncio.run(test_filler_and_merge_in_call())
finally:
    tmp.cleanup()
