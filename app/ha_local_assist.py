"""Use HA's built-in conversation agent first, then the existing LLM on no match.

No custom command grammar. Conversation context lives in RAM only. Once a request
may have executed, errors never cause a second attempt or an LLM replay.
"""
import json
import logging
from pathlib import Path
import re
import threading
import time

from speech_system_messages import message as system_message
from speech_languages import selected
from ha_entity_catalog import Client
from privacy import metric, transcript_diagnostic

ROOT = Path(__file__).resolve().parent
NATIVE_AGENT = 'conversation.home_assistant'
NO_MATCH = {'no_intent_match', 'no_valid_targets'}


def diagnostic_hints(question):
    # Only counters/booleans are logged, never tokens or unrecognized words.
    import unicodedata
    folded = ''.join(c for c in unicodedata.normalize('NFKD', question.lower().replace('ł', 'l'))
                     if not unicodedata.combining(c))
    words = re.findall(r'[a-z0-9]+', folded)
    return {'input_word_count': len(words),
        'office_word_seen': any(w.startswith(('gabinet', 'gabinec', 'biur', 'office')) for w in words),
        'light_word_seen': any(w.startswith(('swiatl', 'oswietl', 'lamp')) for w in words)}


def unpack(result):
    if result.get('isError'): raise RuntimeError('HA MCP tool error')
    data = result.get('structuredContent')
    if data is None:
        data = json.loads(next(i['text'] for i in result.get('content', []) if i.get('type') == 'text'))
    if isinstance(data.get('data'), dict): data = data['data']
    if data.get('success') is False or data.get('partial'):
        raise RuntimeError('HA MCP incomplete response')
    return data


def speech(response):
    value = response.get('speech', {}).get('plain', {}).get('speech')
    if isinstance(value, str) and value.strip(): return value.strip()
    value = response.get('speech', {}).get('ssml', {}).get('speech')
    if isinstance(value, str):
        import html
        return html.unescape(re.sub(r'<[^>]*>', '', value)).strip()
    return ''


