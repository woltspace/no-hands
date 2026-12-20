"""Local voice prototype setup. No account login, installation, policy application or public sharing."""
import sys
import argparse,base64,ipaddress,json,os,re,secrets,shutil,socket,subprocess,time,uuid
from pathlib import Path
from http.server import HTTPServer,BaseHTTPRequestHandler
import xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parent
IMAGE='shellphone-voice:local'

def tail_ip(value):
 ip=ipaddress.ip_address(value)
 if ip.version!=4 or ip not in ipaddress.ip_network('100.64.0.0/10'):raise ValueError('Use the Tailscale IPv4 address (100.64.0.0/10).')
 return str(ip)

def profile_path(name):
 if not re.fullmatch(r'[a-z][a-z0-9-]{0,31}',name):raise ValueError('Profile name: lowercase letters, digits and hyphens, starting with a letter.')
 return ROOT/'runtime'/name

def xml_config(host,password):
 root=ET.Element('config',xmlns='http://www.linphone.org/xsds/lpconfig.xsd')
 sections={'sip':{'default_proxy':'0'},'misc':{'transient_provisioning':'1'},'auth_info_0':{'username':'voice-phone','passwd':password,'realm':'asterisk','domain':host},'proxy_0':{'reg_proxy':f'sip:{host};transport=tcp','reg_route':f'sip:{host};transport=tcp','reg_identity':f'"Shellphone voice" <sip:voice-phone@{host}>','reg_sendregister':'1','reg_expires':'600','publish':'0','push_notification_allowed':'0','remote_push_notification_allowed':'0'}}
 for name,entries in sections.items():
  sec=ET.SubElement(root,'section',name=name)
  for k,v in entries.items():ET.SubElement(sec,'entry',name=k,overwrite='true').text=v
 return ET.tostring(root,encoding='utf-8',xml_declaration=True)

def initialize(name,mac,phone,session,wolt="assistant"):
 if not re.fullmatch('[a-z][a-z0-9-]*',wolt):raise ValueError('Wolt name must be lowercase letters, digits and hyphens.')
 mac=tail_ip(mac);phone=tail_ip(phone)
 if mac==phone:raise ValueError('Device addresses must differ.')
 if not re.fullmatch(r'[a-zA-Z0-9_-]+',session):raise ValueError('Provide a verified Wolt session ID.')
 p=profile_path(name)
 if p.exists():raise ValueError('Profile exists. Choose another name; existing credentials are not overwritten.')
 os.umask(0o077);p.mkdir(parents=True,mode=0o700);(p/'config').mkdir();(p/'replies').mkdir()
 password=secrets.token_urlsafe(24);token=str(uuid.uuid4())
 settings={'name':name,'mac_ip':mac,'phone_ip':phone,'session':session,'wolt':wolt,'trial_seconds':3600,'container':'shellphone-voice-'+name}
 (p/'profile.json').write_text(json.dumps(settings,indent=2));(p/'bridge-token').write_text(token)
 (p/'credentials.json').write_text(json.dumps({'username':'voice-phone','password':password}))
 (p/'provisioning.xml').write_bytes(xml_config(mac,password))
 (p/'config/pjsip.conf').write_text(f'''[transport-tcp]
type=transport
protocol=tcp
bind=0.0.0.0:5060
external_media_address={mac}
external_signaling_address={mac}

[voice-phone]
type=endpoint
transport=transport-tcp
context=voice-test
media_address={mac}
disallow=all
allow=opus
auth=phone-auth
aors=voice-phone
direct_media=no
rtp_symmetric=yes
force_rport=yes
rewrite_contact=yes

[phone-auth]
type=auth
auth_type=userpass
username=voice-phone
password={password}

[voice-phone]
type=aor
max_contacts=1
remove_existing=yes
''')
 (p/'config/extensions.conf').write_text(f'''[voice-test]
exten => 100,1,Answer()
 same => n,Set(TIMEOUT(absolute)=300)
 same => n,Echo()
 same => n,Hangup()
exten => 101,1,Answer()
 same => n,Dial(AudioSocket/host.docker.internal:18974/{token}/c(slin48))
 same => n,Hangup()
''')
 (p/'config/rtp.conf').write_text('[general]\nrtpstart=18000\nrtpend=18009\nicesupport=no\n')
 (p/'config/modules.conf').write_text('[modules]\nautoload=yes\nnoload=chan_sip.so\nnoload=chan_alsa.so\nnoload=chan_console.so\nnoload=res_hep.so\nnoload=res_hep_pjsip.so\nnoload=res_hep_rtcp.so\nnoload=res_pjsip_refer.so\nnoload=app_voicemail_imap.so\nnoload=app_voicemail_odbc.so\n')
 ports=[{'target':5060,'published':'5060','host_ip':mac,'protocol':'tcp'}]+[{'target':n,'published':str(n),'host_ip':mac,'protocol':'udp'} for n in range(18000,18010)]
 mounts=[{'type':'bind','source':str(p/'config'/n),'target':'/etc/asterisk/'+n,'read_only':True} for n in ['pjsip.conf','extensions.conf','rtp.conf','modules.conf']]
 (p/'compose.json').write_text(json.dumps({'services':{'voice':{'image':IMAGE,'container_name':settings['container'],'ports':ports,'volumes':mounts}}},indent=2))
 (p/'policy-draft.json').write_text(json.dumps({'grants':[{'src':[phone],'dst':[mac],'ip':['tcp:5060','udp:18000-18009','tcp:18975']}]},indent=2))
 return p

