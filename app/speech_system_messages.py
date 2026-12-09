"""Localized application-owned voice responses; never translate user/device data."""
from speech_languages import selected
CODES=('en','de','fr','es','it','nl')
MESSAGES={
 'Powtórz proszę, nie zrozumiałam dokładnie.':('Please repeat that; I did not understand clearly.','Bitte wiederhole das, ich habe es nicht genau verstanden.','Veuillez répéter, je n’ai pas bien compris.','Repite, por favor; no entendí bien.','Ripeti, per favore; non ho capito bene.','Herhaal dat alsjeblieft, ik heb het niet goed verstaan.'),
 'Nie rozpoznałam polecenia lub urządzenia. Powtórz je dokładniej.':('I did not recognize the command or device. Please be more specific.','Befehl oder Gerät nicht erkannt. Bitte formuliere genauer.','Commande ou appareil non reconnu. Veuillez préciser.','No reconocí la orden o el dispositivo. Indícalo con más detalle.','Non ho riconosciuto il comando o il dispositivo. Specifica meglio.','Opdracht of apparaat niet herkend. Wees alsjeblieft specifieker.'),
 'Home Assistant nie potwierdził wykonania polecenia.':('Home Assistant did not confirm the action.','Home Assistant hat die Ausführung nicht bestätigt.','Home Assistant n’a pas confirmé l’action.','Home Assistant no confirmó la acción.','Home Assistant non ha confermato l’azione.','Home Assistant heeft de actie niet bevestigd.'),
 'Home Assistant nie wykonał całego polecenia.':('Home Assistant did not complete the entire request.','Home Assistant hat den Auftrag nicht vollständig ausgeführt.','Home Assistant n’a pas exécuté toute la demande.','Home Assistant no completó toda la orden.','Home Assistant non ha completato l’intera richiesta.','Home Assistant heeft niet de hele opdracht uitgevoerd.'),
 'Wykonano polecenie w Home Assistant.':('The Home Assistant action completed.','Der Home-Assistant-Auftrag wurde ausgeführt.','L’action Home Assistant est terminée.','La acción de Home Assistant se completó.','L’azione Home Assistant è stata completata.','De Home Assistant-opdracht is uitgevoerd.'),
 'Home Assistant nie zwrócił odpowiedzi głosowej.':('Home Assistant returned no spoken response.','Home Assistant hat keine Sprachantwort geliefert.','Home Assistant n’a fourni aucune réponse vocale.','Home Assistant no devolvió una respuesta de voz.','Home Assistant non ha restituito una risposta vocale.','Home Assistant heeft geen gesproken antwoord gegeven.'),
 'Nie mogę potwierdzić wykonania polecenia w Home Assistant. Nie ponawiam go automatycznie.':('I cannot confirm the Home Assistant action. I will not retry it automatically.','Ich kann den Home-Assistant-Auftrag nicht bestätigen und wiederhole ihn nicht automatisch.','Je ne peux pas confirmer l’action Home Assistant. Je ne la relance pas automatiquement.','No puedo confirmar la acción de Home Assistant. No la repetiré automáticamente.','Non posso confermare l’azione Home Assistant. Non la ripeterò automaticamente.','Ik kan de Home Assistant-actie niet bevestigen. Ik herhaal deze niet automatisch.'),
 'Nie wysłałam polecenia wyłączenia. Powiedz: wyłącz timer, na głośniku z timerem.':('I did not send a stop command. Say cancel the timer at the speaker with the timer.','Kein Stoppbefehl gesendet. Sage Timer stoppen am Lautsprecher mit dem Timer.','Aucune commande d’arrêt envoyée. Dites annule le minuteur près de son enceinte.','No envié la orden de detenerlo. Di cancela el temporizador junto a su altavoz.','Non ho inviato il comando di arresto. Di annulla il timer vicino al suo altoparlante.','Geen stopopdracht verstuurd. Zeg annuleer de timer bij de luidspreker met de timer.'),
 'Obsługa timerów jest teraz niedostępna. Nie ustawiłam timera.':('Timers are currently unavailable. I did not set a timer.','Timer sind derzeit nicht verfügbar. Ich habe keinen Timer gestellt.','Les minuteurs sont indisponibles. Aucun minuteur réglé.','Los temporizadores no están disponibles. No configuré ninguno.','I timer non sono disponibili. Non ho impostato alcun timer.','Timers zijn nu niet beschikbaar. Ik heb geen timer ingesteld.'),
 'wysłano wyłączenie, brak potwierdzenia z głośnika':('stop requested, not confirmed by the speaker','Stopp angefordert, vom Lautsprecher nicht bestätigt','arrêt demandé, non confirmé par l’enceinte','detención solicitada, sin confirmación del altavoz','arresto richiesto, non confermato dall’altoparlante','stop aangevraagd, niet bevestigd door de luidspreker'),
 'czas upłynął':('time elapsed','Zeit abgelaufen','temps écoulé','tiempo agotado','tempo scaduto','tijd verstreken'),
 'dzwoni':('ringing','klingelt','sonne','sonando','suona','gaat af'),
 'pozostało ':('remaining ','verbleibend ','temps restant ','tiempo restante ','tempo rimanente ','resterend '),
 'Dzwonek wyciszony.':('Alert silenced.','Signal stummgeschaltet.','Sonnerie coupée.','Alerta silenciada.','Suoneria silenziata.','Signaal gedempt.'),
 'Żaden timer teraz nie dzwoni.':('No timer is ringing.','Kein Timer klingelt.','Aucun minuteur ne sonne.','No está sonando ningún temporizador.','Nessun timer sta suonando.','Er gaat geen timer af.'),
 'Anulowano timerów: {count}.':('Timers cancelled: {count}.','Abgebrochene Timer: {count}.','Minuteurs annulés : {count}.','Temporizadores cancelados: {count}.','Timer annullati: {count}.','Geannuleerde timers: {count}.'),
 'Nie ma tu lokalnego timera. Timer zapisany na: {owners}. Powiedz „wyłącz timer” przy właściwym głośniku.':('No timer on this speaker. Timer stored on: {owners}. Say cancel the timer at that speaker.','Hier gibt es keinen Timer. Timer auf: {owners}. Sage Timer stoppen an diesem Lautsprecher.','Aucun minuteur ici. Minuteur sur : {owners}. Dites annule le minuteur près de cette enceinte.','No hay temporizador aquí. Está en: {owners}. Di cancela el temporizador junto a ese altavoz.','Nessun timer qui. Timer su: {owners}. Di annulla il timer vicino a quell’altoparlante.','Geen timer hier. Timer op: {owners}. Zeg annuleer de timer bij die luidspreker.'),
}

