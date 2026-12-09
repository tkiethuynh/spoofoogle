"""Bounded ChatGPT device login. Only an allowlisted URL/code reaches the UI."""
import atexit,codecs,json,os,re,shutil,signal,subprocess,tempfile,threading,time,uuid
from pathlib import Path
from urllib.parse import urlsplit
from ai_backend_settings import shared_root

ACTIVE={'starting','waiting','completing'}
LIFETIME=900
_managers={};_managers_lock=threading.Lock()

def auth_home():return Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').expanduser().resolve()

def environment(home=None):
 value=os.environ.copy()
 for name in ('OPENAI_API_KEY','DEEPSEEK_API_KEY','CODEX_ACCESS_TOKEN'):value.pop(name,None)
 value.update(NO_COLOR='1',CLICOLOR='0',TERM='dumb')
 if home is not None:value['CODEX_HOME']=str(home)
 return value

def trusted_uri(value):
 try:parsed=urlsplit(value)
 except ValueError:return False
 try:return parsed.scheme=='https' and parsed.hostname in ('auth.openai.com','chatgpt.com') and parsed.port in (None,443) and not parsed.username and not parsed.password and not parsed.fragment
 except ValueError:return False

def parse_challenge(text):
 text=re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]','',text)
 urls=re.findall(r'https://[^\s<>"\x1b]+',text)
 uri=next((url.rstrip(').,') for url in urls if trusted_uri(url.rstrip(').,'))),None)
 match=re.search(r'\b[A-Z0-9]{4,6}-[A-Z0-9]{4,6}\b',text)
 return (uri,match.group(0)) if uri and match else None

