import importlib.util,asyncio,struct,json
import os,tempfile
from pathlib import Path
import setup
tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
setup.ROOT=Path(tmp.name)
p=setup.initialize('test','100.64.0.1','100.64.0.2','test-session')
os.environ['VOICE_PROFILE']=str(p)
os.environ.update(NOHANDS_DEAD_AUDIO_SECONDS='1.5',NOHANDS_DEAD_AUDIO_REPEAT_SECONDS='1.5',NOHANDS_WORKING_TONE_SECONDS='1',NOHANDS_WORKING_TONE_EVERY_SECONDS='1',NOHANDS_SILENCE_SECONDS='1.1')
s=importlib.util.spec_from_file_location('bridge',Path(__file__).parent/'bridge.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class FakeVad:
 def __init__(self,mode):pass
 def is_speech(self,data,rate):return max(abs(x) for x in struct.unpack('<960h',data))>600
m.webrtcvad.Vad=FakeVad
m.speech=lambda text,voice:struct.pack('<h',5000)*(m.RATE//2)   # half a second of "speech"
sent=[]
original_spawn=asyncio.create_subprocess_exec
async def fake_spawn(*args,**kwargs):
 if args[0]!='woltspace':return await original_spawn(*args,**kwargs)
 class Process:
  returncode=0
  async def communicate(self,prompt):sent.append(prompt.decode());return b'',b''
 return Process()
asyncio.create_subprocess_exec=fake_spawn
def events():
 path=m.EVENTS.path if m.EVENTS else None
 return [json.loads(l)['event'] for l in open(path)] if path else []
async def test():
 m.transcribe=lambda pcm:'can you hear me now'
 server=await asyncio.start_server(m.client,'127.0.0.1',0)
 r,w=await asyncio.open_connection('127.0.0.1',server.sockets[0].getsockname()[1]);w.write(b'\x01\x00\x10'+m.TOKEN);await w.drain()
 async def drain_audio():
  try:
   while True:
    k,n=struct.unpack('!BH',await r.readexactly(3));await r.readexactly(n)
  except asyncio.IncompleteReadError:pass
 reader=asyncio.create_task(drain_audio())
 level=[3]                                       # dead line: near-silent frames keep arriving
 async def feed():
  while True:
   w.write(b'\x16\x07\x80'+struct.pack('<h',level[0])*960);await w.drain();await asyncio.sleep(.02)
 feeder=asyncio.create_task(feed())
 await asyncio.sleep(1.2+1.5+0.8)               # greeting, then 1.5 s of caller-turn silence
 assert events().count('input_silent')==1,'no prompt after silence on the caller turn'
 await asyncio.sleep(1.0+1.5+0.8)
 assert events().count('input_silent')==2,'second prompt missing'
 await asyncio.sleep(4)
 assert events().count('input_silent')==2,'kept nagging past two prompts'
 level[0]=1500;await asyncio.sleep(1.5);level[0]=3;await asyncio.sleep(1.6)   # caller's audio comes back
 assert 'input_restored' in events(),'restore not logged'
 assert len(sent)==1,'speech after restore was not sent'
 await asyncio.sleep(2.5)                        # reply pending: tones, and no dead-audio prompt
 ev=events()
 assert ev.count('working_tone')>=2,f'working tone missing: {ev.count("working_tone")}'
 assert ev.count('input_silent')==2,'dead-audio prompt fired while a reply was pending'
 turn=next(iter(m.ROUTER.pending));m.ROUTER.reply(turn,'Yes, loud and clear.')
 await asyncio.sleep(1.2)
 tones=events().count('working_tone');await asyncio.sleep(1.2)
 assert events().count('working_tone')==tones,'tone kept playing after the reply'
 feeder.cancel();w.close();await w.wait_closed();await reader;await asyncio.sleep(.3)
 server.close();await server.wait_closed()
 print('PASS dead line gets two spoken prompts then stops; restore logged; working tone while a reply is pending')
try:asyncio.run(test())
finally:tmp.cleanup()
