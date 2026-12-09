"""Speech profiles are independent of the dashboard's browser language."""
import json
from pathlib import Path

WHISPER_MODELS=('tiny','base','small','medium')
PROFILES={
 'pl':{'name':'Polski','english_name':'Polish','voice':'pl_PL-gosia-medium',
  'preview':'Dzień dobry. To próbka polskiego głosu Twojego domowego asystenta.',
  'prompt':'Polecenia domowe: włącz światło, wyłącz światło, ustaw timer, jaka jest temperatura?',
  'end_phrases':['stop','koniec','dziękuję','to wszystko']},
 'en':{'name':'English','english_name':'English','voice':'en_US-lessac-medium',
  'preview':'Hello. This is a sample of your local home assistant voice.',
  'prompt':'Home assistant commands: turn on the lights, turn off the lights, set a timer, what is the temperature?',
  'end_phrases':['stop','thank you','thanks','that is all']},
 'de':{'name':'Deutsch','english_name':'German','voice':'de_DE-thorsten-medium',
  'preview':'Guten Tag. Dies ist eine Sprachprobe deines lokalen Assistenten.',
  'prompt':'Haussteuerung: Licht einschalten, Licht ausschalten, Timer stellen, wie hoch ist die Temperatur?',
  'end_phrases':['stop','stopp','danke','das ist alles']},
 'fr':{'name':'Français','english_name':'French','voice':'fr_FR-siwis-medium',
  'preview':'Bonjour. Voici un exemple de la voix de votre assistant local.',
  'prompt':'Commandes domotiques : allume la lumière, éteins la lumière, règle un minuteur, quelle est la température ?',
  'end_phrases':['stop','merci','c est tout']},
 'es':{'name':'Español','english_name':'Spanish','voice':'es_ES-davefx-medium',
  'preview':'Hola. Esta es una muestra de la voz de tu asistente local.',
  'prompt':'Domótica: enciende la luz, apaga la luz, pon un temporizador, cuál es la temperatura?',
  'end_phrases':['stop','gracias','eso es todo']},
 'it':{'name':'Italiano','english_name':'Italian','voice':'it_IT-paola-medium',
  'preview':'Buongiorno. Questa è una prova della voce del tuo assistente locale.',
  'prompt':'Domotica: accendi la luce, spegni la luce, imposta un timer, qual è la temperatura?',
  'end_phrases':['stop','grazie','e tutto']},
 'nl':{'name':'Nederlands','english_name':'Dutch','voice':'nl_NL-pim-medium',
  'preview':'Hallo. Dit is een voorbeeld van de stem van je lokale assistent.',
  'prompt':'Huisbediening: doe het licht aan, doe het licht uit, zet een timer, wat is de temperatuur?',
  'end_phrases':['stop','bedankt','dank je','dat is alles']},
 'vi':{'name':'Tiếng Việt','english_name':'Vietnamese','voice':'vi_VN-hoaimy-edge',
  'preview':'Xin chào. Đây là giọng nói tiếng Việt của trợ lý ảo tại nhà.',
  'prompt':'Lệnh điều khiển nhà thông minh: bật đèn, tắt đèn, đặt hẹn giờ, mấy giờ rồi?',
  'end_phrases':['dừng','stop','cảm ơn','xong rồi','hết rồi']},
}

def normalize_language(value,allow_auto=False):
 if not isinstance(value,str):raise ValueError('Invalid speech language')
 value=value.strip().lower().replace('_','-').split('-')[0]
 if value=='ge':value='de'
 if value in PROFILES or allow_auto and value=='auto':return value
 raise ValueError('Unsupported speech language')

def selected(root):
 path=Path(root)/'speech_preferences.json'
 try:data=json.loads(path.read_text(encoding='utf-8-sig'))
 except FileNotFoundError:return 'pl'  # Preserve older installations.
 return normalize_language(data.get('speech_language','pl'))

def transcription_language(settings):
 value=normalize_language(settings.get('whisper_language','pl'),allow_auto=True)
 return None if value=='auto' else value

def instruction(root):
 code=selected(root)
 return 'Respond in '+PROFILES[code]['english_name']+' ('+code+'). This explicit speech-language choice takes precedence over examples in other languages. Use concise, natural speech without Markdown. Preserve device names and entity identifiers.'

def installation_preferences(language='en',model='base',whisper_language=None,voice=None):
 code=normalize_language(language)
 if model not in WHISPER_MODELS:raise ValueError('Unsupported Whisper model')
 return {'speech_language':code,'whisper_language':normalize_language(whisper_language or code,allow_auto=True),
         'whisper_model':model,'whisper_prompt':PROFILES[code]['prompt'],'room_aliases':{},
         'piper_voice':voice or PROFILES[code]['voice'],'conversation_end_phrases':PROFILES[code]['end_phrases']}

def duration_text(seconds,language):
 names={
  'en':(('hour','hours'),('minute','minutes'),('second','seconds')),
  'de':(('Stunde','Stunden'),('Minute','Minuten'),('Sekunde','Sekunden')),
  'fr':(('heure','heures'),('minute','minutes'),('seconde','secondes')),
  'es':(('hora','horas'),('minuto','minutos'),('segundo','segundos')),
  'it':(('ora','ore'),('minuto','minuti'),('secondo','secondi')),
  'nl':(('uur','uur'),('minuut','minuten'),('seconde','seconden')),
  'vi':(('giờ','giờ'),('phút','phút'),('giây','giây'))}
 units=names.get(language,names['en']);remaining=max(0,int(round(seconds)));parts=[]
 for scale,forms in zip((3600,60,1),units):
  count,remaining=divmod(remaining,scale)
  if count:parts.append(str(count)+' '+forms[0 if count==1 else 1])
 return ' '.join(parts) or '0 '+units[2][1]

