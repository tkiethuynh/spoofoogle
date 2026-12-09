"""Offline-only experimental S3 envelope. Not a verified TimerParams encoder.
No sockets, playback, scheduler integration or persistent microphone data.
"""
import sys
from pathlib import Path

from s3_offline import fields,_grpc
from native_s3_speaker import field,rewrite
from cast_offline_reference_sender import load_reference

def timer_create_envelope(timer_params,template=None,operation=b'timer.CREATE_TIMER'):
 if operation not in (b'timer.CREATE_TIMER',b'timer.REMOVE_TIMER'):raise ValueError('Unsupported timer operation')
 if not isinstance(timer_params,bytes) or not timer_params or len(timer_params)>4096:raise ValueError('Bounded serialized TimerParams required')
 fields(timer_params)  # Wire framing only; does not validate the proprietary schema.
 raw=(load_reference()[1] if template is None else template)
 if raw[:1]!=b'\0' or len(raw)<5 or int.from_bytes(raw[1:5],'big')!=len(raw)-5:raise ValueError('Expected one uncompressed gRPC message')
 changes=0
 def visit(data,depth=0):
  nonlocal changes
  if depth>14:return data
  try:parsed=fields(data)
  except ValueError:return data
  if any(n==1 and w==2 and v==b'tts.OUTPUT' for n,w,v in parsed):
   changes+=1
   typed=field(1,2,b'assistant.api.params.TimerParams')+field(2,2,timer_params)
   entry=field(1,2,b'timer_params')+field(2,2,typed)
   args=field(1,2,entry)
   return rewrite(data,lambda n,w,v:operation if n==1 and w==2 else args if n==2 and w==2 else None)
  return rewrite(data,lambda n,w,v:visit(v,depth+1) if w==2 else None)
 result=visit(raw[5:])
 if changes!=1:raise ValueError('Expected exactly one native tts.OUTPUT operation')
 return _grpc(result)


# Experimental, deliberately separate from the normal timer scheduler.
import json
import re
import time
import unicodedata
import uuid

PHRASE = 'test natywnego timera'

class ProbeClaimed(Exception):
 pass

def normalize(text):
 return ' '.join(re.sub(r'[^a-z0-9 ]',' ',unicodedata.normalize('NFKD',text.lower().replace('đ','d')).encode('ascii','ignore').decode()).split())

def build_probe(*,seconds=30,timer_id=None):
 if type(seconds) is not int or not 5<=seconds<=60:raise ValueError('Probe duration outside 5..60 seconds')
 timer_id=timer_id or uuid.uuid4().hex
 if not re.fullmatch(r'[a-f0-9]{32}',timer_id):raise ValueError('Invalid timer id')
 # Firmware validator 004ea984 requires id, duration and oneof 4/5.
 # CREATE callback 004ea5d8 divides field 3 by 1000 before invoking device timer.
 timer=(field(1,2,timer_id.encode())+field(3,0,seconds*1000)+
        field(4,0,seconds*1000)+field(6,2,b'Test natywny'))
 return timer_create_envelope(field(1,2,timer)),timer_id

def native_command(question,root):
 from mini_timers import Store,command_for
 from conversation_end import matches,normalize as timer_normalize
 config=Path(root)/'timer_settings.json'
 try:
  settings=json.loads(config.read_text());enabled=settings.get('native_voice') is True and settings.get('enabled') is not False
 except (OSError,ValueError):return None
 if not enabled:return None
 command=command_for(question,root)
 stop=matches(question,['stop','stop proszę','dừng','dừng lại','tắt chuông','ngừng chuông'])
 if not command and not stop:return None
 store=Store(root)
 if command and command[0]=='create':
  args=command[1];seconds=args['seconds']
  key=store.add(seconds,args['name'],backend='native')
  timer=(field(1,2,key.encode())+field(3,0,seconds*1000)+field(4,0,seconds*1000)+field(6,2,(args['name'] or 'Timer').encode('utf-8')))
  return timer_create_envelope(field(1,2,timer)),key
 active=store.active()
 if stop or command[0]=='silence':
  selected=[row for row in active if row['due']<=time.time()]
  selected=[row for row in selected if row['state']!='cancel_requested'] or selected
 elif command[0]=='cancel_all':selected=active
 elif command[0]=='cancel':
  name=command[1]['name']
  selected=[row for row in active if not name or timer_normalize(row['name'])==name or row['id'].startswith(name)]
  selected=[row for row in selected if row['state']!='cancel_requested'] or selected
  if not name:
   due=[row for row in selected if row['due']<=time.time()]
   if due:selected=due
  if len(selected)!=1:return None
 else:return None
 native=[row for row in selected if row.get('backend')=='native']
 if not native:return None
 params=b''.join(field(1,2,field(1,2,row['id'].encode())) for row in native)
 message=timer_create_envelope(params,operation=b'timer.REMOVE_TIMER')
 return Removal(message,[row['id'] for row in native])

