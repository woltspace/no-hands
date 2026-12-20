"""Errand calls show the verified caller ID when one is set, else the Twilio number."""
import outbound
CARD={'id':'cid-test-01','to':'+15145550123','max_minutes':5}
C={'account_sid':'AC'+'0'*32,'auth_token':'0'*32,'number':'+14385550000'}
sent=[]
outbound.twilio_call(C,CARD,'wss://h/twilio/stream','t',0,api=lambda f:sent.append(f) or 'CA1')
outbound.twilio_call({**C,'outbound_caller_id':'+15145559999'},CARD,'wss://h/twilio/stream','t',0,api=lambda f:sent.append(f) or 'CA2')
assert sent[0]['From']=='+14385550000' and sent[1]['From']=='+15145559999',[f['From'] for f in sent]
print('caller id ok')
