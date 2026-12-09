"""Conservative countdown grammar for the supported speech languages.

Only explicit set/cancel/list commands match. Negated and descriptive requests
never create or cancel timers. Names are returned as data, not instructions.
"""
import re
from conversation_end import normalize

WORDS={
 'en':'one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty',
 'de':'eins zwei drei vier funf sechs sieben acht neun zehn elf zwolf dreizehn vierzehn funfzehn sechzehn siebzehn achtzehn neunzehn zwanzig',
 'fr':'un deux trois quatre cinq six sept huit neuf dix onze douze treize quatorze quinze seize dixsept dixhuit dixneuf vingt',
 'es':'uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciseis diecisiete dieciocho diecinueve veinte',
 'it':'uno due tre quattro cinque sei sette otto nove dieci undici dodici tredici quattordici quindici sedici diciassette diciotto diciannove venti',
 'nl':'een twee drie vier vijf zes zeven acht negen tien elf twaalf dertien veertien vijftien zestien zeventien achttien negentien twintig'}
NUMBERS={word:i for words in WORDS.values() for i,word in enumerate(words.split(),1)}
NUMBERS.update(a=1,an=1,eine=1,einen=1,einer=1,ein=1,une=1,una=1,um=1,
 thirty=30,forty=40,fifty=50,sixty=60,dreissig=30,vierzig=40,funfzig=50,sechzig=60,
 trente=30,quarante=40,cinquante=50,soixante=60,treinta=30,cuarenta=40,cincuenta=50,sesenta=60,
 trenta=30,quaranta=40,cinquanta=50,sessanta=60,dertig=30,veertig=40,vijftig=50,zestig=60)
UNITS={}
for scale,words in (
 (1,'second seconds sekunde sekunden seconde secondes segundo segundos secondo secondi seconden giay'),
 (60,'minute minutes minuten minuto minutos minuti minuut phut'),
 (3600,'hour hours stunde stunden heure heures hora horas ora ore uur uren gio tieng')):
 UNITS.update({word:scale for word in words.split()})

_VI_UNITS={'mot':1,'hai':2,'ba':3,'bon':4,'tu':4,'nam':5,'lam':5,'sau':6,'bay':7,'tam':8,'chin':9}
_VI_SINGLE={**_VI_UNITS,'muoi':10,'chuc':10}


def _vi_number(words):
 if len(words)==1:return _VI_SINGLE.get(words[0])
 if len(words)==2:
  a,b=words
  if a=='muoi' and b in _VI_UNITS:return 10+_VI_UNITS[b]
  ta=_VI_UNITS.get(a,0)
  if 2<=ta<=9 and b in ('muoi','chuc'):return ta*10
  if 2<=ta<=9 and b in ('mot','tu','lam'):return ta*10+_VI_UNITS[b]
 if len(words)==3:
  a,b,c=words
  ta=_VI_UNITS.get(a,0);uc=_VI_UNITS.get(c,0)
  if 2<=ta<=9 and b=='muoi' and 1<=uc<=9:return ta*10+uc
 return None


def number(words):
 if len(words)==1:
  if words[0].isdigit() and len(words[0])<=6:return int(words[0])
  val=NUMBERS.get(words[0])
  if val is not None:return val
 if len(words)==2 and NUMBERS.get(words[0],0)>=20 and 0<NUMBERS.get(words[1],0)<10:return NUMBERS[words[0]]+NUMBERS[words[1]]
 return _vi_number(words)


def duration(text):
 words=normalize(text).split();pending=[];total=0;seen=False;last_unit=0
 for word in words:
  if word in ('and','und','et','y','e','en','va') and not pending:continue
  if word=='ruoi' and seen and not pending and last_unit>=60:
   total+=last_unit//2;last_unit=0;continue
  if word in UNITS:
   scale=UNITS[word]
   if pending==['nua']:
    if scale<60:return None
    total+=scale//2;pending=[];seen=True;last_unit=0
    continue
   count=number(pending) if pending else 1
   if count is None:return None
   total+=count*scale;pending=[];seen=True;last_unit=scale
  else:pending.append(word)
 return total if seen and not pending and 1<=total<=86400 else None

PATTERNS=(
 (r'(?:set|start) (?:a |the )?timer(?: for)?(?: (.*))?',r'(?:cancel|stop|delete|turn off) (?:the |a )?timer(?: (.*))?',('cancel all timers','delete all timers'),('list timers','show timers','how much time is left','how much time is left on the timer')),
 (r'(?:stelle|stell|setze|starte) (?:einen |den )?timer(?: auf| fur)?(?: (.*))?',r'(?:stoppe|stop|beende|losche) (?:den |einen )?timer(?: (.*))?',('alle timer loschen','stoppe alle timer','losche alle timer'),('zeige timer','wie viel zeit bleibt','wie lange noch')),
 (r'(?:mets|met|regle|demarre) (?:un |le )?minuteur(?: pour| de)?(?: (.*))?',r'(?:annule|arrete|supprime) (?:le |un )?minuteur(?: (.*))?',('annule tous les minuteurs',),('combien de temps reste t il','liste les minuteurs')),
 (r'(?:pon|configura|inicia) (?:un |el )?temporizador(?: para| de)?(?: (.*))?',r'(?:cancela|deten|para|apaga) (?:el |un )?temporizador(?: (.*))?',('cancela todos los temporizadores',),('cuanto tiempo queda','muestra los temporizadores')),
 (r'(?:imposta|avvia|metti) (?:un |il )?timer(?: per| di)?(?: (.*))?',r'(?:annulla|ferma|spegni) (?:il |un )?timer(?: (.*))?',('annulla tutti i timer',),('quanto tempo rimane','mostra i timer')),
 (r'(?:zet|start|stel) (?:een |de )?(?:timer|afteltimer)(?: voor| op)?(?: (.*))?',r'(?:annuleer|stop|verwijder) (?:de |een )?(?:timer|afteltimer)(?: (.*))?',('annuleer alle timers','stop alle timers'),('hoeveel tijd is er over','toon timers')),
)