VI_MESSAGES={
 'Powtórz proszę, nie zrozumiałam dokładnie.':'Xin hãy nói lại, tôi chưa nghe rõ.',
 'Nie rozpoznałam polecenia lub urządzenia. Powtórz je dokładniej.':'Tôi chưa nhận ra yêu cầu, bạn vui lòng nói rõ hơn.',
 'Home Assistant nie potwierdził wykonania polecenia.':'Home Assistant chưa xác nhận lệnh này.',
 'Home Assistant nie wykonał całego polecenia.':'Home Assistant chưa thực hiện xong toàn bộ lệnh.',
 'Wykonano polecenie w Home Assistant.':'Đã thực hiện lệnh trên Home Assistant.',
 'Home Assistant nie zwrócił odpowiedzi głosowej.':'Home Assistant không trả về phản hồi.',
 'Nie mogę potwierdzić wykonania polecenia w Home Assistant. Nie ponawiam go automatycznie.':'Tôi không thể xác nhận lệnh trên Home Assistant nên sẽ không tự động thử lại.',
 'Nie wysłałam polecenia wyłączenia. Powiedz: wyłącz timer, na głośniku z timerem.':'Hãy nói hủy hẹn giờ tại loa đang chạy hẹn giờ.',
 'Obsługa timerów jest teraz niedostępna. Nie ustawiłam timera.':'Tính năng hẹn giờ hiện không khả dụng.',
 'wysłano wyłączenie, brak potwierdzenia z głośnika':'đã gửi yêu cầu tắt nhưng loa chưa xác nhận',
 'czas upłynął':'hết giờ',
 'dzwoni':'đang reo',
 'pozostało ':'còn lại ',
 'Dzwonek wyciszony.':'Đã tắt chuông.',
 'Żaden timer teraz nie dzwoni.':'Hiện không có hẹn giờ nào đang reo.',
 'Anulowano timerów: {count}.':'Đã hủy {count} hẹn giờ.',
 'Nie ma tu lokalnego timera. Timer zapisany na: {owners}. Powiedz „wyłącz timer” przy właściwym głośniku.':'Không có hẹn giờ trên loa này. Hẹn giờ đang ở {owners}.',
}

def message(root,text,**values):
 code=selected(root)
 if code=='pl': template=text
 elif code=='vi': template=VI_MESSAGES.get(text, dict(zip(CODES,MESSAGES[text]))['en'])
 else: template=dict(zip(CODES,MESSAGES[text])).get(code, dict(zip(CODES,MESSAGES[text]))['en'])
 return template.format(**values)
