"""Download public speech models into staging, verify them, then publish locally.

No account tokens, arbitrary repositories or user-provided download URLs are used.
"""
import argparse,hashlib,json,os,shutil,tempfile,time
from pathlib import Path
from speech_languages import WHISPER_MODELS

REQUIRED_WHISPER=('model.bin','config.json','tokenizer.json')
WHISPER_BYTES={'tiny':80_000_000,'base':150_000_000,'small':500_000_000,'medium':1_550_000_000}

def whisper_installed(root,model):
 if model not in WHISPER_MODELS:return False
 folder=Path(root).parent/'models'/('whisper-'+model)
 return folder.is_dir() and not folder.is_symlink() and all((folder/name).is_file() and (folder/name).stat().st_size>0 for name in REQUIRED_WHISPER)

def whisper_catalog(root):
 return [{'id':model,'name':model,'size_bytes':WHISPER_BYTES[model],'installed':whisper_installed(root,model)} for model in WHISPER_MODELS]

def _digest(path,algorithm='sha256'):
 checksum=hashlib.new(algorithm)
 with Path(path).open('rb') as source:
  for block in iter(lambda:source.read(1024*1024),b''):checksum.update(block)
 return checksum.hexdigest()

def _atomic_json(path,data):
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
 descriptor,pending=tempfile.mkstemp(prefix='.model-info-',dir=path.parent)
 try:
  with os.fdopen(descriptor,'w',encoding='utf-8') as output:
   json.dump(data,output,ensure_ascii=False,indent=2);output.write('\n');output.flush();os.fsync(output.fileno())
  os.replace(pending,path)
 finally:
  if os.path.exists(pending):os.unlink(pending)

def download_whisper(root,model):
 if model not in WHISPER_MODELS:raise ValueError('Unsupported Whisper model')
 root=Path(root).resolve();folder=root.parent/'models';folder.mkdir(parents=True,exist_ok=True)
 target=folder/('whisper-'+model)
 if whisper_installed(root,model):return {'model':model,'status':'ready','downloaded':False}
 if target.exists() or target.is_symlink():raise ValueError('An incomplete Whisper directory exists. Move it aside before retrying.')
 from huggingface_hub import HfApi,snapshot_download
 repository='mad1999/pho-whisper-tiny-ct2' if (model=='tiny' and os.environ.get('SPOOF_PHOWHISPER')=='1') else 'Systran/faster-whisper-'+model
 metadata=HfApi(token=False).model_info(repository,files_metadata=True)
 revision=metadata.sha
 expected={item.rfilename:item for item in metadata.siblings}
 if not isinstance(revision,str) or not __import__('re').fullmatch('[a-f0-9]{40}',revision):raise RuntimeError('Invalid model repository revision')
 with tempfile.TemporaryDirectory(prefix='.whisper-download-',dir=folder) as temporary:
  stage=Path(temporary)/'model'
  snapshot_download(repo_id=repository,revision=revision,local_dir=stage,token=False,
   allow_patterns=['config.json','model.bin','tokenizer.json','vocabulary.*','preprocessor_config.json','README.md','LICENSE*'],max_workers=2)
  for name in REQUIRED_WHISPER:
   path=stage/name
   if not path.is_file() or path.is_symlink() or not 0<path.stat().st_size<3_000_000_000:raise RuntimeError('Missing or invalid Whisper model file')
   item=expected.get(name)
   if item is None or item.size!=path.stat().st_size:raise RuntimeError('Whisper file size differs from repository metadata')
   lfs=getattr(item,'lfs',None)
   expected_sha=(lfs.get('sha256') if isinstance(lfs,dict) else getattr(lfs,'sha256',None)) if lfs else None
   if expected_sha:
    if _digest(path)!=expected_sha:raise RuntimeError('Whisper file SHA-256 mismatch')
   else:
    checksum=hashlib.sha1(('blob '+str(path.stat().st_size)+'\0').encode())
    with path.open('rb') as source:
     for block in iter(lambda:source.read(1024*1024),b''):checksum.update(block)
    if checksum.hexdigest()!=getattr(item,'blob_id',None):raise RuntimeError('Whisper file Git digest mismatch')
  from faster_whisper import WhisperModel
  check=WhisperModel(str(stage),device='cpu',compute_type='int8',local_files_only=True,cpu_threads=1)
  del check
  manifest={'repository':repository,'revision':revision,'files':{name:_digest(stage/name) for name in REQUIRED_WHISPER}}
  _atomic_json(stage/'SOURCE.json',manifest)
  os.replace(stage,target)
 return {'model':model,'status':'ready','downloaded':True,'revision':revision}