def load(name):
 p=profile_path(name);return p,json.loads((p/'profile.json').read_text())

def qr(name,minutes):
 import qrcode
 p,c=load(name);data=(p/'provisioning.xml').read_bytes();token=secrets.token_urlsafe(32)
 url=f"http://{c['mac_ip']}:18975/{token}"
 class Handler(BaseHTTPRequestHandler):
  def log_message(self,*args):pass
  def do_GET(self):
   if self.client_address[0]!=c['phone_ip'] or self.path!='/'+token:self.send_error(403);return
   self.send_response(200);self.send_header('Content-Type','application/xml');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
   print('Phone fetched settings.',flush=True)
 server=HTTPServer((c['mac_ip'],18975),Handler);server.timeout=1
 qrcode.make(url).save(p/'setup-qr.png');img=base64.b64encode((p/'setup-qr.png').read_bytes()).decode()
 (p/'setup-qr.html').write_text('<!doctype html><meta name="viewport" content="width=device-width"><title>Shellphone voice setup</title><style>body{font:20px system-ui;text-align:center;padding:30px}img{width:420px;max-width:90vw}</style><h1>Scan in Linphone</h1><p>Keep Tailscale connected on your iPhone.</p><img alt="Private setup QR" src="data:image/png;base64,'+img+'"><p>Replaces the first SIP account. Keep this QR private.</p><p>Once registered, dial 100 to test audio, then 101 to speak to your Wolt.</p>')
 print('Open this LOCAL page on your Mac:',p/'setup-qr.html',flush=True)
 print(f'QR service expires in {minutes} minutes. Ctrl-C stops it.',flush=True)
 try:
  end=time.monotonic()+minutes*60
  while time.monotonic()<end:server.handle_request()
 finally:
  server.server_close()
  for n in ['setup-qr.html','setup-qr.png']:(p/n).unlink(missing_ok=True)

E164=re.compile(r'\+[1-9]\d{7,14}')

def _twilio_api(config,method,path,form=None):
 import urllib.request,urllib.parse
 url='https://api.twilio.com/2010-04-01/Accounts/'+config['account_sid']+path
 data=urllib.parse.urlencode(form).encode() if form else None
 req=urllib.request.Request(url,data=data,method=method)
 req.add_header('Authorization','Basic '+base64.b64encode(f"{config['account_sid']}:{config['auth_token']}".encode()).decode())
 with urllib.request.urlopen(req,timeout=20) as r:return json.loads(r.read())

def twilio_point(name):
 """Point the Twilio number's voice webhook at this line (https://<public_host>/twilio/voice)."""
 import twilio_auth,urllib.parse
 p=profile_path(name);c=twilio_auth.load_config(p)
 if not c:raise SystemExit('Run twilio-config first.')
 found=_twilio_api(c,'GET','/IncomingPhoneNumbers.json?PhoneNumber='+urllib.parse.quote(c['number']))
 numbers=found.get('incoming_phone_numbers') or []
 if len(numbers)!=1:raise SystemExit('That number is not on this Twilio account.')
 url=f"https://{c['public_host']}/twilio/voice?step=start"
 _twilio_api(c,'POST',f"/IncomingPhoneNumbers/{numbers[0]['sid']}.json",{'VoiceUrl':url,'VoiceMethod':'POST'})
 print('Twilio number',c['number'],'now rings',url)

