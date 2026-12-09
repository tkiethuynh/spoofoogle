"""Public multilingual speech catalog and bounded browser-only previews."""
import io,json,os,subprocess,sys,tempfile,threading,time,urllib.request,wave
from pathlib import Path
from speech_preferences import ROOT
_PREVIEW_LOCK=threading.Lock()
_LOCK=threading.Lock();_JOB={'status':'idle'}
_WHISPER_JOB={'status':'idle'}

def catalog(root=ROOT):
 path=Path(root)/'piper_catalog.json'
 if not path.is_file():return []
 return json.loads(path.read_text(encoding='utf-8'))['voices']

def installed(voice_id,root=ROOT):
 if voice_id.endswith('-edge'):return True
 folder=Path(root).parent/'models/piper'
 if _JOB.get('voice_id')==voice_id and _JOB.get('status')=='downloading':return False
 return (folder/(voice_id+'.onnx')).is_file() and (folder/(voice_id+'.onnx.json')).is_file()

def voice_info(voice_id,root=ROOT,require_installed=False):
 item=next((v for v in catalog(root) if v['id']==voice_id),None)
 if item is None:raise ValueError('Głos nie znajduje się w katalogu Pipera.')
 if require_installed and not installed(voice_id,root):raise ValueError('Najpierw pobierz wybrany głos.')
 return item

def state(root=ROOT):
 from speech_languages import PROFILES
 from speech_models import whisper_catalog
 return {'voices':[{**v,'installed':installed(v['id'],root)} for v in catalog(root)],'download':dict(_JOB),
  'languages':{code:profile['name'] for code,profile in PROFILES.items()},'whisper_models':whisper_catalog(root),'whisper_download':dict(_WHISPER_JOB)}

def verify_model(path):
 from piper import PiperVoice
 voice=PiperVoice.load(str(path))
 buffer=io.BytesIO()
 with wave.open(buffer,'wb') as wav:voice.synthesize_wav('Test.',wav)
 if len(buffer.getvalue())<=44:raise ValueError('Model nie wygenerował dźwięku.')

def start_download(voice_id,root=ROOT):
 global _JOB
 root=Path(root);info=voice_info(voice_id,root)
 with _LOCK:
  if _JOB.get('status')=='downloading':raise ValueError('Pobieranie innego głosu już trwa.')
  if installed(voice_id,root):return {'status':'ready','voice_id':voice_id}
  _JOB={'status':'downloading','voice_id':voice_id,'started':time.time()}
 def work():
  global _JOB
  try:
   subprocess.run([sys.executable,str(Path(__file__).with_name('speech_models.py')),'--root',str(root),'--piper',voice_id],
    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=900,check=True)
   with _LOCK:_JOB={'status':'ready','voice_id':voice_id,'finished':time.time()}
  except Exception:
   with _LOCK:_JOB={'status':'error','voice_id':voice_id,'message':'Nie udało się pobrać i zweryfikować głosu.'}
 threading.Thread(target=work,name='piper-download',daemon=True).start()
 return dict(_JOB)

def start_whisper_download(model,root=ROOT):
 global _WHISPER_JOB
 from speech_languages import WHISPER_MODELS
 from speech_models import whisper_installed
 if model not in WHISPER_MODELS:raise ValueError('Nieprawidłowy model Whispera.')
 root=Path(root)
 with _LOCK:
  if _WHISPER_JOB.get('status')=='downloading':raise ValueError('Pobieranie modelu Whisper już trwa.')
  if whisper_installed(root,model):return {'status':'ready','model':model}
  _WHISPER_JOB={'status':'downloading','model':model,'started':time.time()}
 def work():
  global _WHISPER_JOB
  try:
   subprocess.run([sys.executable,str(Path(__file__).with_name('speech_models.py')),'--root',str(root),'--whisper',model],
    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=1800,check=True)
   with _LOCK:_WHISPER_JOB={'status':'ready','model':model,'finished':time.time()}
  except Exception:
   with _LOCK:_WHISPER_JOB={'status':'error','model':model,'message':'Nie udało się pobrać i zweryfikować modelu Whisper.'}
 threading.Thread(target=work,name='whisper-download',daemon=True).start()
 return dict(_WHISPER_JOB)

def _preview(voice_id,speed=1.0,root=ROOT):
 info=voice_info(voice_id,root,require_installed=True)
 if isinstance(speed,bool) or not isinstance(speed,(int,float)) or not .7<=speed<=1.4:raise ValueError('Nieprawidłowe tempo.')
 if voice_id.endswith('-edge'):
  from speech_languages import PROFILES
  from piper_worker import _edge_tts_pcm
  import numpy as np
  language=info.get('language',voice_id.split('_',1)[0])
  pcm,sr=_edge_tts_pcm(PROFILES.get(language,PROFILES['vi'])['preview'],voice_id,speed)
  buffer=io.BytesIO()
  with wave.open(buffer,'wb') as wav:
   wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(sr);wav.writeframes(pcm)
  return buffer.getvalue()
 from piper import PiperVoice,SynthesisConfig
 voice=PiperVoice.load(str(Path(root).parent/'models/piper'/(voice_id+'.onnx')))
 buffer=io.BytesIO()
 with wave.open(buffer,'wb') as wav:
  from speech_languages import PROFILES
  language=info.get('language',voice_id.split('_',1)[0])
  voice.synthesize_wav(PROFILES.get(language,PROFILES['en'])['preview'],wav,
      syn_config=SynthesisConfig(length_scale=1.0/speed))
 return buffer.getvalue()

def preview(voice_id,speed=1.0,root=ROOT):
 if not _PREVIEW_LOCK.acquire(blocking=False):raise ValueError('Inna próbka głosu jest właśnie generowana.')
 try:return _preview(voice_id,speed,root)
 finally:_PREVIEW_LOCK.release()
