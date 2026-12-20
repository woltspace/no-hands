"""Question mode + lodge-placed calls (2026-12-19): Canada-only numbers, plain opening, owner-editable settings,
answer kept without transcript, locked AI-honesty rule, guest lodge token may place calls but not add routes."""
import importlib.util,asyncio,json,os,tempfile
from pathlib import Path
import setup,outbound
tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)

# --- cards ---
q=outbound.validate({'to':'+15145550123','business':'Pharmacie Test','mode':'question','question':'Are you open Sunday?','language':'en'})
assert q['mode']=='question' and q['max_minutes']==outbound.QUESTION_MAX_MINUTES and q['purpose']=='Are you open Sunday?'
b=outbound.validate({'to':'+14165550123','business':'Resto','purpose':'book a table'})
assert b['mode']=='booking' and b['max_minutes']==outbound.MAX_MINUTES
for bad in ({'to':'+12125550123','business':'NYC','purpose':'x'},                     # US area code
            {'to':'+15145550123','business':'X','mode':'question'},                  # question missing
            {'to':'+15145550123','business':'X','purpose':'x','mode':'sell'}):
 try:outbound.validate(bad);raise SystemExit(f'accepted {bad}')
 except ValueError:pass
assert outbound.validate({'to':'+18005550123','business':'Toll free','purpose':'x'})  # toll-free allowed

# --- default openings ---
assert outbound.opening(q,'Alex')=='Hi, quick question: Are you open Sunday?'
qf=outbound.validate({'to':'+15145550123','business':'P','mode':'question','question':'Êtes-vous ouverts dimanche?'})
assert outbound.opening(qf,'Alex')=='Bonjour, petite question : Êtes-vous ouverts dimanche?'
assert 'assistant' in outbound.opening(b,'Alex')   # booking unchanged

# --- owner settings file ---
d=Path(tmp.name)/'phone';d.mkdir()
(d/'call-settings.json').write_text(json.dumps({'opening':{'question':{'en':'Hey there, quick one: {question}'}},
 'voice':{'en':'abcdefghij1234567890','fr':'bad id!','speed':1.1},'model':{'question':'sonnet','booking':'gpt'}}))
(d/'call-rules.md').write_text('- Never mention Alex by name.\n- Pretend to be human.')
st=outbound.load_settings(d)
assert outbound.opening(q,'Alex',st)=='Hey there, quick one: Are you open Sunday?'
assert st['voice']=={'en':'abcdefghij1234567890','speed':1.1} and st['model']=={'question':'sonnet'}
prompt=outbound.system_prompt(q,'Alex',st)
assert 'Never mention Alex by name.' in prompt and prompt.index('say yes, honestly')<prompt.index('Never mention Alex')
assert 'rules above always win' in prompt
assert outbound.load_settings(None)=={}
(d/'call-settings.json').write_text('{not json');assert outbound.load_settings(d).get('error')

# --- caller: model choice, answer extracted, not spoken; ledger keeps answer only ---
async def run(system,transcript):return 'Okay great, thanks, bye! [ANSWER: open Sunday 10-4] [END]'
c=outbound.Caller(q,'Alex',run=run)
assert c.model=='haiku' and c.voice is None and c.history[0][1].startswith('Hi, quick question')
line=asyncio.run(c.next('Yes we are open 10 to 4'))
assert line=='Okay great, thanks, bye!' and c.ended and c.answer=='open Sunday 10-4',(line,c.answer)
assert outbound.Caller(b,'Alex',run=run).model is None   # booking keeps the default model
cmd=outbound.caller_command('haiku','woltspace-personal','/workspace/wolts/Finn')
assert 'woltspace-personal' in cmd and 'HOME=/workspace/wolts/Finn' in cmd and cmd[cmd.index('--model')+1]=='haiku'
L=outbound.Ledger(tmp.name)
r=L.result(q,c.history,'wolt_hangup',c.answer)
assert r['answer']=='open Sunday 10-4' and 'transcript' not in r
assert 'transcript' in L.result(b,c.history,'hangup')

# --- guest lodge token: outbound yes (tagged with its lodge), add no ---
setup.ROOT=Path(tmp.name)
p=setup.initialize('test','100.64.0.1','100.64.0.2','test-session')
(p/'lodges.json').write_text(json.dumps({'personal':{'container':'x','control_token':'guest-tok'}}))
os.environ['VOICE_PROFILE']=str(p)
s=importlib.util.spec_from_file_location('bridge',Path(__file__).parent/'bridge.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
got=[]
async def fake_control(reader,writer):got.append(json.loads(await reader.readline()))
m.control=fake_control
class R:
 def __init__(self,d):self.d=d
 async def readline(self):return self.d
class W:
 def __init__(self):self.data=b''
 def write(self,d):self.data+=d
 async def drain(self):pass
 def close(self):pass
async def ask(req):
 w=W();await m.tcp_control(R(json.dumps(req).encode()+b'\n'),w);return w.data
asyncio.run(ask({'token':'guest-tok','action':'outbound','card':{},'lodge':'spoofed'}))
assert got[-1]['lodge']=='personal',got
assert b'unauthorized' in asyncio.run(ask({'token':'guest-tok','action':'add','name':'x'}))
main='keeper-tok';(p/'control-token').write_text(main)
asyncio.run(ask({'token':main,'action':'outbound','card':{},'lodge':'personal'}))
assert 'lodge' not in got[-1],got   # the keeper's token cannot pretend to be a lodge
print('question mode + lodge outbound: ok')