def _ask_pin():
 import getpass,twilio_auth
 for _ in range(3):
  pin=getpass.getpass('Choose a 6-digit PIN (hidden): ').strip()
  if getpass.getpass('Same PIN again (hidden): ').strip()!=pin:print('They differ.');continue
  try:return twilio_auth.hash_pin(pin)
  except ValueError as e:print(e)
 raise SystemExit('No PIN set.')

def twilio_config(name):
 """Interactive, on the Mac only: secrets are typed here, stored 0600 in the profile, never printed."""
 import getpass,secrets as _s,twilio_auth
 p=profile_path(name)
 if not (p/'profile.json').exists():raise SystemExit('Create the phone profile first.')
 old=twilio_auth.load_config(p) if (p/twilio_auth.CONFIG_NAME).exists() else None
 sid=input('Twilio Account SID (starts with AC): ').strip()
 if not re.fullmatch(r'AC[0-9a-f]{32}',sid):raise SystemExit('That is not an Account SID.')
 token=getpass.getpass('Twilio Auth Token (hidden): ').strip()
 if not re.fullmatch(r'[0-9a-f]{32}',token):raise SystemExit('That is not an Auth Token (32 hex characters).')
 number=input('Your Twilio phone number, like +15145550123: ').strip()
 if not E164.fullmatch(number):raise SystemExit('Use the +1XXXXXXXXXX format.')
 allowed=[n.strip() for n in input('Your own cell number(s) allowed to call, comma separated: ').split(',') if n.strip()]
 if not allowed or not all(E164.fullmatch(n) for n in allowed):raise SystemExit('Use the +1XXXXXXXXXX format.')
 salt,pin_hash=_ask_pin()
 owner=input('Name the assistant says it calls for [the owner]: ').strip() or (old or {}).get('owner_name') or 'the owner'
 host=input('Public host [phone.example.com]: ').strip() or 'phone.example.com'
 if not re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}',host):raise SystemExit('Not a host name.')
 routes=json.loads((p/'routes.json').read_text()) if (p/'routes.json').exists() else {}
 settings=json.loads((p/'profile.json').read_text())
 lines_json=json.loads((p/'lines.json').read_text()) if (p/'lines.json').exists() else {}
 greet={v.get('route'):v.get('greeting') for v in lines_json.values()}
 keeper=settings.get('wolt') if settings.get('wolt') in routes else next(iter(routes),None)
 order=[keeper]+[r for r in routes if r!=keeper]
 lines=(old or {}).get('lines') or {str(i+1):{'route':r,'greeting':greet.get(r) or f"Hi, it's {r.capitalize()}."} for i,r in enumerate(order[:9]) if r}
 config={'account_sid':sid,'auth_token':token,'number':number,'allowed_from':allowed,'pin_salt':salt,'pin_hash':pin_hash,
         'stream_secret':(old or {}).get('stream_secret') or _s.token_hex(32),'public_host':host,
         'listen_port':(old or {}).get('listen_port',18977),'lines':lines,'owner_name':owner[:60],
         'outbound_enabled':bool((old or {}).get('outbound_enabled'))}
 twilio_auth.save_config(p,config)
 print('Saved',p/twilio_auth.CONFIG_NAME,'(only you can read it). Menu:',', '.join(f"{k}={v['route']}" for k,v in sorted(lines.items())))
 print('Allowed callers:',', '.join(twilio_auth.mask_number(n) for n in allowed))
 if input('Point the Twilio number at this line now? [Y/n] ').strip().lower() in ('','y','yes','o','oui'):twilio_point(name)
 print('Restart the phone (Stop phone, then Start phone) so the bridge opens the line.')

def twilio_outbound(name,state):
 """Errand calls by the tool-less caller: off by default. Also needs Canada ON in Twilio's voice geo permissions."""
 import twilio_auth
 p=profile_path(name);c=twilio_auth.load_config(p)
 if not c:raise SystemExit('Run twilio-config first.')
 c['outbound_enabled']=state=='on';twilio_auth.save_config(p,c)
 print('Outbound calls',state.upper()+'.','Restart the phone so the bridge reads it.'+(' Also turn Canada ON in Twilio > Voice > Geo permissions.' if state=='on' else ''))

