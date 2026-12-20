"""End to end on loopback: a fake Twilio walks the screening webhook, opens the Media Stream WebSocket,
speaks, gets a reply as paced mu-law frames, then hangs up. Also: unsigned, wrong caller, wrong PIN,
token reuse, busy line."""
import importlib.util,asyncio,base64,json,math,os,re,struct,tempfile,secrets
from array import array
from pathlib import Path
from urllib.parse import urlencode,urlsplit
from xml.etree import ElementTree as ET
import setup,twilio_auth as auth,twilio_transport as tt
tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
setup.ROOT=Path(tmp.name)
p=setup.initialize('test','100.64.0.1','100.64.0.2','test-session')
os.environ['VOICE_PROFILE']=str(p)
os.environ['NOHANDS_SILENCE_SECONDS']='1.1'
os.environ.update(NOHANDS_DEAD_AUDIO_SECONDS='0',NOHANDS_WORKING_TONE_SECONDS='0')
HOST='phone.example.test';TOKEN='tok-'+secrets.token_hex(8);ME='+15145550101'
salt,pin_hash=auth.hash_pin('482913')
auth.save_config(p,{'account_sid':'AC'+'1'*32,'auth_token':TOKEN,'number':'+15145550199','allowed_from':[ME],
 'pin_salt':salt,'pin_hash':pin_hash,'stream_secret':secrets.token_hex(32),'public_host':HOST,'listen_port':0,
 'lines':{'1':{'route':'assistant','greeting':'Salut, test.'},'2':{'route':'nobody'}}})
