"""Single-owner local call routing. Same-user processes are trusted."""
import json,re,uuid
from pathlib import Path

ENGINE_ALIASES={'auto':'auto','default':'auto','claude':'claude','opus':'claude','sonnet':'claude','antigravity':'antigravity','agy':'antigravity','gemini':'antigravity'}

class Router:
 def __init__(self, profile, default, name="astre"):
  self.path=Path(profile)/'routes.json'
  self.routes=json.loads(self.path.read_text()) if self.path.exists() else {name:{'session':default,'voice':'alba'}}
  self.selected=next(iter(self.routes));self.generation=0;self.pending={}
 def _save(self):
  tmp=self.path.with_name('routes-'+uuid.uuid4().hex+'.tmp');tmp.write_text(json.dumps(self.routes,indent=1));tmp.chmod(0o600);tmp.replace(self.path)
 def switch(self,name):
  if name not in self.routes:raise ValueError('Unknown Wolt; register its verified session first.')
  self.selected=name;self.generation+=1
  for future in self.pending.values():
   if not future.done():future.cancel()
  self.pending.clear()
  return self.status()
 def status(self):
  r=self.routes[self.selected]
  return {'wolt':self.selected,'session':r['session'],'voice':r['voice'],'engine':r.get('engine') or 'auto','generation':self.generation,'wolts':list(self.routes),'engines':{k:v.get('engine') or 'auto' for k,v in self.routes.items()}}
 def set_engine(self,engine,name=None):
  target=name or self.selected
  if target not in self.routes:raise ValueError('Unknown Wolt; register its verified session first.')
  norm=ENGINE_ALIASES.get(str(engine or '').strip().lower())
  if not norm:raise ValueError('engine: auto, claude, or antigravity')
  if norm=='auto':self.routes[target].pop('engine',None)
  else:self.routes[target]['engine']=norm
  self._save()
  return self.status()
 def add(self,name,session,voice):
  if not re.fullmatch('[a-z][a-z0-9-]*',name) or not re.fullmatch('[a-zA-Z0-9_-]+',session):raise ValueError('Invalid name or session')
  if not re.fullmatch('[a-z][a-z0-9_-]*',voice):raise ValueError('Invalid voice')
  if name==self.selected and name in self.routes and self.routes[name]['session']!=session:raise ValueError('Cannot replace selected session; switch away first')
  prev=self.routes.get(name,{});keep={k:prev[k] for k in ('engine','lodge') if prev.get(k)}
  self.routes[name]={'session':session,'voice':voice,**keep}
  self._save()
 def reply(self,turn,text):
  future=self.pending.get(turn)
  if future is None or future.done():raise ValueError('Turn expired or switched away')
  future.set_result(text[:1200])

def control_path(profile):
 import hashlib
 p=Path(profile).resolve()
 # macOS Unix socket paths are limited to roughly 104 bytes.
 base=p
 while len(str(base).encode())>65:base=base.parent
 return base/('.voice-'+hashlib.sha256(str(p).encode()).hexdigest()[:16]+'.sock')