_VI_CANCEL_ALL={
 'huy tat ca hen gio','xoa tat ca hen gio','tat tat ca hen gio',
 'huy het hen gio','tat het hen gio','xoa het hen gio',
 'huy toan bo hen gio','huy tat ca timer','tat tat ca timer','xoa tat ca timer',
}
_VI_LIST={
 'con bao nhieu thoi gian','hen gio con bao nhieu thoi gian',
 'con may phut nua','hen gio con may phut nua',
 'con bao lau nua','hen gio con bao lau nua',
 'con bao nhieu phut nua','con bao nhieu giay nua',
 'xem hen gio','danh sach hen gio','kiem tra hen gio',
 'co hen gio nao khong','dang co hen gio nao','hen gio dang chay',
}
_VI_SILENCE={'tat chuong','ngung chuong','tat chuong hen gio'}
_VI_QUESTIONS=re.compile(r'\b(?:la gi|nhu the nao|the nao|tai sao|vi sao|co duoc khong|cach)\b')
_VI_CREATE_RE=re.compile(
 r'(?:(?:hay|vui long) )?(?:(?:dat|bat|tao|mo|cai) (?:bo )?(?:hen gio|dong ho dem nguoc|dem nguoc|timer)|(?:hen gio|dem nguoc))(?: (?:giup toi|cho toi|giup minh|cho minh|trong|sau|khoang|la))*(?: (.*))?'
)
_VI_CANCEL_RE=re.compile(
 r'(?:(?:hay|vui long) )?(?:huy|tat|dung|xoa|ngung) (?:bo )?(?:hen gio|dong ho dem nguoc|dem nguoc|timer)(?: (.*))?'
)


def _strip_vi_polite(text, *, keep_nua=False):
 tokens=('giup toi','cho toi','giup minh','cho minh','lam on','nhe','nha','di','voi') if keep_nua else ('giup toi','cho toi','giup minh','cho minh','lam on','nhe','nha','di','voi','nua')
 pat=re.compile(r'(?: (?:'+'|'.join(tokens)+r'))+$')
 return pat.sub('',text).strip()


def _parse_vi(text):
 if _VI_QUESTIONS.search(text):return None
 text_keep_nua=_strip_vi_polite(text,keep_nua=True)
 if text_keep_nua in _VI_CANCEL_ALL:return 'cancel_all',{}
 if text_keep_nua in _VI_LIST:return 'list',{}
 if text_keep_nua in _VI_SILENCE:return 'silence',{}
 vi_text=_strip_vi_polite(text,keep_nua=False)
 if vi_text in _VI_CANCEL_ALL:return 'cancel_all',{}
 if vi_text in _VI_SILENCE:return 'silence',{}
 match=_VI_CREATE_RE.fullmatch(vi_text)
 if match:
  tail=match[1] or '';name=''
  for marker in (' ten la ',' ten '):
   if marker in tail:tail,name=tail.split(marker,1);break
  seconds=duration(tail)
  if not seconds and vi_text.startswith('dem nguoc') and tail:
   return None  # Ignore descriptive phrases like "dem nguoc giao thua"
  return ('create',{'seconds':seconds,'name':name}) if seconds and len(name)<=60 else ('invalid',{})
 match=_VI_CANCEL_RE.fullmatch(vi_text)
 if match:
  name=match[1] or ''
  if len(name)>60 or re.search(r'\b(?:va|nhung|khong|vi|khi|and|then|but|und|nicht|not|dont|pas)\b',name):return None
  return 'cancel',{'name':name}
 return None


def parse(text):
 text=normalize(text)
 # Keep generic "stop" in the owner's due-only native path.
 for create,cancel,all_commands,list_commands in PATTERNS:
  if text in all_commands:return 'cancel_all',{}
  if text in list_commands:return 'list',{}
  match=re.fullmatch(create,text)
  if match:
   tail=match[1] or '';name=''
   for marker in (' named ',' called ',' namens ',' appele ',' llamado ',' chiamato ',' genaamd '):
    if marker in tail:tail,name=tail.split(marker,1);break
   seconds=duration(tail)
   return ('create',{'seconds':seconds,'name':name}) if seconds and len(name)<=60 else ('invalid',{})
  match=re.fullmatch(cancel,text)
  if match:
   name=match[1] or ''
   # Reject trailing procedural/descriptive clauses instead of broad matches.
   if len(name)>60 or re.search(r'\b(?:and|then|but|und|nicht|not|dont|pas)\b',name):return None
   return 'cancel',{'name':name}
 return _parse_vi(text)
