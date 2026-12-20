"""Checks for the Twilio phone line: request signatures, PIN hash, one-time stream tokens, lockout.
Pure functions over the config; no network. Never logs secrets, PINs or full phone numbers."""
import base64,hashlib,hmac,json,os,secrets,time
from pathlib import Path

CONFIG_NAME='twilio.json'
REQUIRED=('account_sid','auth_token','number','allowed_from','pin_salt','pin_hash','stream_secret','public_host')
PIN_ITERATIONS=200_000
TOKEN_MAX_AGE=300            # a stream token is valid this long after the menu, at most

def load_config(profile):
 """twilio.json from the profile, or None when the phone line is not set up."""
 path=Path(profile)/CONFIG_NAME
 if not path.exists():return None
 c=json.loads(path.read_text())
 missing=[k for k in REQUIRED if not c.get(k)]
 if missing:raise ValueError('twilio.json is missing: '+', '.join(missing))
 return c

def save_config(profile,config):
 path=Path(profile)/CONFIG_NAME
 tmp=path.with_name(CONFIG_NAME+'.'+secrets.token_hex(4)+'.tmp')
 fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
 with os.fdopen(fd,'w') as out:json.dump(config,out,indent=1)
 tmp.replace(path);path.chmod(0o600)

def signature(auth_token,url,params=()):
 """Twilio X-Twilio-Signature: base64(HMAC-SHA1(auth token, url + each param name+value, sorted))."""
 data=url+''.join(k+v for k,v in sorted(set(params)))
 return base64.b64encode(hmac.new(auth_token.encode(),data.encode(),hashlib.sha1).digest()).decode()

def valid_signature(auth_token,header,urls,params=()):
 if not header:return False
 return any(hmac.compare_digest(signature(auth_token,u,params),header) for u in urls)

def hash_pin(pin,salt=None):
 if not (isinstance(pin,str) and pin.isdigit() and len(pin)==6):raise ValueError('The PIN must be exactly 6 digits.')
 salt=salt or secrets.token_hex(16)
 return salt,hashlib.pbkdf2_hmac('sha256',pin.encode(),bytes.fromhex(salt),PIN_ITERATIONS).hex()

def check_pin(config,digits):
 if not (isinstance(digits,str) and digits.isdigit() and len(digits)==6):return False
 _,h=hash_pin(digits,config['pin_salt'])
 return hmac.compare_digest(h,config['pin_hash'])

def _mac(secret,text):
 return hmac.new(bytes.fromhex(secret),text.encode(),hashlib.sha256).hexdigest()

def pin_pass(config,call_sid):
 """Proof, carried in the menu's action URL, that this call already gave the right PIN."""
 return _mac(config['stream_secret'],'pin|'+call_sid)

def check_pin_pass(config,call_sid,value):
 return bool(value) and hmac.compare_digest(pin_pass(config,call_sid),value)

def stream_token(config,call_sid,line,exp):
 return _mac(config['stream_secret'],f'stream|{call_sid}|{line}|{exp}')

class TokenBook:
 """Stream tokens are single use: one WebSocket per screened call."""
 def __init__(self):self.used={}
 def check(self,config,call_sid,line,exp,token,now=None):
  now=time.time() if now is None else now
  for sid,at in list(self.used.items()):
   if now-at>3600:del self.used[sid]
  try:exp=int(exp)
  except (TypeError,ValueError):return False
  if not call_sid or call_sid in self.used or not token:return False
  if exp<now or exp-now>TOKEN_MAX_AGE:return False
  if not hmac.compare_digest(stream_token(config,call_sid,line,exp),str(token)):return False
  self.used[call_sid]=now
  return True

class Lockout:
 """Counts PIN *attempts*, not calls: every call that reaches the PIN prompt counts as one failure until it
 gives the right PIN (then that one is refunded), and every wrong PIN counts again. So hanging up after a
 guess, or letting the prompt time out, still counts. `limit` failures within `window` seconds lock every
 call out for `window` seconds. Returns True from failed() when this failure starts a lockout."""
 def __init__(self,limit=10,window=3600):self.limit=limit;self.window=window;self.failures=[];self.until=0
 def locked(self,now=None):
  now=time.time() if now is None else now
  return now<self.until
 def failed(self,key=None,now=None):
  now=time.time() if now is None else now
  self.failures=[(t,k) for t,k in self.failures if now-t<self.window]+[(now,key)]
  if len(self.failures)>=self.limit and not self.locked(now):
   self.until=now+self.window;self.failures=[];return True
  return False
 def refund(self,key):
  """The call identified by key gave the right PIN: drop its provisional 'started' failure."""
  for i,(t,k) in enumerate(self.failures):
   if k==key:del self.failures[i];return

def mask_number(number):
 number=str(number or '')
 return '…'+number[-4:] if len(number)>=4 else '…'
