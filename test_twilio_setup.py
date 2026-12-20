"""setup.py twilio-config / twilio-point / twilio-pin with typed answers mocked and the Twilio API faked."""
import builtins,getpass,json,os,stat,tempfile,io,contextlib
from pathlib import Path
import setup,twilio_auth
tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
setup.ROOT=Path(tmp.name)
p=setup.initialize('test','100.64.0.1','100.64.0.2','test-session',wolt='milo')
(p/'routes.json').write_text(json.dumps({'milo':{'session':'Milo','voice':'a'},'jules':{'session':'Finn','voice':'b'}}))
(p/'lines.json').write_text(json.dumps({'e4a622fe-d3da-4c8e-9f9f-58cdff38ba15':{'route':'jules','greeting':"Hi, it's Jules."}}))
TOKEN='0123456789abcdef0123456789abcdef'
answers=iter(['AC'+'0'*32,'+15145550199','+15145550101, +15145550102','','','y'])
secret=iter([TOKEN,'482913','482913'])
calls=[]
def fake_api(config,method,path,form=None):
 calls.append((method,path,form))
 if method=='GET':return {'incoming_phone_numbers':[{'sid':'PN'+'9'*32}]}
 return {}
builtins.input=lambda prompt='':next(answers);getpass.getpass=lambda prompt='':next(secret);setup._twilio_api=fake_api
out=io.StringIO()
with contextlib.redirect_stdout(out):setup.twilio_config('test')
printed=out.getvalue()
c=twilio_auth.load_config(p)
assert stat.S_IMODE(os.stat(p/'twilio.json').st_mode)==0o600,'config not private'
assert TOKEN not in printed and '482913' not in printed and '5550101' not in printed,'secret or full number printed'
assert c['allowed_from']==['+15145550101','+15145550102'] and c['public_host']=='phone.example.com'
assert c['lines']=={'1':{'route':'milo','greeting':"Hi, it's Milo."},'2':{'route':'jules','greeting':"Hi, it's Jules."}},c['lines']
assert twilio_auth.check_pin(c,'482913') and '482913' not in (p/'twilio.json').read_text()
assert c['owner_name']=='the owner' and c['outbound_enabled'] is False,'outbound must start off'
assert calls[-1]==('POST','/IncomingPhoneNumbers/PN'+'9'*32+'.json',{'VoiceUrl':'https://phone.example.com/twilio/voice?step=start','VoiceMethod':'POST'}),calls
first_secret=c['stream_secret']
secret=iter(['135790','135790'])
with contextlib.redirect_stdout(io.StringIO()):setup.twilio_pin('test')
c=twilio_auth.load_config(p)
assert twilio_auth.check_pin(c,'135790') and not twilio_auth.check_pin(c,'482913') and c['stream_secret']==first_secret
with contextlib.redirect_stdout(io.StringIO()):setup.twilio_outbound('test','on')
assert twilio_auth.load_config(p)['outbound_enabled'] is True
tmp.cleanup()
print('PASS twilio setup: private config, no secrets printed, menu from routes, number pointed, PIN change')
