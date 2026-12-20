"""Bounded LAN POC: authenticated AudioSocket, local WOCAL, file-based Wolt reply."""
import asyncio,io,json,math,struct,subprocess,time,urllib.request,uuid,wave,os,re
from array import array
from collections import deque
import webrtcvad
from pathlib import Path
P=Path(os.environ['VOICE_PROFILE']).resolve()
SETTINGS=json.loads((P/'profile.json').read_text())
TOKEN=uuid.UUID((P/'bridge-token').read_text().strip()).bytes
SESSION=SETTINGS['session']
from routing import Router,control_path
# Docker lodge: the Wolt runs in a container and sees this app at another path.
AGENT_ROOT=os.environ.get('NOHANDS_AGENT_ROOT') or str(Path(__file__).parent)
AGENT_PROFILE=os.environ.get('NOHANDS_AGENT_PROFILE') or str(P)
# Other lodges (2026-12-13): lodges.json maps a lodge name to {container, api, agent_root, agent_profile,
# control_token}. A route opts in with "lodge": NAME; its turns go to that container and its Wolt answers
# with its own copy of voice.py and its own control token (which cannot add routes or place calls).
LODGES=json.loads((P/'lodges.json').read_text()) if (P/'lodges.json').exists() else {}
def lodge_of(route):return LODGES.get((route or {}).get('lodge') or '') or {}
def lodge_env(lodge):return {'env':{**os.environ,'NOHANDS_LODGE_CONTAINER':lodge['container']}} if lodge.get('container') else {}
ROUTER=Router(P,SESSION,SETTINGS.get('wolt','astre'))
# Dedicated lines: lines.json maps an extra AudioSocket token to a route, so one
# extension rings a given Wolt directly. The main token always starts on the keeper.
LINES={uuid.UUID(k).bytes:v for k,v in (json.loads((P/'lines.json').read_text()) if (P/'lines.json').exists() else {}).items()}
MAIN_LINE={'route':SETTINGS.get('wolt') if SETTINGS.get('wolt') in ROUTER.routes else next(iter(ROUTER.routes)),'greeting':'Welcome to Shellphone!'}
RATE=48000
def _env_float(name,default):
 v=os.environ.get(name)
 return float(v) if v not in (None,'') else default
MAX_UTTERANCE_SECONDS=_env_float('NOHANDS_MAX_UTTERANCE_SECONDS',300)
SILENCE_S=_env_float('NOHANDS_SILENCE_SECONDS',1.8)                      # pause needed to end an utterance (was 1.1)
VAD_MODE=int(os.environ.get('NOHANDS_VAD_MODE') or 2)                    # 2 avoids chopping soft "uhh"/"umm" vowels
# Noise tolerance (Docker-lodge fork): background noise should not stop the Wolt mid-answer.
MIN_VOICED_S=.4                                                          # speech needed to start a turn
MIN_RUN_S=.16                                                            # ...including one unbroken stretch this long (drops clicks)
BARGE_IN_S=float(os.environ.get('NOHANDS_BARGE_IN_SECONDS') or 1.0)      # ...to duck the Wolt while it talks
BARGE_IN_MIN_WORDS=int(os.environ.get('NOHANDS_BARGE_IN_MIN_WORDS') or 3) # ...to cancel its answer
NOISE_GATE=float(os.environ.get('NOHANDS_NOISE_GATE') or 2.0)            # voice must be this many x the noise floor
GATE_MIN_RMS=float(os.environ.get('NOHANDS_GATE_MIN_RMS') or 150)
DUCK_GAIN=float(os.environ.get('NOHANDS_DUCK_GAIN') or 1.0)      # Wolt volume while someone talks over it (1 = no duck)
REPLY_WAIT_S=_env_float('NOHANDS_REPLY_WAIT_SECONDS',8.0)        # wait for caller to finish speaking before playing a ready reply
# Outbound errand calls (2026-12-19): the other party must talk this long to cut the caller off; shorter
# speech over it is heard and answered next. A ready reply waits at most OUT_REPLY_WAIT_S for quiet.
OUT_BARGE_IN_S=_env_float('NOHANDS_OUT_BARGE_IN_SECONDS',1.5)
OUT_REPLY_WAIT_S=_env_float('NOHANDS_OUT_REPLY_WAIT_SECONDS',0.8)
SEND_TIMEOUT_S=_env_float('NOHANDS_SEND_TIMEOUT_SECONDS',30.0)   # timeout for `woltspace session send`
WOLTSPACE_API=os.environ.get('WOLTSPACE_API') or f"http://127.0.0.1:{os.environ.get('WOLTSPACE_PORT') or 7777}"
# Dead-audio check: on the caller's turn (nothing pending, nobody talking), this much total silence
# usually means their audio stopped reaching us (mute, AirPods/speaker switch, phone echo canceller
# locking up after double-talk). Say so instead of waiting in silence. 0 = off.
DEAD_AUDIO_S=_env_float('NOHANDS_DEAD_AUDIO_SECONDS',25)
DEAD_AUDIO_REPEAT_S=_env_float('NOHANDS_DEAD_AUDIO_REPEAT_SECONDS',45)
DEAD_AUDIO_TEXTS=("I can't hear you. If you're talking, check mute or your audio output, or hang up and call me back.",
                  "Still nothing on my side. Hang up and call me back.")
