"""Persistent local timers. Only explicit timer commands; no LLM or HA actions."""
import json,logging,math,re,sqlite3,threading,time,uuid
from contextlib import contextmanager
from pathlib import Path
from conversation_end import normalize,matches
from speech_system_messages import message as system_message
from speech_languages import selected
ROOT=Path(__file__).resolve().parent
_dispatch=threading.local()

class DuplicateTimerCommand(Exception):
 def __init__(self,winner):self.winner=winner

@contextmanager
def timer_dispatch_scope(root,token,speech_start,speech_end):
 previous=getattr(_dispatch,'context',None)
 _dispatch.context=(Path(root).resolve(),str(token),speech_start,speech_end)
 try:yield
 finally:_dispatch.context=previous

def claim_timer_create(root,seconds,name):
 context=getattr(_dispatch,'context',None)
 if context is None or context[0]!=Path(root).resolve():return
 from utterance_claim import claim
 from voice_agent_budget import check_cancelled
 check_cancelled()
 canonical='timer create '+str(seconds)+' name '+normalize(name)
 result=claim(root,context[1]+':timer',canonical,context[2],context[3])
 if result.get('action')=='suppress':raise DuplicateTimerCommand(result.get('winner'))
 if result.get('reason')=='utterance_coordinator_unavailable':
  raise RuntimeError('Timer coordination unavailable before create')

def other_timer_owner(root):
 """Read-only guidance; never dispatch to an unrelated speaker/session."""
 from speaker_arbitration import shared_app
 shared=shared_app(root);folder=shared.parent/'runtime/device_agents'
 if not folder.is_dir():return None
 owners=[]
 for device in sorted(folder.iterdir())[:100]:
  if not re.fullmatch('[a-f0-9]{16}',device.name) or (device/'app').resolve()==Path(root).resolve():continue
  path=device/'runtime/timers.sqlite3'
  if not path.is_file():continue
  try:
   with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.05) as db:
    found=db.execute("SELECT 1 FROM timers WHERE backend='native' AND state IN ('pending','ringing','cancel_requested') LIMIT 1").fetchone()
   if not found:continue
   try:profile=json.loads((shared.parent/'runtime/device_profiles'/(device.name+'.json')).read_text(encoding='utf-8'))
   except (OSError,ValueError):profile={}
   owners.append(str(profile.get('name') or 'inny głośnik')[:80])
  except sqlite3.Error:continue
 if owners:return system_message(root,'Nie ma tu lokalnego timera. Timer zapisany na: {owners}. Powiedz „wyłącz timer” przy właściwym głośniku.',owners=', '.join(owners[:3]))
 return None

