"""Saved audio -> local Whisper -> DeepSeek -> local Paulina -> Cast.

Does not change ARP, DNS, TLS or device configuration.
"""
import argparse
import ast
import datetime
import json
import logging
import os
from pathlib import Path
import time
import urllib.request
from speech_system_messages import message as system_message
from speech_languages import transcription_language,instruction
from speech_preferences import load as load_speech_preferences
from faster_whisper import WhisperModel
from audio_input import read_audio

ROOT = Path(__file__).parent


def api_key():
    configured = os.environ.get('DEEPSEEK_API_KEY')
    if configured:
        return configured
    raise RuntimeError('Set DEEPSEEK_API_KEY to use the optional DeepSeek backend')


def confident_general_question(question):
    """Only explicit general questions may skip retry, after HA no-match."""
    import re
    import unicodedata
    text = ''.join(c for c in unicodedata.normalize('NFKD', question.lower().replace('ł', 'l'))
                   if not unicodedata.combining(c))
    words = re.findall(r'[a-z0-9]+', text)
    home = ('wlacz', 'wylacz', 'zapal', 'zgas', 'ustaw', 'nastaw', 'otw', 'zamkn',
            'sciem', 'rozjas', 'swiatl', 'lamp', 'oswietl', 'temperatur', 'wilgot',
            'czuj', 'ogrzew', 'termost', 'rolet', 'zaluz', 'gniazd', 'drzwi',
            'bram', 'wentyl', 'klimat', 'odkurz', 'glosn', 'telewiz', 'timer',
            'minutnik', 'alarm', 'dom', 'mieszkan', 'pokoj', 'pokoju', 'gabine',
            'kuch', 'salon', 'sypial', 'lazien', 'garaz', 'balkon', 'ogrod')
    if any(w.startswith(home) for w in words):
        return False
    normalized = ' '.join(words)
    number = r'(?:[0-9]+|zero|jeden|jedna|dwa|dwie|trzy|cztery|piec|szesc|siedem|osiem|dziewiec|dziesiec)'
    if re.fullmatch(r'ile (?:jest|to jest|to|wynosi) ' + number +
                    r' (?:plus|minus|razy|podzielone przez) ' + number, normalized):
        return True
    return len(words) >= 4 and bool(re.match(
        r'^(?:dlaczego |kim (?:jest|byl|byla) |co (?:to jest|oznacza) |wyjasnij (?:czym|dlaczego) )',
        normalized))


def short_unresolved_action(question):
    import re
    from conversation_end import normalize
    words=normalize(question).split()
    if not words or len(words)>6:return False
    if any(w in words for w in ('i','oraz','jesli','gdy','potem','nastepnie')):return False
    if words[0]=='prosze':words=words[1:]
    return bool(words and re.fullmatch(r'wlacz|wylacz|ustaw|nastaw|otworz|zamknij|zapal|zgas|anuluj|zatrzymaj',words[0]))

def local_answer(question, history=None):
    """Music / timer / Home Assistant only. Returns None when no local
    intent matched, so the caller can use another backend (e.g. Live API)
    instead of the text LLM. No transcription retry."""
    from local_music import handle as handle_music
    music_response = handle_music(question, ROOT)
    if music_response is not None:
        return music_response
    from mini_timers import handle as handle_timer
    timer_response = handle_timer(question, root=ROOT)
    if timer_response is not None:
        return timer_response
    from ha_local_assist import handle
    return handle(question, history=history, root=ROOT, outcome={})