class Router:
    def __init__(self):
        self.lock = threading.RLock()
        self.client = None
        self.prepared_at = 0
        self.conversation_id = None
        self.last_local = 0

    def tool(self, name, arguments):
        return unpack(self.client.rpc('tools/call', {'name': name, 'arguments': arguments}))

    def prepare(self):
        if self.client is None:
            self.client = Client(timeout=3)
        if time.monotonic() - self.prepared_at > 900 or not self.prepared_at:
            # Acknowledgement belongs to this direct MCP session, not the LLM.
            self.tool('ha_get_skill_guide', {'file': 'references/device-control.md'})
            self.prepared_at = time.monotonic()

    def clear_context(self):
        self.conversation_id = None
        self.last_local = 0

    def warm(self, root):
        import os
        if os.environ.get('SPOOF_BYPASS_HA') == '1': return
        try:
            policy = json.loads((Path(root)/'ha_local_assist.json').read_text(encoding='utf-8-sig'))
            if policy.get('enabled') is not True: return
            with self.lock:
                self.prepare()
                self.tool('ha_call_service', {'ws_command': 'conversation/prepare',
                    'data': {'language': policy.get('language', selected(root)), 'agent_id': NATIVE_AGENT}})
        except Exception as error:
            logging.info('[ha-local] warm error_type=%s', type(error).__name__)
            self.client = None
            self.prepared_at = 0

    def handle(self, question, history=None, root=ROOT, outcome=None):
        import os
        if os.environ.get('SPOOF_BYPASS_HA') == '1': return None
        if not isinstance(question, str) or not question.strip(): return None
        path = Path(root)/'ha_local_assist.json'
        if not path.exists(): return None
        started = time.monotonic()
        route, response_type, error_code, target_count = 'error', None, None, 0
        dispatched = False
        with self.lock:
            try:
                policy = json.loads(path.read_text(encoding='utf-8-sig'))
                if policy.get('enabled') is False:
                    self.clear_context()
                    return None
                if policy.get('enabled') is not True: raise ValueError('Invalid local Assist switch')
                if policy.get('agent_id', NATIVE_AGENT) != NATIVE_AGENT:
                    raise ValueError('Local route must never select an AI agent')
                language = policy.get('language', selected(root))
                if not isinstance(language, str) or not re.fullmatch(r'[a-z]{2}(?:-[A-Za-z]{2})?', language):
                    raise ValueError('Invalid language')
                if not history or time.monotonic() - self.last_local > 300:
                    self.clear_context()
                self.prepare()
                from local_temperature import lookup,answer as temperature_answer
                temperature=lookup(question,root)
                if temperature is not None:
                    state=self.tool('ha_get_state',{'entity_id':temperature['entity_id'],
                        'fields':['entity_id','state','attributes'],
                        'attribute_keys':['device_class','unit_of_measurement']})
                    result_text=temperature_answer(temperature,state)
                    route='handled';response_type='query_answer';target_count=1
                    self.last_local=time.monotonic()
                    return result_text
                data = {'text': question, 'language': language, 'agent_id': NATIVE_AGENT}
                if self.conversation_id: data['conversation_id'] = self.conversation_id
                device = policy.get('device_id')
                if device:
                    if not isinstance(device, str) or not re.fullmatch(r'[a-f0-9]{32}', device):
                        raise ValueError('Invalid HA source device')
                    data['device_id'] = device
                dispatched = True
                result = self.tool('ha_call_service', {'ws_command': 'conversation/process', 'data': data})
                # WebSocket calls return result; the service-response form is
                # accepted for diagnostics, never issued as an automatic retry.
                conversation = result.get('result', result.get('service_response'))
                if not isinstance(conversation, dict): raise ValueError('Missing conversation result')
                response = conversation.get('response')
                if not isinstance(response, dict): raise ValueError('Missing native response')
                response_type = response.get('response_type')
                details = response.get('data', {})
                successes, failures = details.get('success', []), details.get('failed', [])
                target_count = len(successes) if isinstance(successes, list) else 0
                if response_type == 'error':
                    code = details.get('code')
                    error_code = code if code in NO_MATCH | {'failed_to_handle', 'unknown'} else 'other'
                    self.clear_context()
                    if code in NO_MATCH and not successes and not failures:
                        route = 'fallback'
                        return None
                    route = 'handled_error'
                    return speech(response) or system_message(root,'Home Assistant nie potwierdził wykonania polecenia.')
                if response_type not in ('action_done', 'query_answer'):
                    raise ValueError('Unexpected native response type')
                route = 'handled_partial' if failures else 'handled'
                self.conversation_id = conversation.get('conversation_id')
                self.last_local = time.monotonic()
                answer = speech(response)
                if answer: return answer
                if failures: return system_message(root,'Home Assistant nie wykonał całego polecenia.')
                return system_message(root,'Wykonano polecenie w Home Assistant.') if response_type == 'action_done' else system_message(root,'Home Assistant nie zwrócił odpowiedzi głosowej.')
            except Exception as error:
                self.client = None
                self.prepared_at = 0
                self.clear_context()
                logging.warning('[ha-local] failed error_type=%s dispatched=%s', type(error).__name__, dispatched)
                # Before dispatch, HA could not have performed the voice request.
                # Configuration mistakes stay visible instead of selecting an LLM.
                if not dispatched and not isinstance(error, (ValueError, KeyError, TypeError)):
                    route = 'unavailable_fallback'
                    return None
                return system_message(root,'Nie mogę potwierdzić wykonania polecenia w Home Assistant. Nie ponawiam go automatycznie.')
            finally:
                if outcome is not None:
                    outcome['route']=route
                elapsed = round(time.monotonic() - started, 3)
                logging.info('[ha-local] route=%s response_type=%s elapsed_seconds=%s', route, response_type, elapsed)
                try:
                    metric(root, 'local_ha', {'route': route, 'response_type': response_type
                        if response_type in ('action_done', 'query_answer', 'error') else None,
                        'error_code': error_code, 'elapsed_seconds': elapsed, 'target_count': target_count,
                        **diagnostic_hints(question)})
                except OSError: pass
                try:
                    transcript_diagnostic(root,question,{'route':route,'response_type':response_type,
                        'error_code':error_code,'elapsed_seconds':elapsed})
                except (OSError,ValueError,TypeError):
                    logging.warning('[ha-local] transcript diagnostic unavailable')


_router = Router()


def handle(question, history=None, root=ROOT, outcome=None):
    return _router.handle(question, history=history, root=root, outcome=outcome)


def warm(root=ROOT):
    threading.Thread(target=_router.warm, args=(root,), name='ha-local-warm', daemon=True).start()


def clear_context():
    # Voice turns are serialized by Engine; warmup never writes conversation IDs.
    _router.clear_context()