def submitted(result,root):
 """Record queue submission only. Never infer device acceptance or replay."""
 from mini_timers import Store
 if b'timer.REMOVE_TIMER' not in result[0]:return
 # Decode only our TimerParams ID wrappers, not arbitrary UUID-like payloads.
 ids=getattr(result,'timer_ids',())
 if not ids:return
 store=Store(root)
 with store.connect() as db:
  for key in ids:
   db.execute("UPDATE timers SET state='cancel_requested',error='device_acceptance_unconfirmed' WHERE id=? AND backend='native' AND state IN ('pending','ringing','cancel_requested')",(key,))

class Removal(tuple):
 def __new__(cls,message,ids):
  result=super().__new__(cls,(message,ids[0]));result.timer_ids=tuple(ids);return result

def confirmation(result,root):
 """Read back the requested duration; this is not device playback confirmation."""
 import sqlite3
 from mini_timers import describe
 from speech_languages import timer_message,selected
 message,key=result
 if b'timer.CREATE_TIMER' not in message:return timer_message(root,'remove_requested')
 path=Path(root).parent/'runtime/timers.sqlite3'
 if path.exists():
  try:
   with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.05) as db:
    row=db.execute("SELECT duration FROM timers WHERE id=? AND backend='native'",(key,)).fetchone()
   if row:return timer_message(root,'created',duration=describe(row[0],selected(root)))
  except sqlite3.Error:pass
 return timer_message(root,'set')  # One-shot experimental probes may have no Store row.

def consume(question,root):
 general=native_command(question,root)
 if general:return general
 from conversation_end import matches
 if matches(question,['stop','stop proszę','dừng','dừng lại','tắt chuông','ngừng chuông']) or normalize(question) in {'anuluj test','anuluj test natywnego timera','anuluj test natywnego tajmera','anuluj test natywnego taimera','anuluj test natywnego tajnera'}:
  active=Path(root).parent/'runtime/native_timer_probe_active.json'
  try:
   cfg=json.loads(active.read_text(encoding='utf-8'))
   key=cfg['id'];expires=cfg['expires']
   if not re.fullmatch(r'[a-f0-9]{32}',key) or not time.time()<expires<=time.time()+1801:return None
   message=timer_create_envelope(field(1,2,field(1,2,key.encode())),operation=b'timer.REMOVE_TIMER')
   active.unlink()
   return message,key
  except (OSError,ValueError,TypeError,KeyError):return None
 if normalize(question)!=PHRASE:return None
 path=Path(root).parent/'runtime/native_timer_probe.json'
 try:
  config=json.loads(path.read_text(encoding='utf-8'))
  expires=config.get('expires',0)
  if type(expires) not in (int,float) or not time.time()<expires<=time.time()+610:return None
  if config.get('mode')!='native_timer_once':return None
  message,key=build_probe(seconds=config.get('seconds',30),timer_id=config.get('id'))
  # Claim before delivery. Never automatically retry an ambiguous command.
  path.with_name('native_timer_probe_active.json').write_text(json.dumps({'id':key,'expires':time.time()+1800}),encoding='utf-8')
  path.unlink()
 except (OSError,ValueError,TypeError):return None
 return message,key

def arm(root):
 root=Path(root);runtime=root.parent/'runtime';runtime.mkdir(exist_ok=True)
 key=uuid.uuid4().hex
 (runtime/'native_timer_probe.json').write_text(json.dumps({'mode':'native_timer_once','expires':time.time()+600,'seconds':30,'id':key}),encoding='utf-8')
 return key

if __name__=='__main__':
 if sys.argv[1:]==['--arm']:
  arm(Path(__file__).parent)
  print('Jednorazowy test uzbrojony na 10 minut. Powiedz: Hey Google, test natywnego timera. Oczekuj dzwonka po 30 sekundach. To test eksperymentalny, bez Cast.')
 else:
  payload,_=build_probe(timer_id='a'*32)
  assert b'timer.CREATE_TIMER' in payload and b'timer_params' in payload
  print('Offline probe built; no device command sent.')