def answer(question, history=None, retry_transcription=None):
    from local_music import handle as handle_music
    music_response=handle_music(question,ROOT)
    if music_response is not None:return music_response
    from mini_timers import handle as handle_timer
    timer_response=handle_timer(question,root=ROOT)
    if timer_response is not None:return timer_response
    from ha_local_assist import handle
    outcome={}
    kwargs={'outcome':outcome}
    local_response = handle(question, history=history, root=ROOT, **kwargs)
    if local_response is not None:
        return local_response
    # Only an explicit no-match with no successful/failed actions permits retry.
    # Disabled/unavailable HA and ambiguous dispatch failures never enter here.
    if (retry_transcription is not None and outcome.get('route')=='fallback'
            and not confident_general_question(question)):
        candidate=retry_transcription()
        if isinstance(candidate,str) and candidate.strip():
            candidate=candidate.strip()
            from conversation_end import matches
            from speech_preferences import load
            if matches(candidate,load(ROOT)['conversation_end_phrases']):return ''
            if candidate!=question:
                question=candidate
                timer_response=handle_timer(question,root=ROOT)
                if timer_response is not None:return timer_response
                local_response=handle(question,history=history,root=ROOT)
                if local_response is not None:return local_response
    if outcome.get('route')=='fallback' and short_unresolved_action(question):
        return system_message(ROOT,'Nie rozpoznałam polecenia lub urządzenia. Powtórz je dokładniej.')
    path=ROOT/'assistant_backend.json'
    backend=json.loads(path.read_text(encoding='utf-8-sig')).get('backend','deepseek') if path.exists() else 'deepseek'
    if backend in ('openai','live'):
        from openai_api_backend import answer as api_answer
        return api_answer(question,history=history)
    if backend=='codex':
        from codex_backend import answer as codex_answer
        return codex_answer(question,history=history)
    if backend!='deepseek':
        raise ValueError('Unknown assistant backend')
    return _deepseek_answer(question,history=history)


def _deepseek_answer(question, history=None):
    if not isinstance(question, str):
        raise ValueError('question must be a string')
    previous = []
    if history is not None:
        if not isinstance(history, (list, tuple)) or len(history) % 2:
            raise ValueError('history must contain complete user/assistant pairs')
        for index, message in enumerate(history):
            expected = 'user' if index % 2 == 0 else 'assistant'
            if (not isinstance(message, dict) or message.get('role') != expected
                    or not isinstance(message.get('content'), str)):
                raise ValueError('history must contain only user/assistant string messages in pairs')
            previous.append({'role': expected, 'content': message['content']})
    now = datetime.datetime.now().strftime('%H:%M')
    body = json.dumps({'model': 'deepseek-chat', 'messages': [
        {'role': 'system', 'content': instruction(ROOT)+' You are a home assistant. Answer in one short spoken sentence. '
         'Odpowiedź będzie czytana na głos. Interpretuj drobne błędy transkrypcji według najbardziej prawdopodobnego znaczenia, '
         'bez wytykania ich użytkownikowi. Bieżący czas: ' + now + '. Nie masz dostępu do bieżącej pogody.'},
        *previous, {'role': 'user', 'content': question}], 'stream': False, 'max_tokens': 120}).encode()
    request = urllib.request.Request('https://api.deepseek.com/chat/completions', data=body,
                                    headers={'Authorization': 'Bearer ' + api_key(), 'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=25) as response:
        result = json.loads(response.read())
    return result['choices'][0]['message']['content'].strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('audio', type=Path)
    parser.add_argument('--model', default='small', choices=['tiny', 'base', 'small', 'medium'])
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s',
                        handlers=[logging.FileHandler(ROOT / 'speech_pipeline.log', encoding='utf-8'), logging.StreamHandler()])
    started = time.monotonic()
    report = {'source': str(args.audio), 'model': args.model}
    try:
        if not args.audio.is_file():
            raise FileNotFoundError(args.audio)
        model = WhisperModel(args.model, device='cpu', compute_type='int8', local_files_only=True)
        pcm = read_audio(args.audio)
        report['audio_seconds'] = round(len(pcm) / 16000, 3)
        segments, _ = model.transcribe(pcm, language=transcription_language(load_speech_preferences(ROOT)), beam_size=5, vad_filter=False)
        question = ' '.join(segment.text for segment in segments).strip()
        report['question'] = question
        report['stt_seconds'] = round(time.monotonic()-started, 3)
        logging.info('Whisper: %r', question)
        if not question:
            raise RuntimeError('No speech recognized; skipping LLM and playback')
        text = answer(question)
        report['answer'] = text
        logging.info('DeepSeek: %r', text)
        from test_cast_isolated import main as speak_on_mini
        playback = speak_on_mini(text, report_name='pipeline_cast_result.json')
        report['playback'] = playback
        if not playback.get('finished'):
            raise RuntimeError('Mini did not confirm completed playback')
    except Exception as error:
        report['error'] = str(error)
        logging.exception('Saved-audio pipeline failed')
    finally:
        report['elapsed_seconds'] = round(time.monotonic()-started, 3)
        (ROOT / 'speech_pipeline_result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