class Store:
 def __init__(self,root=ROOT):
  self.path=Path(root).parent/'runtime/timers.sqlite3';self.path.parent.mkdir(parents=True,exist_ok=True)
  with self.connect() as db:
   db.execute('CREATE TABLE IF NOT EXISTS timers (id TEXT PRIMARY KEY,name TEXT NOT NULL,duration INTEGER NOT NULL,created REAL NOT NULL,due REAL NOT NULL,state TEXT NOT NULL,ended REAL,error TEXT,ring_seconds INTEGER NOT NULL DEFAULT 30)')
   if 'backend' not in {row[1] for row in db.execute('PRAGMA table_info(timers)')}:db.execute("ALTER TABLE timers ADD COLUMN backend TEXT NOT NULL DEFAULT 'cast'")
 @contextmanager
 def connect(self):
  db=sqlite3.connect(self.path,timeout=3);db.row_factory=sqlite3.Row
  try:
   with db:yield db
  finally:db.close()
 def add(self,seconds,name='',now=None,ring_seconds=30,backend='cast'):
  if backend not in ('cast','native'):raise ValueError('Invalid timer backend')
  if isinstance(ring_seconds,bool) or not isinstance(ring_seconds,int) or not 1<=ring_seconds<=30:raise ValueError('Nieprawidłowy czas dzwonienia.')
  if isinstance(seconds,bool) or not isinstance(seconds,int) or not 1<=seconds<=86400:raise ValueError('Timer musi trwać od sekundy do 24 godzin.')
  if not isinstance(name,str) or len(name)>60:raise ValueError('Zbyt długa nazwa timera.')
  claim_timer_create(self.path.parent.parent/'app',seconds,name)
  now=time.time() if now is None else now;key=uuid.uuid4().hex
  with self.connect() as db:
   db.execute('BEGIN IMMEDIATE')
   if db.execute("SELECT count(*) FROM timers WHERE state IN ('pending','ringing')").fetchone()[0]>=20:raise ValueError('Osiągnięto limit 20 aktywnych timerów.')
   db.execute('INSERT INTO timers (id,name,duration,created,due,state,ended,error,ring_seconds) VALUES (?,?,?,?,?,?,?,?,?)',(key,name.strip() or 'Timer',seconds,now,now+seconds,'pending',None,None,ring_seconds))
   db.execute('UPDATE timers SET backend=? WHERE id=?',(backend,key))
  return key
 def list(self):
  with self.connect() as db:return [dict(r) for r in db.execute("SELECT * FROM timers ORDER BY CASE WHEN state IN ('pending','ringing','cancel_requested') THEN 0 ELSE 1 END,created DESC LIMIT 100")]
 def active(self):return [r for r in self.list() if r['state'] in ('pending','ringing','cancel_requested')]
 def recover(self,now=None):
  now=time.time() if now is None else now
  with self.connect() as db:
   db.execute("UPDATE timers SET state='interrupted',ended=?,error='restart_during_ring' WHERE state='ringing' AND backend='cast'",(now,))
   db.execute("UPDATE timers SET state='missed',ended=? WHERE state='pending' AND backend='cast' AND due<?",(now,now-300))
   db.execute("DELETE FROM timers WHERE ended IS NOT NULL AND ended<?",(now-7*86400,))
 def claim(self,now=None):
  now=time.time() if now is None else now
  with self.connect() as db:
   db.execute('BEGIN IMMEDIATE')
   db.execute("UPDATE timers SET state='ringing' WHERE backend='native' AND state='pending' AND due<=?",(now,))
   db.execute("UPDATE timers SET state='missed',ended=? WHERE state='pending' AND backend='cast' AND due<?",(now,now-300))
   row=db.execute("SELECT * FROM timers WHERE state='pending' AND backend='cast' AND due<=? ORDER BY due LIMIT 1",(now,)).fetchone()
   if row:db.execute("UPDATE timers SET state='ringing' WHERE id=? AND state='pending'",(row['id'],))
  return dict(row) if row else None
 def finish(self,key,state,error=None):
  if state not in ('completed','failed','interrupted'):raise ValueError('Invalid timer state')
  with self.connect() as db:db.execute("UPDATE timers SET state=?,ended=?,error=? WHERE id=? AND state='ringing'",(state,time.time(),error,key))
 def cancel(self,key=None,ringing_only=False):
  with self.connect() as db:
   db.execute('BEGIN IMMEDIATE')
   # Native removal must travel through the owner's live S3 session.
   query="SELECT id FROM timers WHERE backend='cast' AND state='ringing'" if ringing_only else "SELECT id FROM timers WHERE backend='cast' AND state IN ('pending','ringing')"
   args=()
   if key is not None:query+=' AND id=?';args=(key,)
   keys=[r[0] for r in db.execute(query,args)]
   for item in keys:db.execute("UPDATE timers SET state=?,ended=? WHERE id=?",('silenced' if ringing_only else 'cancelled',time.time(),item))
  return keys

UNITS={'sekunda':1,'sekunde':1,'sekundy':1,'sekund':1,'sekundach':1,'sek':1,
 'minuta':60,'minute':60,'minuty':60,'minut':60,'minutach':60,'min':60,
 'godzina':3600,'godzine':3600,'godziny':3600,'godzin':3600,'godzinach':3600}
NUMBERS={'jeden':1,'jedna':1,'jednej':1,'dwa':2,'dwie':2,'dwoch':2,'trzy':3,'cztery':4,'piec':5,'szesc':6,'siedem':7,'osiem':8,'dziewiec':9,'dziesiec':10,'jedenascie':11,'dwanascie':12,'trzynascie':13,'czternascie':14,'pietnascie':15,'szesnascie':16,'siedemnascie':17,'osiemnascie':18,'dziewietnascie':19,'dwadziescia':20,'trzydziesci':30,'czterdziesci':40,'piecdziesiat':50,'szescdziesiat':60}
def number(words):
 if len(words)==1 and words[0].isdigit():return int(words[0])
 if len(words)==1:return NUMBERS.get(words[0])
 if len(words)==2 and NUMBERS.get(words[0],0)>=20 and 0<NUMBERS.get(words[1],0)<10:return NUMBERS[words[0]]+NUMBERS[words[1]]
 return None
