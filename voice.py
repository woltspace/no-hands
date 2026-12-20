"""Local CLI: status, add, switch, reply, hangup, voice. Reply/goodbye text is read from stdin."""
import argparse,json,socket,sys
from pathlib import Path
from routing import control_path

def _tcp_target(profile):
 # Docker lodge: a containerised Wolt reaches the Mac bridge over loopback TCP.
 cfg=Path(profile)/'control-tcp.json'
 if not cfg.exists():return None
 c=json.loads(cfg.read_text());token=(Path(profile)/'control-token').read_text().strip()
 host='host.docker.internal' if Path('/.dockerenv').exists() else '127.0.0.1'
 return (host,int(c['port'])),token

def call(profile,request,timeout=5):
 try:
  sock=socket.socket(socket.AF_UNIX);sock.settimeout(timeout);sock.connect(str(control_path(profile)))
 except OSError:
  target=_tcp_target(profile)
  if target is None:raise
  sock=socket.create_connection(target[0],timeout=timeout);request={**request,'token':target[1]}
 with sock:
  sock.sendall(json.dumps(request).encode()+b'\n')
  data=b''
  while not data.endswith(b'\n'):
   part=sock.recv(4096)
   if not part:raise RuntimeError('Control connection closed')
   data+=part
  result=json.loads(data)
  if 'error' in result:raise RuntimeError(result['error'])
  return result

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--profile',required=True)
 s=p.add_subparsers(dest='action',required=True);s.add_parser('status')
 a=s.add_parser('add');a.add_argument('name');a.add_argument('session');a.add_argument('--voice',required=True)
 a=s.add_parser('switch');a.add_argument('name')
 a=s.add_parser('music');a.add_argument('mode',choices=['play','off','on','next','volume']);a.add_argument('value',nargs='?')
 a=s.add_parser('reply');a.add_argument('turn')
 s.add_parser('outbound',help='Place an owner-approved call (mode booking or question); card JSON on stdin')
 s.add_parser('hangup',help='End the current call; optional goodbye text on stdin, spoken first')
 a=s.add_parser('voice',help='This call only: paid (ElevenLabs, language auto) or free (local) voice');a.add_argument('tier',choices=['paid','free'])
 a=s.add_parser('engine',help='Pin a route to claude, antigravity (agy), or auto (most recent session)');a.add_argument('engine',choices=['claude','opus','sonnet','antigravity','agy','gemini','auto','default']);a.add_argument('--wolt',dest='name',default=None)
 a=p.parse_args();request=vars(a).copy();profile=request.pop('profile')
 if a.action=='music':
  value=request.pop('value')
  if a.mode=='play':request['source']=value
  elif a.mode=='volume':request['volume']=float(value) if value is not None else None
 if a.action=='reply':request['text']=sys.stdin.read(1201)
 if a.action=='outbound':request['card']=json.loads(sys.stdin.read(8192))
 if a.action=='hangup':request['text']='' if sys.stdin.isatty() else sys.stdin.read(1201)
 try:print(json.dumps(call(profile,request,30 if a.action=='outbound' else 5)))
 except (OSError,RuntimeError) as e:p.exit(1,str(e)+'\n')
if __name__=='__main__':main()