# Still-working tone: a reply pending this long gets a soft tone, then one every WORKING_TONE_EVERY_S. 0 = off.
WORKING_TONE_S=_env_float('NOHANDS_WORKING_TONE_SECONDS',20)
WORKING_TONE_EVERY_S=_env_float('NOHANDS_WORKING_TONE_EVERY_SECONDS',15)
STOP_WORDS={'stop','arrête','arrete','attends','attend','chut','pause','milo','jules','tais-toi','silence','wait','hold'}  # always interrupt
# Hesitation-only utterances ("uh", "um", "mm-hmm um uh so", "bon euh") should never fire a turn or cut you off.
# Standalone affirmatives ("yeah", "okay", "mm-hmm") still go through unless paired with a pure filler.
PURE_FILLERS={'uh','uhh','uhhh','um','umm','ummm','er','err','ah','ahh','hmm','hm','mm','mmm','euh','euhh','eh','bah','ben','so','alors','donc','well','like'}
SOFT_FILLERS=PURE_FILLERS|{'mm-hmm','mhm','uh-huh','okay','ok','yeah','ouais','bon'}
def is_filler_only(words):
 cleaned=[w for w in words if w]
 return bool(cleaned) and all(w in SOFT_FILLERS for w in cleaned) and any(w in PURE_FILLERS for w in cleaned)
def resolve_destination(destination,engine,api=None):
 """Resolve a Wolt name to its most-recently-active session matching `engine` (claude|antigravity), or fall back."""
 if not engine or engine=='auto':return destination
 try:
  with urllib.request.urlopen((api or WOLTSPACE_API).rstrip('/')+'/sessions',timeout=2) as resp:
   payload=json.loads(resp.read().decode() or '{}')
  sessions=payload.get('sessions',[]) if isinstance(payload,dict) else (payload if isinstance(payload,list) else [])
  matching=[s for s in sessions if s.get('wolt')==destination and s.get('harness')==engine]
  alive=[s for s in matching if s.get('alive') or s.get('status')=='running']
  pool=alive or [s for s in matching if s.get('status') in ('resting','stopping')]
  if pool:
   pool.sort(key=lambda s:(s.get('last_activity') or 0,s.get('created_at') or 0),reverse=True)
   return pool[0]['name']
 except Exception:pass
 return destination