def duration(text):
 words=text.split();total=0;pending=[];seen=False
 for word in words:
  if word=='i' and not pending:continue
  if word in UNITS:
   value=number(pending) if pending else 1
   if value is None:return None
   total+=value*UNITS[word];pending=[];seen=True
  else:pending.append(word)
 return total if seen and not pending and 1<=total<=86400 else None
def parse(text):
 from timer_language_commands import parse as foreign_command
 foreign=foreign_command(text)
 if foreign:return foreign
 text=normalize(text)
 # Observed ASR splits: preserve the requested time, only repair timer tokens.
 text=re.sub(r'\bta imerna\b','taimer na',text)
 text=re.sub(r'\bta imer\b','taimer',text)
 text=re.sub(r' prosze$','',text)
 m=re.fullmatch(r'(?:ustaw|nastaw|uruchom|wlacz) (?:timer|tajmer|tajemer|taimer|minutnik)(?: ?na| za)? (.+)',text)
 if m:
  tail=m[1];name=''
  if ' o nazwie ' in tail:tail,name=tail.split(' o nazwie ',1)
  seconds=duration(tail)
  return ('create',{'seconds':seconds,'name':name}) if seconds and len(name)<=60 else ('invalid',{})
 if re.match(r'^(?:ustaw|nastaw|uruchom|wlacz) (?:timer|tajmer|tajemer|taimer|minutnik)(?: |$)',text):return 'invalid',{}
 if text in ('ile zostalo na timerze','ile czasu zostalo na timerze','ile zostalo do konca timera','pokaz timery','jakie sa timery','ile zostalo na minutniku','ile czasu zostalo','ile zostalo'):
  return 'list',{}
 m=re.fullmatch(r'(?:anuluj|usun|wylacz|zatrzymaj) (timer|tajmer|tajemer|taimer|minutnik)(?: (.+))?',text)
 if m:return 'cancel',{'name':m[2] or ''}
 if text in ('anuluj wszystkie timery','usun wszystkie timery'):return 'cancel_all',{}
 if text in ('wycisz timer','wycisz minutnik','ucisz timer','zatrzymaj dzwonienie','tat chuong','ngung chuong'):return 'silence',{}
 if re.search(r'\b(?:timer|tajmer|tajemer|taimer|minutnik)(?:a|ze|y|ow)?\b',text) and not re.match(r'^(?:co|jak|dlaczego|czym|czy) ',text):
  return 'clarify',{}
 return None

def command_for(text,root=ROOT,now=None):
 """Resolve a duration reply only after an explicit malformed timer command.

 State is per device, expires quickly, and is cleared by unrelated speech.
 Never reinterpret an unparseable number as a guessed duration.
 """
 from panel_data import read_json,atomic_json
 now=time.time() if now is None else now
 path=Path(root).parent/'runtime/timer_clarification.json'
 command=parse(text)
 if command and command[0]=='invalid':
  atomic_json(path,{'kind':'duration','expires':now+45})
  return command
 if command:
  path.unlink(missing_ok=True)
  return command
 pending=read_json(path,{})
 if not pending:return None
 if not isinstance(pending,dict):
  path.unlink(missing_ok=True)
  return None
 expires=pending.get('expires')
 valid=pending.get('kind')=='duration' and type(expires) in (int,float) and math.isfinite(expires) and now<expires<=now+45
 normalized=normalize(text)
 reply=re.sub(r'^(?:na|przez|trong|sau) +| +(?:prosze|nhe|di|nha|nua|giup toi|cho toi)$','',normalized)
 from timer_language_commands import duration as foreign_duration,number as foreign_number
 seconds=(duration(reply) or foreign_duration(reply)) if valid else None
 first_word=reply.split()[:1]
 if seconds and (number(first_word) is not None or foreign_number(first_word) is not None or first_word==['nua']):
  path.unlink(missing_ok=True)
  return 'create',{'seconds':seconds,'name':''}
 if valid and (number(reply.split()) is not None or foreign_number(reply.split()) is not None):
  return 'invalid',{}  # Still require an explicit unit; do not assume minutes.
 path.unlink(missing_ok=True)
 return None

def describe(seconds,language='pl'):
 if language!='pl':
  from speech_languages import duration_text
  return duration_text(math.ceil(seconds),language)
 seconds=max(0,int(math.ceil(seconds)));h,seconds=divmod(seconds,3600);m,s=divmod(seconds,60)
 return ', '.join(part for part in (f'{h} godz.' if h else '',f'{m} min' if m else '',f'{s} s' if s else '') if part) or '0 s'