s=importlib.util.spec_from_file_location('bridge',Path(__file__).parent/'bridge.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class FakeVad:
 def __init__(self,mode):pass
 def is_speech(self,data,rate):return max(abs(x) for x in struct.unpack('<960h',data))>600
m.webrtcvad.Vad=FakeVad
m.speech=lambda text,voice:struct.pack('<h',5000)*(m.RATE//2)
m.transcribe=lambda pcm:'bonjour milo est-ce que tu m entends'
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
 return [json.loads(l) for l in open(path)] if path else []

async def post(port,target,form,sign=True):
 body=urlencode(form);head={'Content-Type':'application/x-www-form-urlencoded','Content-Length':str(len(body)),'Host':HOST}
 if sign:head['X-Twilio-Signature']=auth.signature(TOKEN,f'https://{HOST}{target}',list(form.items()))
 r,w=await asyncio.open_connection('127.0.0.1',port)
 w.write((f'POST {target} HTTP/1.1\r\n'+''.join(f'{k}: {v}\r\n' for k,v in head.items())+'\r\n'+body).encode());await w.drain()
 data=await r.read();w.close()
 status=int(data.split(b' ',2)[1]);return status,data.split(b'\r\n\r\n',1)[1].decode()

def action_target(xml):
 url=ET.fromstring(xml).find('.//Gather').get('action');u=urlsplit(url)
 assert u.netloc==HOST,url;return u.path+'?'+u.query

class Client:
 """Twilio's side of the WebSocket (client frames are masked)."""
 async def open(self,port,sign=True):
  self.r,self.w=await asyncio.open_connection('127.0.0.1',port)
  sig=auth.signature(TOKEN,f'wss://{HOST}/twilio/stream') if sign else 'nope'
  self.w.write((f'GET /twilio/stream HTTP/1.1\r\nHost: {HOST}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
   f'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\nX-Twilio-Signature: {sig}\r\n\r\n').encode())
  head=await self.r.readuntil(b'\r\n\r\n');return head
 async def send(self,obj):
  data=json.dumps(obj).encode();key=os.urandom(4);n=len(data)
  head=bytes([0x81])+(bytes([0x80|n]) if n<126 else bytes([0x80|126])+struct.pack('!H',n))
  self.w.write(head+key+bytes(b^key[i&3] for i,b in enumerate(data)));await self.w.drain()
 async def recv(self):
  b1,b2=await self.r.readexactly(2);n=b2&0x7F
  if n==126:n=struct.unpack('!H',await self.r.readexactly(2))[0]
  data=await self.r.readexactly(n);return b1&0x0F,data

def frames(amplitude,count,hz=440):
 out=[]
 for k in range(count):
  pcm=array('h',(int(amplitude*math.sin(2*math.pi*hz*(k*160+i)/8000)) for i in range(160)))
  out.append(base64.b64encode(tt.pcm_to_ulaw(pcm)).decode())
 return out

async def test():
 server=await m.start_twilio();port=server.sockets[0].getsockname()[1]
 call={'AccountSid':'AC'+'1'*32,'CallSid':'CA'+'a'*32,'From':ME,'To':'+15145550199'}
 # unsigned / wrong caller / wrong account
 assert (await post(port,'/twilio/voice?step=start',call,sign=False))[0]==403,'unsigned webhook accepted'
 st,xml=await post(port,'/twilio/voice?step=start',{**call,'From':'+15145559999'});assert st==200 and '<Reject/>' in xml,xml
 st,_=await post(port,'/twilio/voice?step=start',{**call,'AccountSid':'AC'+'2'*32});assert st==403
 # start -> PIN
 st,xml=await post(port,'/twilio/voice?step=start',call);assert st==200 and 'numDigits="6"' in xml,xml
 pin_target=action_target(xml)
 st,xml=await post(port,pin_target,{**call,'Digits':'000000'});assert 'Code incorrect' in xml,xml
 st,xml=await post(port,action_target(xml),{**call,'Digits':'482913'});assert 'pour' in xml and '2 pour' not in xml,'menu must list only live routes: '+xml
 menu=action_target(xml)
 forged=re.sub(r'ok=[0-9a-f]+','ok='+'0'*64,menu)
 st,xml2=await post(port,forged,{**call,'Digits':'1'});assert '<Connect>' not in xml2,'menu passed without PIN proof'
 st,xml=await post(port,menu,{**call,'Digits':'1'});assert '<Connect>' in xml,xml
 stream=ET.fromstring(xml).find('.//Stream');assert stream.get('url')==f'wss://{HOST}/twilio/stream'
 params={e.get('name'):e.get('value') for e in stream.findall('Parameter')}
 # WebSocket: bad signature refused
 c=Client();head=await c.open(port,sign=False);assert b' 403 ' in head,head;c.w.close()
 # good stream
 c=Client();head=await c.open(port);assert b' 101 ' in head,head
 start={'event':'start','streamSid':'MZ'+'b'*32,'start':{'callSid':call['CallSid'],'streamSid':'MZ'+'b'*32,'customParameters':params}}
 await c.send({'event':'connected','protocol':'Call','version':'1.0.0'});await c.send(start)
 got=[];cleared=[]
 async def reader():
  try:
   while True:
    op,data=await c.recv()
    if op==1:
     msg=json.loads(data)
     if msg['event']=='media':got.append(base64.b64decode(msg['media']['payload']))
     elif msg['event']=='clear':cleared.append(msg)
    elif op==8:return
  except (asyncio.IncompleteReadError,ConnectionError):pass
 rd=asyncio.create_task(reader())
 async def speak(frames_):
  for f in frames_:await c.send({'event':'media','media':{'track':'inbound','payload':f}});await asyncio.sleep(.02)
 await speak(frames(200,60))                       # greeting plays over a quiet line
 await speak(frames(9000,40)+frames(200,75))       # 0.8 s of speech, then silence
 await asyncio.sleep(.3)
 ev=[e['event'] for e in events()]
 assert 'turn_sent' in ev,ev
 assert sent and 'Phone call through Twilio (PIN verified' in sent[0],sent[:1]
 start_ev=next(e for e in events() if e['event']=='call_start')
 assert start_ev['ingress']=='twilio' and start_ev['call_sid']==call['CallSid'],start_ev
 assert m.busy,'busy not set during the call'
 # line busy for a second caller (webhook) and a second stream (token reuse)
 st,xml=await post(port,'/twilio/voice?step=start',{**call,'CallSid':'CA'+'c'*32});assert 'occupée' in xml,xml
 c2=Client();head=await c2.open(port);assert b' 101 ' in head
 await c2.send(start);op,data=await c2.recv();assert op==8,'reused token was not refused';c2.w.close()
 turn=next(iter(m.ROUTER.pending));m.ROUTER.reply(turn,'Oui, je t entends.')
 before=len(got);await speak(frames(200,60))
 assert len(got)-before>=40,f'reply not streamed back ({len(got)-before} frames)'
 assert all(len(g)==160 for g in got),'Twilio frames must be 160 bytes (20 ms of 8 kHz mu-law)'
 loud=[g for g in got[before:] if max(abs(x) for x in tt.ulaw_to_pcm(g))>2000]
 assert len(loud)>=20,'reply audio is silent after conversion'
 await c.send({'event':'stop','streamSid':start['streamSid']});await asyncio.sleep(.5)
 hang=[e for e in events() if e['event']=='hangup'] if m.EVENTS else None
 assert not m.busy,'line still busy after stop'
 rd.cancel();c.w.close()
 # malformed stream messages: closed, bridge still fine
 c3=Client();head=await c3.open(port);assert b' 101 ' in head
 await c3.send([]);await c3.send('x');await c3.send({'event':'start','start':'x'});await c3.send({'event':'start','start':{'customParameters':[]}})
 op,data=await c3.recv();assert op==8,'malformed start not refused';c3.w.close()
 assert not m.busy
 # right caller ID spoofed: one guess per call, then hang up (the review's attack) -> lockout + alert anyway
 sent.clear();m.ROUTER.pending.clear()
 for i in range(12):
  cs={**call,'CallSid':f'CA{i:032d}'}
  _,xml=await post(port,'/twilio/voice?step=start',cs)
  if '<Reject/>' in xml:break
  await post(port,action_target(xml),{**cs,'Digits':f'{i:06d}'})
 st,xml=await post(port,'/twilio/voice?step=start',{**call,'CallSid':'CA'+'d'*32});assert '<Reject/>' in xml,'one-guess calls never locked the line'
 await asyncio.sleep(.2)
 assert any('[no-hands alert]' in x for x in sent),'owner not alerted on lockout'
 server.close();await server.wait_closed()
 print('PASS twilio line: signed screening (caller ID, PIN, menu proof), signed stream, one-time token, busy, audio both ways, stop, malformed JSON, per-guess lockout + alert')
try:asyncio.run(test())
finally:tmp.cleanup()