def download_piper(root,voice_id):
 root=Path(root).resolve()
 from voice_catalog import voice_info,verify_model
 info=voice_info(voice_id,root)
 if info.get('repository')!='rhasspy/piper-voices' or not __import__('re').fullmatch('[a-f0-9]{40}',info.get('revision','')):raise ValueError('Voice catalog has no pinned public revision')
 files=info.get('files',{})
 if len(files)!=2:raise ValueError('Voice catalog must contain exactly a model and its configuration')
 folder=root.parent/'models/piper';folder.mkdir(parents=True,exist_ok=True)
 model=folder/(voice_id+'.onnx');config=folder/(voice_id+'.onnx.json')
 if model.is_symlink() or config.is_symlink():raise ValueError('Refusing to replace model symlinks')
 if model.is_file() and config.is_file():
  verify_model(model);return {'voice_id':voice_id,'status':'ready','downloaded':False}
 if model.exists() or config.exists():raise ValueError('An incomplete Piper model exists. Move it aside before retrying.')
 from huggingface_hub import hf_hub_download
 with tempfile.TemporaryDirectory(prefix='.voice-download-',dir=folder) as temporary:
  temporary=Path(temporary);downloaded={}
  for name,expected in files.items():
   relative=Path(name)
   if relative.is_absolute() or '..' in relative.parts or relative.name not in (model.name,config.name):raise ValueError('Unsafe voice catalog path')
   path=Path(hf_hub_download(repo_id=info['repository'],filename=name,revision=info['revision'],local_dir=temporary,token=False))
   if path.is_symlink() or not path.is_file() or not 0<path.stat().st_size<=500_000_000:raise RuntimeError('Invalid Piper model file')
   if path.stat().st_size!=expected['size_bytes'] or _digest(path,'md5')!=expected['md5_digest']:raise RuntimeError('Piper model integrity check failed')
   downloaded[path.name]=path
  verify_model(downloaded[model.name])
  card_path=info['model_card_path']
  if Path(card_path).is_absolute() or '..' in Path(card_path).parts:raise ValueError('Unsafe model card path')
  card=Path(hf_hub_download(repo_id=info['repository'],filename=card_path,revision=info['revision'],local_dir=temporary,token=False))
  if not card.is_file() or card.stat().st_size>100_000:raise RuntimeError('Invalid model card')
  manifest={'voice_id':voice_id,'repository':info['repository'],'revision':info['revision'],'files':{name:_digest(path) for name,path in downloaded.items()}}
  os.replace(downloaded[config.name],config)
  try:os.replace(downloaded[model.name],model)
  except OSError:
   config.unlink(missing_ok=True);raise
  shutil.copyfile(card,folder/(voice_id+'.MODEL_CARD.txt'))
  _atomic_json(folder/(voice_id+'.SOURCE.json'),manifest)
 return {'voice_id':voice_id,'status':'ready','downloaded':True,'revision':info['revision']}

def main():
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parent)
 choice=parser.add_mutually_exclusive_group(required=True);choice.add_argument('--whisper',choices=WHISPER_MODELS);choice.add_argument('--piper')
 args=parser.parse_args()
 result=download_whisper(args.root,args.whisper) if args.whisper else download_piper(args.root,args.piper)
 print(json.dumps(result))

if __name__=='__main__':main()