class Runtime:
 def __init__(self,root=ROOT,player=None):
  self.root=Path(root);self.store=Store(root);self.store.recover()
  if player is None and json.loads((self.root/'timer_settings.json').read_text()).get('native_only') is True:
   class NativeOnly:
    def ring(self,*args,**kwargs):raise RuntimeError('Cast disabled in native-only device agent')
    def close(self):pass
   player=NativeOnly()
  if player is None:
   from timer_player import TimerPlayer
   device=json.loads((self.root/'voice_device.json').read_text(encoding='utf-8-sig'))
   config=json.loads((self.root/'timer_settings.json').read_text())
   player=TimerPlayer(mini=device['ip_address'],host=config['audio_host'],port=config.get('audio_port',8136))
  self.player=player
  if hasattr(player,'warm'):player.warm()
  self.stop_event=threading.Event();self.lock=threading.RLock();self.current=None;self.cancel_event=None;self.worker=None
  self.last_cleanup=time.time()
  self.thread=threading.Thread(target=self.loop,name='timer-scheduler',daemon=True);self.thread.start()
 def loop(self):
  while not self.stop_event.wait(.25):
   try:
    if time.time()-self.last_cleanup>3600:
     with self.store.connect() as db:db.execute('DELETE FROM timers WHERE ended IS NOT NULL AND ended<?',(time.time()-7*86400,))
     self.last_cleanup=time.time()
    with self.lock:
     if self.current is not None:
      if not any(r['id']==self.current and r['state']=='ringing' for r in self.store.active()) and self.cancel_event:self.cancel_event.set()
      continue
     row=self.store.claim()
     if row is None:continue
     self.current=row['id'];self.cancel_event=threading.Event()
     self.worker=threading.Thread(target=self.ring,args=(row,self.cancel_event),name='timer-ring',daemon=True);self.worker.start()
   except Exception as error:logging.warning('[timer] scheduler error_type=%s',type(error).__name__)
 def ring(self,row,cancel):
  state='completed';error=None
  try:
   report=self.player.ring(cancel,seconds=row.get('ring_seconds',30))
   logging.info('[timer] ring id=%s playback_confirmed=%s',row['id'][:8],report.get('playing_confirmed',False))
  except Exception as exc:
   state='failed';error=type(exc).__name__;logging.warning('[timer] ring failed id=%s error_type=%s',row['id'][:8],error)
  finally:
   self.store.finish(row['id'],state,error)
   with self.lock:self.current=None;self.cancel_event=None
 def cancel(self,key=None,ringing_only=False):
  with self.lock:
   keys=self.store.cancel(key,ringing_only)
   if self.current in keys and self.cancel_event:self.cancel_event.set()
   return len(keys)
 def close(self):
  self.stop_event.set();self.thread.join(timeout=2)
  with self.lock:
   if self.cancel_event:self.cancel_event.set()
   if self.current:self.store.finish(self.current,'interrupted','service_shutdown')
  if self.worker:self.worker.join(timeout=3)
  self.player.close()
 def handle(self,command):
  from speech_languages import timer_message,selected
  say=lambda key,**values:timer_message(self.root,key,**values)
  action,args=command
  if action=='invalid':return say('duration_needed')
  if action=='clarify':return say('clarify')
  if action=='create':
   try:self.store.add(args['seconds'],args['name'])
   except ValueError as error:return str(error)
   return say('created',duration=describe(args['seconds'],selected(self.root)))
  active=self.store.active()
  if action=='list':
   if not active:return say('none')
   def status(r):
    if r['state']=='cancel_requested':return system_message(self.root,'wysłano wyłączenie, brak potwierdzenia z głośnika')
    if r.get('backend')=='native' and r['due']<=time.time():return system_message(self.root,'czas upłynął')
    return system_message(self.root,'dzwoni') if r['state']=='ringing' else system_message(self.root,'pozostało ')+describe(r['due']-time.time(),selected(self.root))
   return ' '.join(f"{r['name']}: {status(r)}." for r in active[:5])
  if action in ('cancel','cancel_all','silence'):
   choices=active
   if action=='silence':choices=[r for r in active if r['due']<=time.time()]
   if action=='cancel':
    choices=[r for r in active if not args['name'] or normalize(r['name'])==args['name'] or r['id'].startswith(args['name'])]
    choices=[r for r in choices if r['state']!='cancel_requested'] or choices
    if not args['name']:choices=[r for r in choices if r['due']<=time.time()] or choices
    if len(choices)>1:return say('ambiguous')
   if any(r.get('backend')=='native' for r in choices):
    return system_message(self.root,'Nie wysłałam polecenia wyłączenia. Powiedz: wyłącz timer, na głośniku z timerem.')
   hint=other_timer_owner(root=self.root) if not active else None
   if hint:return hint
  if action=='silence':return system_message(self.root,'Dzwonek wyciszony.') if self.cancel(ringing_only=True) else system_message(self.root,'Żaden timer teraz nie dzwoni.')
  if action=='cancel_all':return system_message(self.root,'Anulowano timerów: {count}.',count=len(self.cancel()))
  selected=choices
  if not selected:return say('not_found')
  if len(selected)>1:return say('ambiguous')
  self.cancel(selected[0]['id']);return say('cancelled')