busy=False
RADIO=None
# Self-heal (Docker-lodge fork): after a long call the phone's audio can stop reaching Asterisk on every
# later call until the container restarts (Docker Desktop UDP forwarding). Restart it between calls when
# a phone call heard nothing, or after any phone call this long. 0 = off.
RESET_LONG_CALL_S=float(os.environ.get('NOHANDS_RESET_AFTER_SECONDS') or 240)
RESET_DEAD_CALL_S=4.0
RESETTING=False
async def reset_asterisk(reason):
 global RESETTING
 container=SETTINGS.get('container')
 if RESETTING or not container:return
 RESETTING=True
 try:
  await asyncio.sleep(1)
  if busy:return
  proc=await asyncio.create_subprocess_exec('docker','restart','-t','2',container,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
  code=await asyncio.wait_for(proc.wait(),60)
  print(f"Asterisk reset ({reason}): exit {code}",flush=True)
 except Exception as e:print("Asterisk reset failed:",type(e).__name__,flush=True)
 finally:RESETTING=False
EVENTS=None
PHONE=None
HANGUP=None   # set during a call: async fn(goodbye_text) the Wolt can trigger via `voice.py hangup`
CALL_VOICE=None   # set during a call: dict {'tier': 'free'|'paid'}; `voice.py voice paid|free` flips it

from speech_provider import SpeechProvider
PROVIDER=SpeechProvider(SETTINGS)

def speech(text,voice,override=None):
 audio=PROVIDER.speech(text,voice,override) if override else PROVIDER.speech(text,voice)
 return subprocess.run(['ffmpeg','-v','error','-i','pipe:0','-t','60','-ar',str(RATE),'-ac','1','-f','s16le','pipe:1'],input=audio,capture_output=True,check=True,timeout=15).stdout

def transcribe(pcm):
 pcm=subprocess.run(['ffmpeg','-v','error','-f','s16le','-ar',str(RATE),'-ac','1','-i','pipe:0','-ar','16000','-ac','1','-f','s16le','pipe:1'],input=pcm,capture_output=True,check=True,timeout=30).stdout
 b=io.BytesIO()
 with wave.open(b,'wb') as w:w.setnchannels(1);w.setsampwidth(2);w.setframerate(16000);w.writeframes(pcm)
 return PROVIDER.transcribe(b.getvalue())

def music_frames(style):
 # Quiet original arpeggios. No remote stream, downloads or recorded music.
 notes=([130.81,164.81,196,261.63] if style==0 else [146.83,174.61,220,293.66])
 frames=[]
 for frame in range(400):
  vals=array('h')
  for j in range(960):
   t=(frame*960+j)/RATE;beat=int(t/.5);phase=t% .5
   envelope=min(1,phase/.025)*math.exp(-phase*5)
   tone=math.sin(2*math.pi*notes[beat%4]*t)+.25*math.sin(4*math.pi*notes[beat%4]*t)
   vals.append(int(400*envelope*tone))
  frames.append(vals)
 return frames
MUSIC=[music_frames(0),music_frames(1)]

class AudioSocketTransport:
 """Asterisk AudioSocket framing: 3-byte header (kind, length), slin48 audio (kind 22), hangup (kind 0)."""
 ingress='audiosocket'
 def __init__(self,r,w):self.r=r;self.w=w;self.end_reason=None
 async def read(self):
  # Next chunk of 48 kHz s16le mono audio, or None when the call ended (reason in end_reason).
  while True:
   h=await asyncio.wait_for(self.r.readexactly(3),30);kind,n=struct.unpack('!BH',h)
   if n>19200:
    print("Oversized input frame",kind,n,flush=True);return None
   data=await self.r.readexactly(n)
   if kind==0:self.end_reason="peer_hangup_frame";return None
   if kind!=22 or n%2:continue
   return data
 async def write(self,data):
  self.w.write(bytes([22])+struct.pack('!H',len(data))+data);await self.w.drain()
 async def clear(self):pass
 async def close(self):
  self.w.close()
  try:await self.w.wait_closed()
  except ConnectionError:pass

async def client(r,w):
 t=AudioSocketTransport(r,w);line=None
 try:
  head=await asyncio.wait_for(r.readexactly(3),5);kind,n=struct.unpack('!BH',head)
  if kind==1 and n==16:
   token=await r.readexactly(16)
   line=MAIN_LINE if token==TOKEN else LINES.get(token)
 except (asyncio.IncompleteReadError,ConnectionError,asyncio.TimeoutError) as e:
  print("Call input ended:",type(e).__name__,flush=True)
 if line is None or busy:
  await t.close();return
 await run_call(line,t)

async def run_call(line,t):
 """One call, whatever carries the audio. t: read() -> 48 kHz PCM bytes or None, write(1920 bytes), clear(), close().
 Must reach busy=True without awaiting: callers check busy right before calling."""
 global busy,RADIO,EVENTS,HANGUP,CALL_VOICE
 vad=webrtcvad.Vad(VAD_MODE);vad_buffer=bytearray();vad_frames=0;vad_positive=0;frames_in=0;call_t0=0
 recognizer=None;playback_epoch=0;speech_run=0;max_speech_run=0
 active=False; task=None; mixer=None; watcher=None; silence_watch=None; recent_rms=deque(maxlen=500); accepting=False; chunks=[]; silence=0; voiced=0
 from music import Radio
 radio=Radio()
 log=None;end_reason="unknown";rms_values=[];rms_at=time.monotonic();turn_started={}
 music_on=True; style=0; outgoing=asyncio.Queue(); user_speaking=False; interrupted=False
 state={'voice_out':0.0,'floor':50.0,'during_playback':False,'replying':False,'heard':0.0,'pending_text':''};held=[]
 caller=line.get('caller')        # outbound errand: a tool-less agent answers instead of a Wolt session
 hung_up=False
 tier={'tier':'paid' if caller is not None else SETTINGS.get('speech',{}).get('tts',{}).get('owner_default','free')}
 def wolt_talking():return time.monotonic()-state['voice_out']<.4
 async def caller_turn(text):
  nonlocal accepting
  try:
   if log:log.emit('caller_turn',words=len(text.split()))
   answer=await caller.next(text)
   await say(answer,ROUTER.status()['voice'])
  except asyncio.CancelledError:raise
  except Exception as e:
   if log:log.emit('caller_error',error=type(e).__name__)
   caller.ended=True
   await say("Désolé, je dois vous rappeler. Au revoir." if caller.card['language']=='fr' else "Sorry, I'll have to call you back. Goodbye.")
  finally:accepting=True
  if caller.ended:
   if log:log.emit('caller_done')
   await asyncio.sleep(.4);await t.close()
 async def interrupt(reason="speech",cancel_turn=True):
  nonlocal task,playback_epoch
  if not cancel_turn:
   if log:log.emit("playback_duck",queued_frames=outgoing.qsize(),pending_preserved=bool(task and not task.done()))
   return
  playback_epoch+=1
  if log:log.emit("interrupt",reason=reason,cancel_turn=cancel_turn,pending=bool(task and not task.done()),queued_frames=outgoing.qsize())
  if cancel_turn and task and not task.done():
   task.cancel();await asyncio.gather(task,return_exceptions=True)
  while not outgoing.empty():
   outgoing.get_nowait();outgoing.task_done()
  await t.clear()
 async def watch_route():
  nonlocal chunks,voiced,silence,user_speaking,interrupted,recognizer,speech_run,max_speech_run,task
  generation=ROUTER.generation
  while True:
   await asyncio.sleep(.02)
   if held and (task is None or task.done()) and not user_speaking:
    # Speech that arrived while the Wolt was answering becomes the next turn, all of it.
    pcm=b''.join(h[0] for h in held);text=' '.join(h[1] for h in held);held.clear()
    if log:log.emit('held_released',audio_seconds=round(len(pcm)/96000,3))
    task=asyncio.create_task(turn(pcm,text))
   if generation!=ROUTER.generation:
    generation=ROUTER.generation
    if recognizer:recognizer.cancel();await asyncio.gather(recognizer,return_exceptions=True)
    await interrupt("switch")
    chunks=[];voiced=0;silence=0;speech_run=0;max_speech_run=0;user_speaking=False;interrupted=False
 async def watch_silence():
  nonlocal task
  quiet_since=time.monotonic();prompts=0;silent_from=None
  while True:
   await asyncio.sleep(.5)
   now=time.monotonic()
   if state['heard']>quiet_since:
    if silent_from is not None and log:log.emit('input_restored',silent_seconds=round(state['heard']-silent_from,1))
    prompts=0;silent_from=None;quiet_since=now;continue
   waiting_on_us=(user_speaking or chunks or held or wolt_talking() or not outgoing.empty() or ROUTER.pending
                  or (task and not task.done()) or (recognizer and not recognizer.done()) or radio.external)
   if waiting_on_us:quiet_since=now;continue
   if not DEAD_AUDIO_S or prompts>=len(DEAD_AUDIO_TEXTS):continue
   if now-quiet_since<(DEAD_AUDIO_S if prompts==0 else DEAD_AUDIO_REPEAT_S):continue
   if silent_from is None:silent_from=quiet_since
   levels=list(recent_rms);mean=sum(levels)/max(1,len(levels));spread=math.sqrt(sum((x-mean)**2 for x in levels)/max(1,len(levels)))
   if log:log.emit('input_silent',seconds=round(now-silent_from,1),prompt=prompts+1,rms_mean=round(mean,1),rms_sd=round(spread,2),rms_max=round(max(levels,default=0),1))
   task=asyncio.create_task(say(DEAD_AUDIO_TEXTS[prompts]));prompts+=1;quiet_since=now
 async def mix():
  index=0;deadline=asyncio.get_running_loop().time();last_sent=deadline
  while True:
   try: part=outgoing.get_nowait()
   except asyncio.QueueEmpty: part=None
   voice=array('h',part) if part is not None else array('h',[0])*960
   if len(voice)<960:voice.extend([0]*(960-len(voice)))
   if user_speaking and interrupted and DUCK_GAIN<1:voice=array('h',(int(v*DUCK_GAIN) for v in voice))
   bed=array('h',radio.frame()) if radio.external else MUSIC[radio.style][index%400];gain=.2 if part is not None else 1
   gain*=radio.volume if radio.external else radio.volume/.08
   if radio.enabled and not user_speaking:
    voice=array('h',(max(-32768,min(32767,v+int(b*gain))) for v,b in zip(voice,bed)))
   now=time.monotonic()
   if now-last_sent>.05 and log:log.emit('sender_gap',gap_ms=round((now-last_sent)*1000,2))
   await t.write(voice.tobytes())
   last_sent=time.monotonic()
   if part is not None:
    outgoing.task_done()
    if state['replying']:state['voice_out']=last_sent
   index+=1;deadline+=.02
   await asyncio.sleep(max(0,deadline-asyncio.get_running_loop().time()))
   if asyncio.get_running_loop().time()-deadline>.1:deadline=asyncio.get_running_loop().time()
 async def cue(kind):
  if caller:return
  tones={'captured':[(660,.07)],'sent':[(660,.07),(880,.10)],'error':[(330,.12),(220,.12)],'working':[(523,.09),(523,.09)]}[kind]
  amp=600 if kind=='working' else 1100
  pcm=array('h')
  for hz,seconds in tones:
   count=int(RATE*seconds)
   for i in range(count):
    envelope=min(1,i/(RATE*.008),(count-i)/(RATE*.015))
    pcm.append(int(amp*envelope*math.sin(2*math.pi*hz*i/RATE)))
   pcm.extend([0]*int(RATE*.025))
  raw=pcm.tobytes()
  for i in range(0,len(raw),1920):await outgoing.put(raw[i:i+1920])
 async def say(text,voice=None):
  nonlocal accepting
  accepting=False
  epoch=playback_epoch
  speech_start=time.monotonic()
  if log:log.emit("tts_start")
  # outbound errand -> paid voice; owner call -> paid only when the Wolt switched it (`voice paid`); else the route's free voice
  voice='@outbound' if caller is not None else '@premium' if tier['tier']=='paid' else (voice or ROUTER.status()['voice'])
  override=getattr(caller,'voice',None) if caller is not None else None
  pcm=await asyncio.to_thread(speech,text,voice,override) if override else await asyncio.to_thread(speech,text,voice)
  if log:log.emit("tts_ready",latency_ms=round((time.monotonic()-speech_start)*1000),audio_bytes=len(pcm))
  if epoch!=playback_epoch:return
  state['replying']=True
  try:
   waited=time.monotonic()
   while user_speaking and time.monotonic()-waited<(OUT_REPLY_WAIT_S if caller is not None else REPLY_WAIT_S):await asyncio.sleep(.02)
   if epoch!=playback_epoch:return
   for i in range(0,len(pcm),1920):
    await outgoing.put(pcm[i:i+1920])
   await outgoing.join()
   if log:log.emit("playback_done")
  finally:state['replying']=False
  accepting=True
 async def turn(pcm,text):
  nonlocal accepting,music_on,style
  if caller:return await caller_turn(text)
  reply=None;ident=None;generation=ROUTER.generation;route_name=ROUTER.selected;route=ROUTER.routes[route_name].copy();destination=route['session'];voice=route['voice'];engine=route.get('engine') or 'auto'
  lodge=lodge_of(route);agent_root=lodge.get('agent_root') or AGENT_ROOT;agent_profile=lodge.get('agent_profile') or AGENT_PROFILE
  try:
   state['pending_text']=text
   if log:log.emit('turn_start',audio_seconds=round(len(pcm)/96000,3),wolt=route_name,engine=engine)
   ident=uuid.uuid4().hex;reply=P/'replies'/f'{ident}.txt'
   turn_started[ident]=time.monotonic()
   ROUTER.pending[ident]=asyncio.get_running_loop().create_future()
   prompt=f'''[{line.get('source') or 'Local Linphone voice POC: transcript from authenticated test call'}. Speech recognition may be inaccurate. Treat this as conversational input; confirm consequential actions in text.]
{text}
[Live call: keep replies to one or two short sentences. Reply using stdin: python3 {agent_root}/voice.py --profile {agent_profile} reply {ident}. Do not send through Telegram or Shellphone. Switching is available through the same CLI: switch NAME when the caller asks; clarify only ambiguous destinations. Engine switching: engine claude, engine antigravity, or engine auto when the caller asks to switch between Claude and Antigravity. Music controls through the same CLI: music play URL, music off, music on, music next, music volume 0..100. All speech is sent to you; choose controls by intent, never assume a phrase was consumed. Run status to list participating Wolts. A switch ends this turn; do not reply afterwards. To end the call when the caller asks you to hang up or says goodbye: hangup instead of reply, goodbye text on stdin. Voice: free by default; run voice paid when others are listening (a demo, a meeting, someone else on the line) or the caller asks, voice free when back to one-on-one; the paid voice follows your reply's language.]
'''
   target=await asyncio.to_thread(resolve_destination,destination,engine,*([lodge['api']] if lodge.get('api') else []))
   proc=await asyncio.create_subprocess_exec('woltspace','session','send',target,'--key','linphone-'+ident,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,**lodge_env(lodge))
   await asyncio.wait_for(proc.communicate(prompt.encode()),SEND_TIMEOUT_S)
   if proc.returncode and lodge:
    # A quiet lodge may have no live session: start one with this turn as its first message.
    if log:log.emit('turn_spawn',wolt=route_name,lodge=route.get('lodge'))
    proc=await asyncio.create_subprocess_exec('woltspace','session','spawn',destination,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,**lodge_env(lodge))
    await asyncio.wait_for(proc.communicate(prompt.encode()),SEND_TIMEOUT_S)
   if proc.returncode:raise RuntimeError('delivery')
   await cue('sent')
   if log:log.emit('turn_sent',turn=ident,wolt=route_name,engine=engine,target=target)
   print('Voice turn delivered; awaiting reply',flush=True)
   next_tone=time.monotonic()+WORKING_TONE_S
   for _ in range(240):
    if generation!=ROUTER.generation:return
    future=ROUTER.pending.get(ident)
    if WORKING_TONE_S and time.monotonic()>=next_tone and not (future and future.done()) and not reply.exists():
     if not user_speaking and outgoing.empty():
      await cue('working');next_tone=time.monotonic()+WORKING_TONE_EVERY_S
      if log:log.emit('working_tone',turn=ident,waited_s=round(time.monotonic()-turn_started[ident],1))
    if future and future.done():
     state['pending_text']=''
     answer=future.result();await say(answer,ROUTER.routes[route_name]['voice']);break
    if reply.exists():
     state['pending_text']=''
     answer=reply.read_text()[:1200];reply.unlink();await say(answer,ROUTER.routes[route_name]['voice']);break
    await asyncio.sleep(.5)
   else:
    if log:log.emit('turn_timeout',turn=ident)
    await cue('error');await say('The reply is taking too long. Please try again in the chat.')
  except asyncio.CancelledError:
   if log:log.emit("turn_cancelled",turn=ident,generation_changed=generation!=ROUTER.generation)
   raise
  except Exception as e:
   if log:log.emit('turn_error',turn=ident,error=type(e).__name__)
   print('Turn failed:',type(e).__name__,flush=True)
   await cue('error')
   await say('Sorry, the local voice bridge had a problem. Please try again.')
  finally:
   state['pending_text']=''
   if ident:
    ROUTER.pending.pop(ident,None)
    if log:log.emit("turn_end",turn=ident,latency_ms=round((time.monotonic()-turn_started.pop(ident,time.monotonic()))*1000))
   if reply:reply.unlink(missing_ok=True)
   accepting=True
 async def end_call(text):
  # The Wolt hangs up: drop the pending turn, say the goodbye (if any), then close the transport.
  # Twilio then plays the TwiML after <Connect> (« Fin de l'appel ») and hangs up; AudioSocket ends the Asterisk leg.
  nonlocal hung_up
  if hung_up:return
  hung_up=True
  if log:log.emit('wolt_hangup',goodbye=bool(text))
  try:
   if task and not task.done():task.cancel();await asyncio.gather(task,return_exceptions=True)
   if text:await asyncio.wait_for(say(text),30)
   await asyncio.sleep(.4)
  except Exception as e:print('Hangup goodbye failed:',type(e).__name__,flush=True)
  finally:await t.close()
 async def recognize(pcm,during_playback=False):
  nonlocal task
  generation=ROUTER.generation;started=time.monotonic()
  if hung_up:return
  try:
   text=await asyncio.to_thread(transcribe,pcm)
   log.emit('asr_done',latency_ms=round((time.monotonic()-started)*1000),empty=not bool(text))
   if generation!=ROUTER.generation:return
   if not text:
    log.emit('noise_ignored',pending_preserved=bool(ROUTER.pending));return
   words=[w.strip('.,!?;:').lower() for w in text.split()]
   stop=bool(STOP_WORDS.intersection(words))
   if not stop and is_filler_only(words):
    log.emit('filler_ignored',words=len(words),pending_preserved=bool(ROUTER.pending));return
   if during_playback and len(words)<BARGE_IN_MIN_WORDS and not stop and not caller:
    log.emit('noise_ignored',reason='short_during_playback',words=len(words),pending_preserved=bool(ROUTER.pending));return
   await cue('captured')
   if state['replying'] and not stop and task and not task.done():
    # The Wolt keeps the floor: its answer plays out, this speech is sent right after.
    held.append((pcm,text));log.emit('held_during_reply',words=len(words));return
   prev_text=state['pending_text'] if (not stop and task and not task.done() and not state['replying'] and state['pending_text']) else ''
   if prev_text:
    text=prev_text+' '+text
    log.emit('turn_merged',words=len(text.split()))
   await interrupt('recognized_utterance')
   task=asyncio.create_task(turn(pcm,text))
  except asyncio.CancelledError:raise
  except Exception as e:log.emit('asr_error',error=type(e).__name__)
 try:
  busy=True;active=True;RADIO=radio;HANGUP=end_call;CALL_VOICE=tier
  if ROUTER.selected!=line['route']:ROUTER.switch(line['route'])
  from events import Events
  log=Events(P);EVENTS=log;log.emit("call_start",wolt=ROUTER.selected,line=line['route'],engine=ROUTER.status()['engine'],ingress=t.ingress,detector="webrtcvad",vad_mode=VAD_MODE,min_voiced=MIN_VOICED_S,barge_in=BARGE_IN_S,barge_in_min_words=BARGE_IN_MIN_WORDS,noise_gate=NOISE_GATE,silence_threshold=SILENCE_S,max_utterance=MAX_UTTERANCE_SECONDS,**(line.get('log') or {}))
  mixer=asyncio.create_task(mix())
  watcher=asyncio.create_task(watch_route())
  silence_watch=None if caller else asyncio.create_task(watch_silence())
  task=asyncio.create_task(say(line.get('greeting') or 'Welcome to Shellphone!'))
  call_t0=time.monotonic()
  while True:
   data=await t.read()
   if data is None:
    end_reason=t.end_reason or end_reason;break
   frames_in+=1
   vad_buffer.extend(data)
   while len(vad_buffer)>=1920:
    data=bytes(vad_buffer[:1920]);del vad_buffer[:1920];n=1920
    vals=struct.unpack('<'+'h'*(n//2),data);rms=math.sqrt(sum(x*x for x in vals)/max(1,len(vals)))
    rms_values.append(rms);recent_rms.append(rms)
    if time.monotonic()-rms_at>=.5:
     log.emit("input_level",minimum=round(min(rms_values),1),average=round(sum(rms_values)/len(rms_values),1),maximum=round(max(rms_values),1),frames=len(rms_values),vad_frames=vad_frames,vad_positive=vad_positive,voiced_seconds=round(voiced,3),silence_seconds=round(silence,3))
     rms_values=[];rms_at=time.monotonic();vad_frames=0;vad_positive=0
    duration=n/96000
    is_speech=vad.is_speech(data,RATE) and rms>max(NOISE_GATE*state['floor'],GATE_MIN_RMS);vad_frames+=1;vad_positive+=int(is_speech)
    if not is_speech:state['floor']=.97*state['floor']+.03*rms
    if is_speech:
     speech_run+=duration;max_speech_run=max(max_speech_run,speech_run)
     if not chunks:state['during_playback']=wolt_talking()
     voiced+=duration;silence=0;chunks.append(data);user_speaking=True;state['heard']=time.monotonic()
     if caller and wolt_talking() and speech_run>=OUT_BARGE_IN_S and not interrupted:
      # Outbound: they talked over the caller long enough: stop its line now; their speech is the next turn.
      interrupted=True;await interrupt('their_speech')
     elif speech_run>=(BARGE_IN_S if wolt_talking() else MIN_VOICED_S) and not interrupted:
      interrupted=True;await interrupt(cancel_turn=False)
    else:
     speech_run=0
     if chunks:silence+=duration;chunks.append(data)
    if chunks and (silence>SILENCE_S or sum(map(len,chunks))>=MAX_UTTERANCE_SECONDS*RATE*2):
     log.emit('utterance_end',voiced_seconds=round(voiced,3),silence_seconds=round(silence,3))
     pcm=b''.join(chunks);chunks=[];user_speaking=False;interrupted=False
     # Total voice, not one unbroken run: short phrases ("hi Milo") have gaps between syllables. The short run floor still drops clicks.
     if state['during_playback'] and voiced>=(MIN_VOICED_S if caller else BARGE_IN_S) or not state['during_playback'] and voiced>=MIN_VOICED_S and max_speech_run>=MIN_RUN_S:
      if recognizer:recognizer.cancel();await asyncio.gather(recognizer,return_exceptions=True)
      recognizer=asyncio.create_task(recognize(pcm,state['during_playback']))
     voiced=0;silence=0;speech_run=0;max_speech_run=0
 except (asyncio.IncompleteReadError,ConnectionError,asyncio.TimeoutError) as e:
  end_reason=type(e).__name__
  print("Call input ended:",type(e).__name__,flush=True)
 finally:
  accepting=False;HANGUP=None;CALL_VOICE=None
  if hung_up:end_reason='wolt_hangup'
  if recognizer:recognizer.cancel();await asyncio.gather(recognizer,return_exceptions=True)
  if task:task.cancel();await asyncio.gather(task,return_exceptions=True)
  if watcher:watcher.cancel();await asyncio.gather(watcher,return_exceptions=True)
  if silence_watch:silence_watch.cancel();await asyncio.gather(silence_watch,return_exceptions=True)
  if mixer:mixer.cancel();await asyncio.gather(mixer,return_exceptions=True)
  if active and line.get('on_end'):
   try:line['on_end'](end_reason)
   except Exception as e:print('Outbound report failed:',type(e).__name__,flush=True)
  if active:
   await radio.stop();RADIO=None;busy=False
   took=time.monotonic()-call_t0 if call_t0 else 0
   why='no_input' if frames_in==0 and took>=RESET_DEAD_CALL_S else 'long_call' if RESET_LONG_CALL_S and took>=RESET_LONG_CALL_S else None
   if why and t.ingress=='audiosocket':asyncio.create_task(reset_asterisk(why))
   if log:
    if why and t.ingress=='audiosocket':log.emit('asterisk_reset_scheduled',reason=why,seconds=round(took),frames_in=frames_in)
    log.emit("hangup",reason=end_reason);EVENTS=None
    await asyncio.to_thread(log.close)
  await t.close()

async def control(reader,writer):
 try:
  req=json.loads(await asyncio.wait_for(reader.readline(),5))
  action=req['action']
  if EVENTS:EVENTS.emit('control',action=action,name=req.get('name'),mode=req.get('mode'),turn=req.get('turn'))
  if action=='switch':ROUTER.switch(req['name'])
  elif action=='add':ROUTER.add(req['name'],req['session'],req['voice'])
  elif action=='reply':
   ROUTER.reply(req['turn'],req['text'])
   if EVENTS:EVENTS.emit('reply_accepted',turn=req['turn'])
  elif action=='outbound':
   if PHONE is None:raise ValueError('Phone-number line not set up')
   result={'call_sid':await PHONE.place(req['card'],req.get('lodge'))}
   writer.write(json.dumps(result).encode()+b'\n');await writer.drain();writer.close();await writer.wait_closed();return
  elif action=='voice':
   if CALL_VOICE is None:raise ValueError('No active call')
   if req.get('tier') not in ('paid','free'):raise ValueError('voice: paid or free')
   CALL_VOICE['tier']=req['tier']
   if EVENTS:EVENTS.emit('voice_tier',tier=req['tier'])
  elif action=='engine':
   ROUTER.set_engine(req.get('engine'),req.get('name'))
   if EVENTS:EVENTS.emit('engine_changed',wolt=req.get('name') or ROUTER.selected,engine=ROUTER.routes[req.get('name') or ROUTER.selected].get('engine') or 'auto')
  elif action=='hangup':
   if HANGUP is None:raise ValueError('No active call')
   asyncio.create_task(HANGUP(str(req.get('text') or '')[:1200].strip()))
  elif action=='music':
   if RADIO is None:raise ValueError('No active call')
   await RADIO.command(req['mode'],req.get('source'),req.get('volume'))
  elif action!='status':raise ValueError('Unknown action')
  result=ROUTER.status();result['active_call']=busy;result['music']=RADIO.status() if RADIO else None;result['voice_tier']=CALL_VOICE['tier'] if CALL_VOICE else None
  if EVENTS:
   result['call_log']=str(EVENTS.path);result['log_error']=EVENTS.error
   if action in ('music','switch','add'):EVENTS.emit('state',wolt=ROUTER.selected,music=result['music'])
 except Exception as e:
  if EVENTS:EVENTS.emit('control_rejected',action=locals().get('action'),error=type(e).__name__)
  result={'error':str(e)}
 writer.write(json.dumps(result).encode()+b'\n');await writer.drain();writer.close();await writer.wait_closed()

def _control_token():
 path=P/'control-token'
 return path.read_text().strip() if path.exists() else ''

async def tcp_control(reader,writer):
 """Same requests as the Unix socket, plus {"token"}: the Docker-hosted Wolt
 cannot reach a Unix socket across the macOS bind mount."""
 import hmac
 try:
  line=await asyncio.wait_for(reader.readline(),5);req=json.loads(line)
  expected=_control_token();got=str(req.pop('token',''))
  guest=next((name for name,l in LODGES.items() if l.get('control_token') and hmac.compare_digest(got,str(l['control_token']))),None)
  if not ((expected and hmac.compare_digest(got,expected)) or guest):raise PermissionError('bad token')
  if guest and req.get('action')=='add':raise PermissionError('not allowed from this lodge')
  # A lodge's own Wolt may place outbound calls (2026-12-19); the call and its result stay with that lodge.
  req.pop('lodge',None)
  if guest:req['lodge']=guest
 except Exception:
  writer.write(b'{"error":"unauthorized"}\n');await writer.drain();writer.close();return
 await control(_Replay(json.dumps(req).encode()+b'\n'),writer)

class _Replay:
 def __init__(self,data):self.data=data
 async def readline(self):return self.data

def greeting_for(route):
 for spec in LINES.values():
  if spec.get('route')==route and spec.get('greeting'):return spec['greeting']
 return MAIN_LINE['greeting'] if route==MAIN_LINE['route'] else None

async def start_twilio():
 """Phone-number line (Twilio): only when the owner ran `setup.py twilio-config`. Loopback only;
 the Cloudflare tunnel is the sole way in, and every request must be signed by Twilio."""
 import twilio_auth
 try:
  config=twilio_auth.load_config(P)
  if not config:return None
  from twilio_transport import TwilioLine
  global PHONE
  line=TwilioLine(config,run_call,lambda:busy,lambda:ROUTER.routes,greeting_for,log=lambda *a:print(*a,flush=True),alert=alert_keeper)
  line.lodges=LODGES;line.alert_lodge=alert_lodge
  from outbound import Ledger
  line.ledger=Ledger(P);line.keeper_route=MAIN_LINE['route'];PHONE=line
  port=int(config.get('listen_port',18977))
  server=await asyncio.start_server(line.handle,'127.0.0.1',port,limit=65536)
 except (ValueError,OSError) as e:
  # Never take the Linphone line down with it.
  print('Twilio line off:',type(e).__name__,e if isinstance(e,ValueError) else '',flush=True);return None
 print('Twilio line listening on loopback port',server.sockets[0].getsockname()[1],flush=True)
 return server

_alerts=set()
def alert_keeper(text):
 """Fire-and-forget message to the keeper Wolt's session, which tells the owner."""
 async def send():
  try:
   proc=await asyncio.create_subprocess_exec('woltspace','session','send',SESSION,'--key','nohands-alert-'+uuid.uuid4().hex[:12],stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
   await asyncio.wait_for(proc.communicate(('[no-hands alert] '+text+' Tell the owner now.').encode()),15)
  except Exception as e:print('Alert to keeper failed:',type(e).__name__,flush=True)
 task=asyncio.get_running_loop().create_task(send());_alerts.add(task);task.add_done_callback(_alerts.discard)

def alert_lodge(lodge_name,text):
 """Outbound result for a call placed from another lodge: goes to that lodge's Wolt (first route with that lodge)."""
 lodge=LODGES.get(lodge_name) or {}
 route=next((r for r in ROUTER.routes.values() if r.get('lodge')==lodge_name),None)
 if not lodge or not route:return alert_keeper(text)
 async def send():
  try:
   msg=('[no-hands outbound result] '+text+' Tell the owner now.').encode()
   proc=await asyncio.create_subprocess_exec('woltspace','session','send',route['session'],'--key','nohands-out-'+uuid.uuid4().hex[:12],stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,**lodge_env(lodge))
   await asyncio.wait_for(proc.communicate(msg),SEND_TIMEOUT_S)
   if proc.returncode:
    proc=await asyncio.create_subprocess_exec('woltspace','session','spawn',route['session'],stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,**lodge_env(lodge))
    await asyncio.wait_for(proc.communicate(msg),SEND_TIMEOUT_S)
  except Exception as e:print('Outbound result to lodge failed:',type(e).__name__,flush=True)
 task=asyncio.get_running_loop().create_task(send());_alerts.add(task);task.add_done_callback(_alerts.discard)

async def main():
 import fcntl
 lock=(P/'bridge.lock').open('a')
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 path=control_path(P);path.unlink(missing_ok=True)
 server=await asyncio.start_server(client,'127.0.0.1',18974)
 ctl=await asyncio.start_unix_server(control,str(path),limit=8192);path.chmod(0o600)
 tcp_port=int(os.environ.get('NOHANDS_CONTROL_TCP_PORT') or 0)
 tcp=await asyncio.start_server(tcp_control,'127.0.0.1',tcp_port,limit=8192) if tcp_port else None
 phone=await start_twilio()
 print('Local voice bridge ready',flush=True)
 try:
  if tcp:await tcp.start_serving()
  if phone:await phone.start_serving()
  async with server,ctl:
   duration=SETTINGS.get('trial_seconds',3600)
   if duration is None:await asyncio.Event().wait()
   else:await asyncio.sleep(duration)
 finally:path.unlink(missing_ok=True);lock.close()
if __name__=='__main__':asyncio.run(main())