def twilio_callerid(name,number):
 """Errand calls show this number instead of the Twilio one. It must be a Verified Caller ID on the account
 (Twilio console > Phone Numbers > Verified Caller IDs). 'off' goes back to the Twilio number."""
 import twilio_auth,urllib.parse
 p=profile_path(name);c=twilio_auth.load_config(p)
 if not c:raise SystemExit('Run twilio-config first.')
 if number=='off':
  c.pop('outbound_caller_id',None);twilio_auth.save_config(p,c)
  print('Errand calls now show the Twilio number. Restart the phone so the bridge reads it.');return
 if not E164.fullmatch(number):raise SystemExit('Use the +1XXXXXXXXXX format.')
 found=_twilio_api(c,'GET','/OutgoingCallerIds.json?PhoneNumber='+urllib.parse.quote(number))
 if not found.get('outgoing_caller_ids'):
  raise SystemExit('Twilio has not verified that number yet: Phone Numbers > Manage > Verified Caller IDs > Add, then run this again.')
 c['outbound_caller_id']=number;twilio_auth.save_config(p,c)
 print('Errand calls now show',twilio_auth.mask_number(number)+'. Restart the phone so the bridge reads it.')

def twilio_pin(name):
 import twilio_auth
 p=profile_path(name);c=twilio_auth.load_config(p)
 if not c:raise SystemExit('Run twilio-config first.')
 c['pin_salt'],c['pin_hash']=_ask_pin();twilio_auth.save_config(p,c)
 print('PIN changed. Restart the phone so the bridge reads it.')

def main():
 ap=argparse.ArgumentParser(description=__doc__);sub=ap.add_subparsers(dest='action',required=True)
 for action in ['twilio-config','twilio-point','twilio-pin']:sub.add_parser(action).add_argument('--name',default='personal')
 x=sub.add_parser('twilio-callerid');x.add_argument('number',help='+1XXXXXXXXXX (verified in Twilio) or off');x.add_argument('--name',default='personal')
 x=sub.add_parser('twilio-outbound');x.add_argument('state',choices=['on','off']);x.add_argument('--name',default='personal')
 init=sub.add_parser('init');init.add_argument('--name',default='personal');init.add_argument('--mac-ip',required=True);init.add_argument('--phone-ip',required=True);init.add_argument('--session',required=True);init.add_argument('--wolt',required=True)
 for action in ['start','stop','status','bridge','qr']:
  x=sub.add_parser(action);x.add_argument('--name',default='personal')
  if action=='qr':x.add_argument('--minutes',type=int,choices=range(1,31),default=15)
 a=ap.parse_args()
 if a.action.startswith('twilio-'):
  if a.action=='twilio-outbound':twilio_outbound(a.name,a.state);return
  if a.action=='twilio-callerid':twilio_callerid(a.name,a.number);return
  {'twilio-config':twilio_config,'twilio-point':twilio_point,'twilio-pin':twilio_pin}[a.action](a.name);return
 if a.action=='init':print('Created private inactive profile:',initialize(a.name,a.mac_ip,a.phone_ip,a.session,a.wolt));return
 p,c=load(a.name)
 if a.action=='qr':qr(a.name,a.minutes);return
 if a.action=='bridge':
  env=os.environ.copy();env['VOICE_PROFILE']=str(p);raise SystemExit(subprocess.call([sys.executable,str(ROOT/'bridge.py')],env=env))
 if a.action=='start':
  for proto,port in [(socket.SOCK_STREAM,5060),(socket.SOCK_STREAM,18974)]:
   with socket.socket(socket.AF_INET,proto) as sock:
    try:sock.bind((c['mac_ip'] if port==5060 else '127.0.0.1',port))
    except OSError:raise SystemExit(f'Port {port} unavailable: stop the prior trial or check the private address first.')
  command=['up','-d']
 elif a.action=='stop':command=['stop']
 else:command=['ps']
 raise SystemExit(subprocess.call(['docker','compose','-f',str(p/'compose.json'),*command]))
if __name__=='__main__':main()