_runtime=None
_guard=threading.Lock()
def start(root=ROOT):
 global _runtime
 root=Path(root);config=root/'timer_settings.json'
 if not config.exists() or json.loads(config.read_text()).get('enabled') is not True:return None
 with _guard:
  if _runtime is None:_runtime=Runtime(root)
 return _runtime
def handle(text,root=ROOT):
 command=command_for(text,root)
 if command is None:return None
 try:runtime=start(root)
 except Exception:
  logging.exception('[timer] start failed')
  return system_message(root,'Obsługa timerów jest teraz niedostępna. Nie ustawiłam timera.')
 if not runtime:return None
 started=time.monotonic()
 cancelling=command[0] in ('cancel','cancel_all','silence')
 before={r['id'] for r in runtime.store.active()} if cancelling else set()
 result=runtime.handle(command)
 from privacy import metric,transcript_diagnostic
 invalid=command[0] in ('invalid','clarify')
 if cancelling:invalid=not bool(before-{r['id'] for r in runtime.store.active()})
 report={'route':'handled_error' if invalid else 'handled','response_type':'error' if invalid else 'query_answer' if command[0]=='list' else 'action_done','elapsed_seconds':round(time.monotonic()-started,3),'target_count':0 if invalid else 1}
 metric(root,'local_ha',report)
 transcript_diagnostic(root,text,report)
 return result
def silence_for_stop(text,root=ROOT):
 if not matches(text,['stop','stop proszę','dừng','dừng lại','tắt chuông','ngừng chuông']):return False
 with _guard:runtime=_runtime
 return bool(runtime and runtime.cancel(ringing_only=True))
def close():
 global _runtime
 with _guard:runtime=_runtime;_runtime=None
 if runtime:runtime.close()
def snapshot(root=ROOT):
 path=Path(root).parent/'runtime/timers.sqlite3'
 return Store(root).list() if path.exists() else []

def panel_action(data,root=ROOT):
 config=Path(root)/'timer_settings.json'
 if not config.exists() or json.loads(config.read_text()).get('enabled') is not True:raise ValueError('Obsługa timerów nie jest włączona.')
 if not isinstance(data,dict) or set(data)-{'action','seconds','name','id'}:raise ValueError('Nieprawidłowe żądanie timera.')
 store=Store(root);action=data.get('action')
 if action in ('create','test') and json.loads(config.read_text()).get('native_voice') is True:raise ValueError('Timer natywny ustaw głosem na wybranym głośniku. Wysłanie komendy wymaga aktywnej sesji głosowej.')
 if action=='create':return {'id':store.add(data.get('seconds'),data.get('name',''))}
 if action=='test':
  if store.active():raise ValueError('Najpierw zakończ aktywne timery, aby przetestować dzwonek.')
  return {'id':store.add(1,'Test dzwonka',ring_seconds=3)}
 if action=='silence':
  if any(r.get('backend')=='native' and r['state']=='ringing' for r in store.active()):raise ValueError('Timer na Mini wyłącz głosem: wyłącz timer lub STOP.')
  return {'count':len(store.cancel(ringing_only=True))}
 if action=='cancel':
  key=data.get('id')
  if not isinstance(key,str) or not re.fullmatch('[0-9a-f]{32}',key):raise ValueError('Nieprawidłowy identyfikator timera.')
  if any(r['id']==key and r.get('backend')=='native' for r in store.active()):raise ValueError('Timer na Mini wyłącz głosem: wyłącz timer.')
  return {'count':len(store.cancel(key))}
 raise ValueError('Nieznane działanie timera.')
