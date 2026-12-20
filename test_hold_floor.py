import importlib.util,asyncio,struct
import os,tempfile
from pathlib import Path
import setup
tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
setup.ROOT=Path(tmp.name)
p=setup.initialize('test','100.64.0.1','100.64.0.2','test-session')
os.environ['VOICE_PROFILE']=str(p)
os.environ['NOHANDS_DUCK_GAIN']='1'
os.environ['NOHANDS_SILENCE_SECONDS']='1.1'
s=importlib.util.spec_from_file_location('bridge',Path(__file__).parent/'bridge.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class FakeVad:
 def __init__(self,mode):pass
 def is_speech(self,data,rate):return max(abs(x) for x in struct.unpack('<960h',data))>600
m.webrtcvad.Vad=FakeVad
m.speech=lambda text,voice:struct.pack('<h',5000)*(m.RATE*3)
sent=[]
original_spawn=asyncio.create_subprocess_exec
async def fake_spawn(*args,**kwargs):
 if args[0]!='woltspace':return await original_spawn(*args,**kwargs)
 class Process:
  returncode=0
  async def communicate(self,prompt):sent.append(prompt.decode());return b'',b''
 return Process()
asyncio.create_subprocess_exec=fake_spawn
async def test():
 answers=iter(['what time is it','and the weather tomorrow please','stop'])
 m.transcribe=lambda pcm:next(answers)
 server=await asyncio.start_server(m.client,'127.0.0.1',0)
 r,w=await asyncio.open_connection('127.0.0.1',server.sockets[0].getsockname()[1]);w.write(b'\x01\x00\x10'+m.TOKEN);await w.drain()
 loud=[]
 async def read():
  try:
   while True:
    k,n=struct.unpack('!BH',await r.readexactly(3));d=await r.readexactly(n)
    if k==22:loud.append(max(abs(x) for x in struct.unpack(f'<{n//2}h',d))>=4000)
  except asyncio.IncompleteReadError:pass
 reader=asyncio.create_task(read())
 async def utterance():
  for level,count in [(1500,75),(0,60)]:
   for _ in range(count):
    d=struct.pack('<h',level)*960;w.write(b'\x16\x07\x80'+d);await w.drain();await asyncio.sleep(.02)
  await asyncio.sleep(.15)
 await asyncio.sleep(3.5)                       # greeting plays out
 await utterance();assert len(sent)==1
 turn=next(iter(m.ROUTER.pending));m.ROUTER.reply(turn,'It is noon.')
 await asyncio.sleep(.3);loud.clear()
 await utterance()                              # talk over the reply
 assert len(sent)==1,'speech over the reply was sent before the reply finished'
 assert sum(loud)>=100,'reply was ducked or cut while someone talked'
 await asyncio.sleep(2)
 assert len(sent)==2 and 'weather tomorrow' in sent[1],'held speech was not sent after the reply'
 turn=next(iter(m.ROUTER.pending));m.ROUTER.reply(turn,'Sunny tomorrow, all day long.')
 await asyncio.sleep(.5)
 await utterance()                              # a stop word still cuts it
 assert len(sent)==3,'stop word did not interrupt'
 w.close();await w.wait_closed();await reader;await asyncio.sleep(.3)
 server.close();await server.wait_closed()
 print('PASS reply keeps the floor; speech over it is sent after; stop word interrupts')
try:asyncio.run(test())
finally:tmp.cleanup()