def _atomic(path,data):
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
 pending=path.with_name(path.name+'.pending-'+uuid.uuid4().hex)
 try:
  fd=os.open(str(pending),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
  with os.fdopen(fd,'wb') as f:f.write(data)
  os.replace(pending,path);os.chmod(path,0o600)
 finally:pending.unlink(missing_ok=True)

def _configuration(home):
 import tomllib
 path=home/'config.toml'
 try:return tomllib.loads(path.read_text(encoding='utf-8-sig'))
 except FileNotFoundError:return {}
 except OSError:raise ValueError('Nie można odczytać konfiguracji Codexa.') from None
 except ValueError:raise ValueError('Konfiguracja Codexa jest nieprawidłowa.') from None

def _login_policy(home):
 config=_configuration(home)
 if config.get('forced_login_method')=='api':raise ValueError('Konfiguracja Codexa wymaga logowania API. Zmień ją administracyjnie, aby użyć ChatGPT.')
 if config.get('cli_auth_credentials_store') not in (None,'file','auto'):raise ValueError('Logowanie z panelu wymaga magazynu plikowego Codexa. Obecna konfiguracja korzysta z magazynu systemowego.')
 return config

def _file_storage_config(home):
 path=home/'config.toml'
 text=path.read_text(encoding='utf-8-sig') if path.exists() else ''
 boundary=re.search(r'^\s*\[',text,re.M);head=text[:boundary.start()] if boundary else text;tail=text[boundary.start():] if boundary else ''
 pattern=r'^\s*cli_auth_credentials_store\s*=.*$'
 if re.search(pattern,head,re.M):head=re.sub(pattern,'cli_auth_credentials_store = "file"',head,count=1,flags=re.M)
 else:head='cli_auth_credentials_store = "file"\n'+head
 content=head+tail
 import tomllib
 try:tomllib.loads(content)
 except ValueError:raise ValueError('Nie można bezpiecznie ustawić magazynu autoryzacji w tej konfiguracji.') from None
 return content.encode('utf-8')

def generation(root):
 try:return (shared_root(root).parent/'runtime/codex_login_generation').read_text(encoding='utf-8').strip()
 except OSError:return ''

class Manager:
 def __init__(self,root):
  self.root=shared_root(root);self.home=auth_home();self.lock=threading.RLock();self.job=None;self.cache=None;self.checked=0
 def _account(self,force=False):
  with self.lock:
   if self.cache is not None and not force and time.monotonic()-self.checked<5:return dict(self.cache)
  try:
   from codex_backend import executable
   path=executable()
  except RuntimeError:return {'installed':False,'authenticated':False,'method':None,'login_allowed':False,'message':'Zainstaluj Codex CLI na serwerze.'}
  try:
   cfg=_login_policy(self.home);allowed=True;reason=''
  except ValueError as error:cfg={};allowed=False;reason=str(error)
  if cfg.get('model_provider') and cfg.get('model_provider')!='openai':
   return {'installed':True,'authenticated':True,'method':'api','login_allowed':True,'message':'Custom provider: '+str(cfg.get('model_provider'))}
  try:
   p=subprocess.run([path,'login','status'],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,env=environment(),text=True,timeout=6,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
   text=p.stdout[:8192].lower();authenticated=p.returncode==0
   method='chatgpt' if authenticated and 'chatgpt' in text else 'api' if authenticated and ('api key' in text or 'access token' in text) else None
   value={'installed':True,'authenticated':authenticated and method is not None,'method':method,'login_allowed':allowed,
    'message':reason or ('Połączono z ChatGPT · abonament' if method=='chatgpt' else 'Codex używa klucza API. Zaloguj konto ChatGPT, aby użyć abonamentu.' if method=='api' else 'Wymagane logowanie do ChatGPT.')}
  except (OSError,subprocess.SubprocessError):value={'installed':True,'authenticated':False,'method':None,'login_allowed':allowed,'message':'Nie udało się odczytać stanu logowania Codexa.'}
  with self.lock:self.cache=value;self.checked=time.monotonic()
  return dict(value)
 def status(self,force=False):
  value=self._account(force)
  with self.lock:
   job=self.job
   if job:
    public={k:job[k] for k in ('id','state','created_at','expires_at','message') if k in job}
    if job['state']=='waiting':
     public.update(verification_uri=job.get('uri'),user_code=job.get('code'),remaining_seconds=max(0,int(job['expires_at']-time.time())))
    value['job']=public
   else:value['job']=None
  return value
 def start(self):
  from ai_backend_settings import public_state
  _login_policy(self.home)
  from codex_backend import executable
  executable()
  with self.lock:
   if self.job and self.job['state'] in ACTIVE:return self.status()
   if self.job and time.time()-self.job['created_at']<5:raise ValueError('Odczekaj kilka sekund przed kolejną próbą logowania.')
   now=time.time();job={'id':uuid.uuid4().hex,'state':'starting','created_at':now,'expires_at':now+LIFETIME,'message':'Uruchamiam logowanie ChatGPT…','backend_revision':public_state(self.root)['revision'],'process':None}
   self.job=job
   worker=threading.Thread(target=self._run,args=(job,),name='codex-device-login',daemon=True);job['worker']=worker;worker.start()
  return self.status()
 def _stop(self,job,state,message):
  with self.lock:
   if self.job is not job or job['state'] not in ACTIVE or job['state']=='completing':return
   job.update(state=state,message=message);process=job.get('process')
  if process is not None and process.poll() is None:
   try:
    if os.name=='nt':process.terminate()
    else:os.killpg(process.pid,signal.SIGTERM)
   except (OSError,ProcessLookupError):pass
 def cancel(self,job_id):
  with self.lock:
   if not self.job or self.job['id']!=job_id:raise ValueError('Próba logowania już się zmieniła. Odśwież panel.')
   job=self.job
  self._stop(job,'cancelled','Logowanie anulowane. Bieżące konto pozostało bez zmian.')
  return self.status()
 def _commit(self,job,workspace):
  path=workspace/'auth.json'
  if path.is_symlink() or not path.is_file() or path.stat().st_size>1048576:raise ValueError('Codex nie zapisał poprawnej autoryzacji.')
  raw=path.read_bytes();data=json.loads(raw);tokens=data.get('tokens',{})
  if data.get('auth_mode') not in (None,'chatgpt') or data.get('OPENAI_API_KEY') or not isinstance(tokens,dict) or not all(isinstance(tokens.get(k),str) and tokens[k] for k in ('access_token','refresh_token')):raise ValueError('Nie otrzymano autoryzacji kontem ChatGPT.')
  _login_policy(self.home)
  target=self.home/'auth.json';config=self.home/'config.toml'
  previous=target.read_bytes() if target.exists() else None
  old_config=config.read_bytes() if config.exists() else None
  generation_path=self.root.parent/'runtime/codex_login_generation'
  old_generation=generation_path.read_bytes() if generation_path.exists() else None
  try:
   _atomic(config,_file_storage_config(self.home));_atomic(target,raw)
   _atomic(generation_path,uuid.uuid4().hex.encode())
  except Exception:
   if previous is not None:_atomic(target,previous)
   elif target.exists():target.unlink()
   if old_config is not None:_atomic(config,old_config)
   elif config.exists():config.unlink()
   if old_generation is not None:_atomic(generation_path,old_generation)
   elif generation_path.exists():generation_path.unlink()
   raise
  from ai_backend_settings import public_state,save
  current=public_state(self.root)
  if current['revision']==job['backend_revision'] and current['backend']!='codex':
   try:save(self.root,{'expected_revision':current['revision'],'backend':'codex'})
   except Exception:pass
  self.cache=None
  return public_state(self.root)['backend']=='codex'
 def _run(self,job):
  timer=None;workspace=None;process=None
  try:
   self.home.mkdir(mode=0o700,parents=True,exist_ok=True)
   workspace=tempfile.TemporaryDirectory(prefix='spoofoogle-login-',dir=self.home)
   folder=Path(workspace.name);policy=_login_policy(self.home)
   options={'cli_auth_credentials_store':'file','forced_login_method':'chatgpt'}
   if isinstance(policy.get('forced_chatgpt_workspace_id'),str):options['forced_chatgpt_workspace_id']=policy['forced_chatgpt_workspace_id']
   _atomic(folder/'config.toml',('\n'.join(k+' = '+json.dumps(v) for k,v in options.items())+'\n').encode())
   if (self.home/'requirements.toml').is_file():shutil.copy2(self.home/'requirements.toml',folder/'requirements.toml')
   from codex_backend import executable
   with self.lock:
    if job['state'] not in ACTIVE:return
    process=subprocess.Popen([executable(),'login','--device-auth'],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,env=environment(folder),start_new_session=os.name!='nt',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    job['process']=process
   timer=threading.Timer(max(1,job['expires_at']-time.time()),lambda:self._stop(job,'expired','Kod logowania wygasł. Rozpocznij logowanie ponownie.'));timer.daemon=True;timer.start()
   decoder=codecs.getincrementaldecoder('utf-8')('replace');buffer=''
   while True:
    chunk=os.read(process.stdout.fileno(),4096)
    if not chunk:break
    buffer=(buffer+decoder.decode(chunk))[-8192:]
    challenge=parse_challenge(buffer)
    if challenge:
     with self.lock:
      if job['state'] in ('starting','waiting'):job.update(state='waiting',uri=challenge[0],code=challenge[1],message='Otwórz stronę OpenAI i wpisz jednorazowy kod.')
   code=process.wait(timeout=5)
   with self.lock:
    if job['state'] not in ACTIVE:return
    if code!=0:
     job.update(state='failed',message='Nie udało się zakończyć logowania. Sprawdź, czy logowanie kodem urządzenia jest włączone w ustawieniach bezpieczeństwa ChatGPT.');return
    job['state']='completing';selected=self._commit(job,folder)
    job.update(state='completed',message='Zalogowano do ChatGPT. Sesje głośników odświeżą konto przy kolejnych pytaniach.' if selected else 'Zalogowano do ChatGPT. Wybierz i zapisz backend Codex CLI, aby użyć abonamentu.')
  except Exception:
   with self.lock:
    if job['state'] in ACTIVE:job.update(state='failed',message='Nie udało się zakończyć zapisu autoryzacji. Sprawdź stan konta lub rozpocznij logowanie ponownie.')
  finally:
   if timer:timer.cancel()
   if process is not None:
    try:
     if process.poll() is None:
      if os.name=='nt':process.kill()
      else:os.killpg(process.pid,signal.SIGKILL)
     process.wait(timeout=5)
    except (OSError,subprocess.SubprocessError):pass
    if process.stdout:process.stdout.close()
   if workspace:workspace.cleanup()
 def close(self):
  with self.lock:job=self.job
  if job:
   self._stop(job,'cancelled','Przerwano logowanie podczas zamykania panelu.')
   if job.get('worker') and job['worker'] is not threading.current_thread():job['worker'].join(timeout=6)

def manager(root):
 path=str(shared_root(root).resolve())
 with _managers_lock:
  if path not in _managers:_managers[path]=Manager(root)
  return _managers[path]

def close_all():
 with _managers_lock:values=list(_managers.values())
 for value in values:value.close()

atexit.register(close_all)
