"""Validated live speech settings shared by Whisper, Piper and the panel."""
import copy,json,re
from conversation_end import DEFAULT_PHRASES
from pathlib import Path
ROOT=Path(__file__).resolve().parent
DEFAULT_PROMPT='Nazwy pomieszczeń: gabinet, w gabinecie, biuro, w biurze, łazienka, w łazience, kuchnia, w kuchni, salon, w salonie, sypialnia, w sypialni, garderoba, w garderobie, korytarz, na korytarzu. Polecenia domowe: Włącz światła w gabinecie. Wyłącz światła w gabinecie. Włącz światło w kuchni. Wyłącz światło w kuchni. Jaka jest temperatura w łazience?'
DEFAULT_ALIASES={'office':['gabinet','gabinec','biur'],'bathroom':['lazien'],
 'bedroom':['sypial'],'kitchen':['kuchni'],'living room':['salon'],
 'hallway':['korytarz','przedpok'],'wardrobe':['garderob']}
DEFAULTS={'music_language':'auto','music_aliases':{},'whisper_model':'base','whisper_beam_size':3,'whisper_prompt':DEFAULT_PROMPT,'room_aliases':DEFAULT_ALIASES,
 'piper_voice':'pl_PL-gosia-medium','piper_speed':1.0,'speech_delivery_mode':'buffered',
 'speech_end_silence':0.5,'speech_endpoint_mode':'observe','followup_idle_seconds':4.0,'conversation_end_phrases':DEFAULT_PHRASES}
DEFAULTS.update(speech_language='pl',whisper_language='pl')

def validate(data):
 if not isinstance(data,dict) or set(data)-set(DEFAULTS):raise ValueError('Nieznane ustawienie mowy.')
 result={**copy.deepcopy(DEFAULTS),**data}
 if result['speech_endpoint_mode'] not in ('vad','observe','hybrid'):raise ValueError('Nieprawidłowy tryb kończenia nasłuchu.')
 if result['speech_delivery_mode'] not in ('buffered','streamed'):raise ValueError('Nieprawidłowy tryb wysyłania mowy.')
 from speech_languages import WHISPER_MODELS,normalize_language
 if result['whisper_model'] not in WHISPER_MODELS:raise ValueError('Nieprawidłowy model Whispera.')
 result['speech_language']=normalize_language(result['speech_language'])
 result['whisper_language']=normalize_language(result['whisper_language'],allow_auto=True)
 if type(result['whisper_beam_size']) is not int or result['whisper_beam_size'] not in (1,3,5):raise ValueError('Nieprawidłowa dokładność Whispera.')
 from music_intents import supported_languages
 if result['music_language']!='auto' and result['music_language'] not in supported_languages():raise ValueError('Unsupported music language')
 aliases=result['music_aliases']
 if not isinstance(aliases,dict) or len(aliases)>50:raise ValueError('Invalid music aliases')
 if any(not isinstance(k,str) or not isinstance(v,str) or not 1<=len(k.strip())<=500 or not 1<=len(v.strip())<=500 or any(ord(c)<32 for c in k+v) for k,v in aliases.items()):raise ValueError('Invalid music alias')
 if len({k.strip().casefold() for k in aliases})!=len(aliases):raise ValueError('Duplicate music alias')
 result['music_aliases']={k.strip():v.strip() for k,v in aliases.items()}
 prompt=result['whisper_prompt']
 if not isinstance(prompt,str) or not 1<=len(prompt.strip())<=2000:raise ValueError('Podpowiedź Whispera musi mieć 1–2000 znaków.')
 if any(ord(c)<32 and c not in '\n\t' for c in prompt):raise ValueError('Nieprawidłowy tekst podpowiedzi.')
 aliases=result['room_aliases']
 if not isinstance(aliases,dict) or len(aliases)>30:raise ValueError('Nieprawidłowe mapowanie pokoi.')
 clean={}
 for area,words in aliases.items():
  if not isinstance(area,str) or not 1<=len(area.strip())<=80 or any(ord(c)<32 for c in area):raise ValueError('Nieprawidłowa nazwa pokoju.')
  if not isinstance(words,list) or len(words)>30 or any(not isinstance(w,str) or not 1<=len(w.strip())<=60 or any(ord(c)<32 for c in w) for w in words):raise ValueError('Nieprawidłowe aliasy pokoju.')
  clean[area.strip().lower()]=list(dict.fromkeys(w.strip() for w in words))
 result['room_aliases']=clean
 if not isinstance(result['piper_voice'],str) or not re.fullmatch(r'[a-z]{2}_[A-Z]{2}-[a-zA-Z0-9_]+-(?:x_low|low|medium|high|edge)',result['piper_voice']):raise ValueError('Nieprawidłowy głos Pipera.')
 if result['piper_voice'].split('_',1)[0]!=result['speech_language']:raise ValueError('Język głosu Pipera musi być zgodny z językiem odpowiedzi.')
 speed=result['piper_speed']
 if isinstance(speed,bool) or not isinstance(speed,(int,float)) or not .7<=speed<=1.4:raise ValueError('Tempo musi być od 0,7 do 1,4.')
 for key,low,high in [('speech_end_silence',.35,1.2),('followup_idle_seconds',2,10)]:
  value=result[key]
  if isinstance(value,bool) or not isinstance(value,(int,float)) or not low<=value<=high:raise ValueError('Nieprawidłowy czas nasłuchu.')
 phrases=result['conversation_end_phrases']
 if not isinstance(phrases,list) or not 1<=len(phrases)<=40 or any(not isinstance(p,str) or not 1<=len(p.strip())<=80 or any(ord(c)<32 for c in p) for p in phrases):raise ValueError('Nieprawidłowe komendy kończące rozmowę.')
 result['conversation_end_phrases']=list(dict.fromkeys(p.strip() for p in phrases))
 return result

def load(root=ROOT):
 path=Path(root)/'speech_preferences.json'
 if not path.exists():return copy.deepcopy(DEFAULTS)
 return validate(json.loads(path.read_text(encoding='utf-8-sig')))
