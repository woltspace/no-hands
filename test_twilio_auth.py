"""Twilio line checks: signature algorithm, PIN hash, single-use stream tokens, lockout, mu-law codec, resamplers.
Optional cross-check against Twilio's own RequestValidator when the `twilio` package is importable."""
import math,time
from array import array
import twilio_auth as auth
import twilio_transport as tt

# Signature: algorithm from Twilio's docs (url + sorted name/value pairs, HMAC-SHA1, base64).
url='https://mycompany.com/myapp.php?foo=1&bar=2'
params=[('CallSid','CA1234567890ABCDE'),('Caller','+12349013030'),('Digits','1234'),('From','+12349013030'),('To','+18005551212')]
sig=auth.signature('12345',url,params)
assert auth.valid_signature('12345',sig,[url],params)
assert not auth.valid_signature('12345',sig,[url],params[:-1]),'dropping a param must break the signature'
assert not auth.valid_signature('54321',sig,[url],params),'wrong token must fail'
assert not auth.valid_signature('12345','',[url],params) and not auth.valid_signature('12345',None,[url],params)
assert auth.valid_signature('12345',auth.signature('12345','wss://h/twilio/stream'),['https://h/twilio/stream','wss://h/twilio/stream'])
try:
 from twilio.request_validator import RequestValidator
 assert RequestValidator('12345').compute_signature(url,dict(params))==sig,'differs from the official validator'
 print('  (cross-checked against twilio.request_validator)')
except ImportError:pass

# PIN
salt,h=auth.hash_pin('482913');cfg={'pin_salt':salt,'pin_hash':h,'stream_secret':'ab'*32}
assert auth.check_pin(cfg,'482913') and not auth.check_pin(cfg,'482914') and not auth.check_pin(cfg,'') and not auth.check_pin(cfg,'48291')
for bad in ('12345','1234567','12a456'):
 try:auth.hash_pin(bad);raise AssertionError('accepted bad PIN '+bad)
 except ValueError:pass

# PIN pass + stream tokens
assert auth.check_pin_pass(cfg,'CA1',auth.pin_pass(cfg,'CA1')) and not auth.check_pin_pass(cfg,'CA2',auth.pin_pass(cfg,'CA1'))
book=auth.TokenBook();now=time.time();exp=int(now)+120
tok=auth.stream_token(cfg,'CA1','1',exp)
assert not book.check(cfg,'CA1','2',exp,tok,now),'token bound to its line'
assert not book.check(cfg,'CA9','1',exp,tok,now),'token bound to its call'
assert book.check(cfg,'CA1','1',exp,tok,now),'valid token refused'
assert not book.check(cfg,'CA1','1',exp,tok,now),'token reused'
assert not book.check(cfg,'CA2','1',int(now)-1,auth.stream_token(cfg,'CA2','1',int(now)-1),now),'expired token accepted'
far=int(now)+3600
assert not book.check(cfg,'CA3','1',far,auth.stream_token(cfg,'CA3','1',far),now),'far-future token accepted'
assert not book.check(cfg,'CA4','1','x','y',now)

# Lockout
lock=auth.Lockout(limit=3,window=60)
assert not lock.failed(('start','A'),now) and not lock.failed(('pin','A'),now)
lock.refund(('start','A'));assert not lock.failed(('start','B'),now),'refund must free one attempt'
assert lock.failed(('start','C'),now),'third attempt must start the lockout'
assert lock.locked(now+1) and not lock.locked(now+61)
old=auth.Lockout(limit=2,window=60);old.failed('x',now-120);assert not old.failed('y',now),'attempts outside the window still counted'

# mu-law: G.711 anchor values and round trip within the codec's step size
assert tt.ULAW_DECODE[0xFF]==0 and tt.ULAW_DECODE[0x80]==32124 and tt.ULAW_DECODE[0x00]==-32124
assert tt.pcm_to_ulaw([0])==b'\xff' and tt.pcm_to_ulaw([32767])==b'\x80' and tt.pcm_to_ulaw([-32768])==b'\x00'
for s in range(-32768,32768,97):
 back=tt.ULAW_DECODE[tt.ULAW_ENCODE[s+32768]]
 assert abs(back-s)<=max(8,abs(s)*0.07),(s,back)
try:
 import audioop  # removed in Python 3.13; only checked where present
 sample=array('h',(int(12000*math.sin(i/7)) for i in range(4000))).tobytes()
 every=array('h',range(-32768,32768))
 ref=audioop.lin2ulaw(every.tobytes(),2);ours=tt.pcm_to_ulaw(every)
 off=[i for i in range(len(every)) if ref[i]!=ours[i]]
 # audioop quantizes on 14 bits; negative values at segment edges land one code step apart (both valid G.711)
 assert len(off)<=0.01*len(every) and all(abs(ref[i]-ours[i])==1 and every[i]<0 for i in off),'encoder differs from audioop'
 assert audioop.ulaw2lin(audioop.lin2ulaw(sample,2),2)==tt.ulaw_to_pcm(audioop.lin2ulaw(sample,2)).tobytes(),'decoder differs from audioop'
 print('  (cross-checked against audioop)')
except ImportError:pass

# Resamplers: 20 ms frames keep their size; a 1 kHz tone survives the round trip, 6 kHz is filtered out
up=tt.Upsampler();down=tt.Downsampler()
def tone(hz,rate,n,start=0):return array('h',(int(8000*math.sin(2*math.pi*hz*(start+i)/rate)) for i in range(n)))
out=up(tone(1000,8000,160));assert len(out)==960
frames=[down(tone(1000,48000,960,k*960)) for k in range(10)]
assert all(len(f)==160 for f in frames)
rms=lambda a:math.sqrt(sum(x*x for x in a)/len(a))
assert rms(frames[-1])>4500,'1 kHz lost in decimation'
d2=tt.Downsampler();hi=[d2(tone(6000,48000,960,k*960)) for k in range(10)]
assert rms(hi[-1])<800,'6 kHz not filtered before decimation'
print('PASS twilio auth: signature, PIN, single-use tokens, lockout, mu-law, resampling')