TIMER_MESSAGES={
 'created':{'pl':'Ustawiono timer na {duration}.','en':'Timer set for {duration}.','de':'Timer auf {duration} gestellt.','fr':'Minuteur réglé pour {duration}.','es':'Temporizador configurado para {duration}.','it':'Timer impostato per {duration}.','nl':'Timer ingesteld op {duration}.','vi':'Đã đặt hẹn giờ {duration}.'},
 'remove_requested':{'pl':'Wysyłam polecenie wyłączenia timera.','en':'Sending the request to stop the timer.','de':'Ich sende den Befehl zum Stoppen des Timers.','fr':'J’envoie la demande d’arrêt du minuteur.','es':'Envío la orden para detener el temporizador.','it':'Invio il comando per fermare il timer.','nl':'Ik stuur de opdracht om de timer te stoppen.','vi':'Đang gửi lệnh tắt hẹn giờ.'},
 'set':{'pl':'Timer ustawiony.','en':'Timer set.','de':'Timer gestellt.','fr':'Minuteur réglé.','es':'Temporizador configurado.','it':'Timer impostato.','nl':'Timer ingesteld.','vi':'Đã đặt hẹn giờ.'},
 'cancelled':{'pl':'Timer anulowany.','en':'Timer cancelled.','de':'Timer abgebrochen.','fr':'Minuteur annulé.','es':'Temporizador cancelado.','it':'Timer annullato.','nl':'Timer geannuleerd.','vi':'Đã hủy hẹn giờ.'},
 'duration_needed':{'pl':'Na jaki czas ustawić timer? Podaj liczbę i jednostkę.','en':'How long should the timer run? Say a number and a unit.','de':'Für wie lange? Nenne eine Zahl und eine Zeiteinheit.','fr':'Pour combien de temps ? Indiquez un nombre et une unité.','es':'¿Durante cuánto tiempo? Indica un número y una unidad.','it':'Per quanto tempo? Indica un numero e un’unità.','nl':'Voor hoe lang? Noem een getal en een tijdseenheid.','vi':'Bạn muốn đặt hẹn giờ bao lâu? Hãy nói số và đơn vị thời gian.'},
 'none':{'pl':'Nie ma aktywnych timerów.','en':'There are no active timers.','de':'Es gibt keine aktiven Timer.','fr':'Aucun minuteur actif.','es':'No hay temporizadores activos.','it':'Non ci sono timer attivi.','nl':'Er zijn geen actieve timers.','vi':'Hiện không có hẹn giờ nào đang chạy.'},
 'not_found':{'pl':'Nie ma takiego aktywnego timera.','en':'There is no matching active timer.','de':'Kein passender aktiver Timer gefunden.','fr':'Aucun minuteur actif correspondant.','es':'No hay un temporizador activo con ese nombre.','it':'Non c’è un timer attivo con quel nome.','nl':'Er is geen bijbehorende actieve timer.','vi':'Không tìm thấy hẹn giờ phù hợp.'},
 'ambiguous':{'pl':'Jest kilka timerów. Podaj nazwę lub powiedz: anuluj wszystkie timery.','en':'There are several timers. Say a name or cancel all timers.','de':'Es gibt mehrere Timer. Nenne einen Namen oder sage: alle Timer abbrechen.','fr':'Il y a plusieurs minuteurs. Indiquez un nom ou annulez tous les minuteurs.','es':'Hay varios temporizadores. Indica un nombre o cancela todos.','it':'Ci sono più timer. Indica un nome o annullali tutti.','nl':'Er zijn meerdere timers. Noem een naam of annuleer alle timers.','vi':'Có nhiều hẹn giờ đang chạy. Hãy nói tên hẹn giờ hoặc nói hủy tất cả hẹn giờ.'},
 'clarify':{'pl':'Nie rozpoznałam polecenia timera. Powiedz: ustaw timer, anuluj timer albo ile zostało.','en':'I did not recognize the timer command. Say set a timer, cancel the timer, or how much time is left.','de':'Timer-Befehl nicht erkannt. Sage: Timer stellen, Timer abbrechen oder wie viel Zeit bleibt.','fr':'Commande non reconnue. Dites : régler un minuteur, annuler le minuteur ou combien de temps reste-t-il.','es':'No reconocí la orden. Di: pon un temporizador, cancela el temporizador o cuánto tiempo queda.','it':'Comando non riconosciuto. Di: imposta un timer, annulla il timer o quanto tempo rimane.','nl':'Timeropdracht niet herkend. Zeg: zet een timer, annuleer de timer of hoeveel tijd is er over.','vi':'Tôi chưa nhận ra lệnh hẹn giờ. Hãy nói đặt hẹn giờ, hủy hẹn giờ hoặc còn bao nhiêu thời gian.'},
}

def timer_message(root,key,**values):
 entry=TIMER_MESSAGES[key]
 return entry.get(selected(root),entry['en']).format(**values)
