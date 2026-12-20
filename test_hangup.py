"""Hangup: the Wolt ends the call via the control socket; goodbye is spoken, then the transport closes."""
import importlib.util,asyncio,json,os,struct,sys,tempfile
from pathlib import Path
APP=Path(__file__).parent;sys.path.insert(0,str(APP));os.chdir(APP)
import setup
tmp=tempfile.TemporaryDirectory(dir=APP);setup.ROOT=Path(tmp.name)
p=setup.initialize('test','100.64.0.1','100.64.0.2','test-session')
os.environ['VOICE_PROFILE']=str(p);os.environ.update(NOHANDS_DEAD_AUDIO_SECONDS='0',NOHANDS_WORKING_TONE_SECONDS='0')
s=importlib.util.spec_from_file_location('bridge',APP/'bridge.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class FakeVad:
 def __init__(self,mode):pass
 def is_speech(self,data,rate):return False
m.webrtcvad.Vad=FakeVad
spoken=[]
def fake_speech(text,voice):spoken.append(text);return struct.pack('<h',3000)*(m.RATE//4)
m.speech=fake_speech
class T:
 ingress='test'
 def __init__(self):self.closed=False;self.end_reason=None;self.written=0
 async def read(self):
  await asyncio.sleep(.02)
  return None if self.closed else b'\0'*1920
 async def write(self,d):self.written+=len(d)
 async def clear(self):pass
 async def close(self):self.closed=True
async def control(req):
 r=m._Replay((json.dumps(req)+'\n').encode())
 class W:
  def __init__(self):self.buf=b''
  def write(self,d):self.buf+=d
  async def drain(self):pass
  def close(self):pass
  async def wait_closed(self):pass
 w=W();await m.control(r,w);return json.loads(w.buf)
async def main():
 # no call -> clean error
 assert 'error' in await control({'action':'hangup','text':'bye'}),'hangup without call must fail'
 t=T();call=asyncio.create_task(m.run_call({'route':m.ROUTER.selected,'greeting':'Hello test.'},t))
 await asyncio.sleep(.6)
 assert m.HANGUP is not None
 res=await control({'action':'hangup','text':'Bye Jer, talk soon.'})
 assert 'error' not in res,res
 await asyncio.wait_for(call,15)
 assert t.closed,'transport not closed'
 assert spoken[-1]=='Bye Jer, talk soon.',spoken
 assert m.HANGUP is None and not m.busy
 ev=[json.loads(l) for l in open(sorted((Path(p)/'logs').glob('call-*.jsonl'))[-1])]
 kinds=[e['event'] for e in ev]
 assert 'wolt_hangup' in kinds, kinds
 h=[e for e in ev if e['event']=='hangup'];assert h and h[-1]['reason']=='wolt_hangup',h
 # silent hangup (no goodbye) also works
 t2=T();call=asyncio.create_task(m.run_call({'route':m.ROUTER.selected,'greeting':'Hi again.'},t2))
 await asyncio.sleep(.6);n=len(spoken)
 await control({'action':'hangup'});await asyncio.wait_for(call,15)
 assert t2.closed and len(spoken)==n
 print('HANGUP TESTS OK; spoken =',spoken)
asyncio.run(main())

# ---- voice tier: free by default on owner calls, `voice paid` flips to the paid label, status reports it ----
labels=[]
def label_speech(text,voice):labels.append(voice);return struct.pack('<h',3000)*(m.RATE//8)
m.speech=label_speech
async def tiers():
 assert 'error' in await control({'action':'voice','tier':'paid'}),'voice without call must fail'
 t=T();call=asyncio.create_task(m.run_call({'route':m.ROUTER.selected,'greeting':'Hi.'},t))
 await asyncio.sleep(.6)
 assert labels[-1]!='@premium',labels                      # greeting in the free voice
 st=await control({'action':'status'});assert st['voice_tier']=='free',st
 assert 'error' in await control({'action':'voice','tier':'gold'})
 assert (await control({'action':'voice','tier':'paid'}))['voice_tier']=='paid'
 await control({'action':'hangup','text':'Bye.'});await asyncio.wait_for(call,15)
 assert labels[-1]=='@premium',labels                      # goodbye after `voice paid` uses the paid label
 assert m.CALL_VOICE is None
 print('VOICE TIER TESTS OK; labels =',labels)
asyncio.run(tiers())

import speech_provider as sp
for text,lang in [("Oui, je t'entends bien. Ta rencontre est à quinze heures.",'fr'),("Yep, I hear you. Your meeting is at three.",'en'),
                  ("Salut Jer!",'fr'),("Hey Jer, great to hear you!",'en'),("Parfait, c'est noté.",'fr'),("Sounds good, noted.",'en')]:
 assert sp.guess_language(text)==lang,(text,sp.guess_language(text))
prov=sp.SpeechProvider({'speech':{'provider':'local','voice':'alba','tts':{'provider':'elevenlabs','by_language':{'en':'EricEricEric12','fr':'AlexAlexAlex12'},'voices':{}}}},APP)
picked=[];prov._elevenlabs=lambda t,v,tts:picked.append((v,tts['language'])) or b'';prov._speech=lambda t,v:picked.append(('local',v)) or b''
prov.speech('Bonjour, ça va?','@premium');prov.speech('Hello there, how are you?','@outbound');prov.speech('Hello','alba')
assert picked==[('AlexAlexAlex12','fr'),('EricEricEric12','en'),('local','alba')],picked
print('LANGUAGE PICK TESTS OK')
