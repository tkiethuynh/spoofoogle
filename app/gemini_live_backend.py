"""Gemini Live API (native audio) backend for the Mini voice agent.

Supports both turn-based (`run_turn`) and chunk-streamed output (`stream_turn`)
against the BidiGenerateContent WebSocket: 16kHz s16 PCM in, 24kHz s16 PCM out.
Maintains a pre-warmed standby WebSocket session (`setupComplete`) so voice
turns skip the ~0.8-1.9s TLS + setup handshake.
"""
import asyncio
import base64
import concurrent.futures
import json
import logging
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parent
WS_URL = ('wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.'
          'GenerativeService.BidiGenerateContent')
DEFAULT_MODEL = 'gemini-4-live'
DEFAULT_VOICE = 'Aoede'
SEND_CHUNK = 8192
OUT_CHUNK_BYTES = 4800  # 100 ms of 24kHz s16 mono
SILENCE_MS = 800
MAX_WARM_AGE = 120  # seconds before rotating standby setupComplete session (Google closes idle ~3-4m)
_BACKOFF_STEPS = (5, 15, 60, 120)


def config(root):
    path = Path(root) / 'assistant_backend.json'
    data = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
    live = data.get('live') or {}
    return {
        'model': live.get('model', DEFAULT_MODEL),
        'voice': live.get('voice', DEFAULT_VOICE),
    }


def _base_system_instruction(root):
    from agent_context import effective
    eff = effective(root)
    parts = [
        eff.get('system_instructions', ''),
        'Use the current local time provided in the latest context message when answering time or date questions.',
    ]
    return '\n\n'.join(p for p in parts if p and p.strip())


def _turn_context_text(history):
    now = datetime.now().astimezone()
    lines = [
        '[Current local time: %s (%s, %s).]'
        % (now.strftime('%H:%M'), now.strftime('%Y-%m-%d'), now.tzname() or 'Asia/Ho_Chi_Minh')
    ]
    if history:
        lines.append('Recent conversation:')
        for m in history:
            role = 'User: ' if m.get('role') == 'user' else 'Assistant: '
            lines.append(role + str(m.get('content', '')))
    lines.append('[Do not reply to this context note; answer only the spoken audio.]')
    return '\n'.join(lines)


def system_instruction(root, history):
    """Build combined instruction text (for direct callers or debugging)."""
    base = _base_system_instruction(root)
    ctx = _turn_context_text(history)
    return '\n\n'.join(p for p in (base, ctx) if p.strip())


def _setup_payload(cfg, base_instruction):
    return {'setup': {
        'model': 'models/' + cfg['model'],
        'generationConfig': {
            'responseModalities': ['AUDIO'],
            'speechConfig': {
                'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': cfg['voice']}},
                'languageCode': 'vi-VN',
            },
        },
        'systemInstruction': {'parts': [{'text': base_instruction}]},
        'inputAudioTranscription': {},
        'outputAudioTranscription': {},
    }}


async def _wait_setup(ws):
    while True:
        msg = await asyncio.wait_for(ws.receive(), timeout=30)
        if msg.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
            raw = msg.data.decode('utf-8') if isinstance(msg.data, (bytes, bytearray)) else msg.data
            if 'setupComplete' in json.loads(raw):
                return
        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
            raise RuntimeError(f'Live API closed during setup: code={ws.close_code} data={msg.data!r} extra={msg.extra!r}')


async def _send_context(ws, history):
    await ws.send_str(json.dumps({
        'clientContent': {
            'turns': [{'role': 'user', 'parts': [{'text': _turn_context_text(history)}]}],
            'turnComplete': False,
        }
    }))


async def _send_burst(ws, pcm16):
    payload = pcm16 + (b'\x00' * (16000 * 2 * SILENCE_MS // 1000))
    for i in range(0, len(payload), SEND_CHUNK):
        await ws.send_str(json.dumps({'realtimeInput': {'audio': {
            'data': base64.b64encode(payload[i:i + SEND_CHUNK]).decode(),
            'mimeType': 'audio/pcm;rate=16000'}}}))
    await ws.send_str(json.dumps({'realtimeInput': {'audioStreamEnd': True}}))


async def _safe_close_ws(ws):
    if ws is None:
        return
    try:
        if not ws.closed:
            await ws.close()
    except Exception:
        pass


class _WarmPool:
    """Dedicated background asyncio loop keeping one standby setupComplete WS."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loop = None
        self._thread = None
        self._ready = threading.Event()
        self._session = None
        self._standby = None  # (ws, created_at, cfg_key)
        self._wake_event = None
        self._refresh_task = None
        self._root = ROOT
        self._closing = False

    def _start_locked(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._closing = False
        self._ready.clear()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name='gemini-live-loop', daemon=True)
        self._thread.start()
        self._ready.wait(timeout=10)

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._wake_event = asyncio.Event()
        self._refresh_task = self._loop.create_task(self._refresh_loop())
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self._loop.close()

    def _wake(self):
        if self._loop is not None and self._wake_event is not None and not self._closing:
            try:
                self._loop.call_soon_threadsafe(self._wake_event.set)
            except RuntimeError:
                pass

    def _target_spec(self, cfg, root):
        from ai_backend_settings import credentials
        key = credentials(root)
        base_sys = _base_system_instruction(root)
        cfg_key = (key, cfg['model'], cfg['voice'], base_sys)
        return key, cfg, base_sys, cfg_key

    async def _get_session(self):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def _connect_fresh(self, key, cfg, base_sys):
        session = await self._get_session()
        url = WS_URL + '?key=' + key
        # heartbeat=None is critical: aiohttp only processes PONG inside receive(),
        # so enabling heartbeat on an idle standby WS would close it prematurely.
        ws = await asyncio.wait_for(
            session.ws_connect(url, heartbeat=None, timeout=aiohttp.ClientWSTimeout(ws_close=10)),
            timeout=30,
        )
        try:
            await ws.send_str(json.dumps(_setup_payload(cfg, base_sys)))
            await _wait_setup(ws)
        except Exception:
            await _safe_close_ws(ws)
            raise
        return ws

    async def _wait_wake(self, timeout):
        self._wake_event.clear()
        try:
            await asyncio.wait_for(self._wake_event.wait(), timeout=max(0.5, timeout))
        except asyncio.TimeoutError:
            pass

    async def _refresh_loop(self):
        backoff_idx = 0
        while not self._closing:
            try:
                root = self._root
                cfg = config(root)
                key, cfg, base_sys, cfg_key = self._target_spec(cfg, root)

                if self._standby is not None:
                    ws, created_at, standby_key = self._standby
                    age = time.monotonic() - created_at
                    if not ws.closed and standby_key == cfg_key and age < (MAX_WARM_AGE - 30):
                        await self._wait_wake((MAX_WARM_AGE - 30) - age)
                        continue
                    self._standby = None
                    await _safe_close_ws(ws)
                    continue

                if not key:
                    await self._wait_wake(15)
                    continue

                t0 = time.monotonic()
                ws = await self._connect_fresh(key, cfg, base_sys)
                if self._closing or self._standby is not None:
                    await _safe_close_ws(ws)
                else:
                    self._standby = (ws, time.monotonic(), cfg_key)
                    backoff_idx = 0
                    logging.info('[gemini-live-warm] standby ready model=%s in %.2fs',
                                 cfg['model'], time.monotonic() - t0)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                delay = _BACKOFF_STEPS[min(backoff_idx, len(_BACKOFF_STEPS) - 1)]
                backoff_idx = min(backoff_idx + 1, len(_BACKOFF_STEPS) - 1)
                logging.warning('[gemini-live-warm] prewarm failed (%s), retry in %ds', exc, delay)
                self._wake_event.clear()
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass

    async def claim_or_connect(self, cfg, root, *, allow_warm=True):
        """Return (ws, is_warm) for immediate use by a turn."""
        self._root = Path(root)
        key, cfg, base_sys, cur_key = self._target_spec(cfg, root)
        if not key:
            raise ValueError('API key missing')

        if allow_warm and self._standby is not None:
            ws, created_at, standby_key = self._standby
            self._standby = None
            if self._wake_event is not None:
                self._wake_event.set()
            if not ws.closed and (time.monotonic() - created_at) < MAX_WARM_AGE and standby_key == cur_key:
                return ws, True
            await _safe_close_ws(ws)

        if self._wake_event is not None and self._standby is None:
            self._wake_event.set()
        ws = await self._connect_fresh(key, cfg, base_sys)
        return ws, False

    def warm(self, root):
        with self._lock:
            self._root = Path(root)
            self._start_locked()
        self._wake()

    def submit(self, coro, root=None):
        with self._lock:
            if root is not None:
                self._root = Path(root)
            self._start_locked()
            loop = self._loop
        return asyncio.run_coroutine_threadsafe(coro, loop)

    async def _shutdown(self):
        self._closing = True
        if self._refresh_task is not None:
            self._refresh_task.cancel()
        if self._standby is not None:
            ws, _, _ = self._standby
            self._standby = None
            await _safe_close_ws(ws)
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def close(self):
        with self._lock:
            loop = self._loop
            thread = self._thread
            if loop is None or thread is None or not thread.is_alive():
                self._loop = None
                self._thread = None
                return
            self._closing = True
            fut = asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
        try:
            fut.result(timeout=5)
        except Exception:
            pass
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            pass
        thread.join(timeout=3)
        with self._lock:
            self._loop = None
            self._thread = None
            self._standby = None
            self._session = None
            self._refresh_task = None
            self._wake_event = None


_POOL_LOCK = threading.Lock()
_POOL = None


def _get_pool():
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = _WarmPool()
        return _POOL


def warm(root=ROOT):
    """Pre-warm a Gemini Live WebSocket in the background."""
    _get_pool().warm(root)


def close():
    """Shut down the persistent Gemini Live background loop and standby WS."""
    global _POOL
    with _POOL_LOCK:
        pool = _POOL
        _POOL = None
    if pool is not None:
        pool.close()


async def _run_turn_on_pool(pool, pcm16, *, root, history, timeout=60):
    cfg = config(root)
    t0 = time.monotonic()
    for attempt in range(2):
        allow_warm = attempt == 0
        ws, is_warm = await pool.claim_or_connect(cfg, root, allow_warm=allow_warm)
        audio = bytearray()
        in_text = ''
        out_text = ''
        first_audio_at = None
        try:
            await _send_context(ws, history)
            await _send_burst(ws, pcm16)
            while True:
                msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
                if msg.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                    raw = msg.data.decode('utf-8') if isinstance(msg.data, (bytes, bytearray)) else msg.data
                    d = json.loads(raw)
                    sc = d.get('serverContent', {})
                    if sc.get('modelTurn', {}).get('parts'):
                        for part in sc['modelTurn']['parts']:
                            if 'inlineData' in part:
                                if first_audio_at is None:
                                    first_audio_at = time.monotonic() - t0
                                audio += base64.b64decode(part['inlineData']['data'])
                    if 'inputTranscription' in sc:
                        in_text += sc['inputTranscription'].get('text', '')
                    if 'outputTranscription' in sc:
                        out_text += sc['outputTranscription'].get('text', '')
                    if sc.get('turnComplete'):
                        break
                elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    raise RuntimeError(f'Live API websocket closed: code={ws.close_code} data={msg.data!r} extra={msg.extra!r}')
            if not audio:
                raise RuntimeError('Live API returned no audio')
            logging.info('[gemini-live] model=%s warm=%s first_audio=%.2fs audio_seconds=%.2f in_chars=%d out_chars=%d',
                         cfg['model'], is_warm, first_audio_at or -1, len(audio) / 2 / 24000,
                         len(in_text), len(out_text))
            return bytes(audio), in_text.strip(), out_text.strip(), first_audio_at
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError, RuntimeError) as exc:
            if is_warm and not audio and attempt == 0:
                logging.info('[gemini-live] stale warm WS failed (%s), retrying fresh', exc)
                continue
            raise
        finally:
            await _safe_close_ws(ws)


def run_turn(pcm16, *, root, history=None, timeout=60):
    """Sync wrapper returning full 24kHz s16 mono PCM bytes."""
    pool = _get_pool()
    fut = pool.submit(_run_turn_on_pool(pool, pcm16, root=root, history=history or [], timeout=timeout), root=root)
    return fut.result(timeout=timeout + 35)


class LiveTurnStream:
    """Streams 24kHz float32 audio chunks from Gemini Live as they arrive."""

    def __init__(self, pcm16, *, root, history=None, timeout=60):
        cfg = config(root)
        self.model = cfg['model']
        self.voice = cfg['voice']
        self._pcm16 = pcm16
        self._root = root
        self._history = history or []
        self._timeout = timeout
        self._queue = queue.Queue()
        self._first_ready = threading.Event()
        self._done = threading.Event()
        self._cancel = threading.Event()
        self._error = None
        self.in_text = ''
        self.out_text = ''
        self.first_audio_at = None
        self.total_audio_bytes = 0
        self.warm_hit = False
        self._pool = _get_pool()
        self._future = self._pool.submit(self._run_stream(), root=root)
        self._future.add_done_callback(self._on_done)

    def _push_chunk(self, data):
        if data and len(data) % 2 == 0:
            self.total_audio_bytes += len(data)
            self._queue.put(data)
            self._first_ready.set()

    async def _run_once(self, cfg, t0, *, allow_warm):
        ws, is_warm = await self._pool.claim_or_connect(cfg, self._root, allow_warm=allow_warm)
        self.warm_hit = is_warm
        buf = bytearray()
        try:
            await _send_context(ws, self._history)
            await _send_burst(ws, self._pcm16)
            while not self._cancel.is_set():
                try:
                    msg = await asyncio.wait_for(ws.receive(), timeout=min(1.0, self._timeout))
                except asyncio.TimeoutError:
                    if time.monotonic() - t0 > self._timeout:
                        raise TimeoutError('Live API turn timeout')
                    continue
                if msg.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                    raw = msg.data.decode('utf-8') if isinstance(msg.data, (bytes, bytearray)) else msg.data
                    d = json.loads(raw)
                    sc = d.get('serverContent', {})
                    if 'inputTranscription' in sc:
                        self.in_text += sc['inputTranscription'].get('text', '')
                    if 'outputTranscription' in sc:
                        self.out_text += sc['outputTranscription'].get('text', '')
                    if sc.get('modelTurn', {}).get('parts'):
                        for part in sc['modelTurn']['parts']:
                            if 'inlineData' in part:
                                if self.first_audio_at is None:
                                    self.first_audio_at = time.monotonic() - t0
                                buf.extend(base64.b64decode(part['inlineData']['data']))
                        while len(buf) >= OUT_CHUNK_BYTES:
                            n = (len(buf) // 2) * 2
                            chunk = bytes(buf[:n])
                            del buf[:n]
                            self._push_chunk(chunk)
                    if sc.get('turnComplete'):
                        n = (len(buf) // 2) * 2
                        if n > 0:
                            self._push_chunk(bytes(buf[:n]))
                            del buf[:n]
                        break
                elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    raise RuntimeError(f'Live API websocket closed: code={ws.close_code} data={msg.data!r} extra={msg.extra!r}')
        finally:
            await _safe_close_ws(ws)

    async def _run_stream(self):
        cfg = {'model': self.model, 'voice': self.voice}
        t0 = time.monotonic()
        for attempt in range(2):
            try:
                await self._run_once(cfg, t0, allow_warm=(attempt == 0))
                break
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError, RuntimeError) as exc:
                if self.warm_hit and self.total_audio_bytes == 0 and attempt == 0 and not self._cancel.is_set():
                    logging.info('[gemini-live-stream] stale warm WS failed (%s), retrying fresh', exc)
                    self.in_text = ''
                    self.out_text = ''
                    self.first_audio_at = None
                    continue
                raise
        logging.info('[gemini-live-stream] model=%s warm=%s first_audio=%.2fs audio_seconds=%.2f in_chars=%d out_chars=%d',
                     self.model, self.warm_hit, self.first_audio_at or -1, self.total_audio_bytes / 2 / 24000,
                     len(self.in_text), len(self.out_text))

    def _on_done(self, fut):
        try:
            exc = fut.exception()
            if exc is not None:
                self._error = exc
        except concurrent.futures.CancelledError:
            if not self._cancel.is_set():
                self._error = RuntimeError('Live API stream cancelled')
        finally:
            self._queue.put(None)
            self._done.set()
            self._first_ready.set()

    def wait_first(self, timeout=20):
        if not self._first_ready.wait(timeout=timeout):
            self.close()
            raise TimeoutError('Live API first audio timeout')
        if self._error is not None and self.total_audio_bytes == 0:
            raise self._error
        if self.total_audio_bytes == 0:
            raise RuntimeError('Live API returned no audio')

    def chunks(self):
        import numpy as np
        try:
            while not self._cancel.is_set():
                try:
                    raw = self._queue.get(timeout=0.5)
                except queue.Empty:
                    if self._done.is_set():
                        break
                    continue
                if raw is None:
                    break
                arr = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0
                if len(arr):
                    yield arr, 24000
            if self._error is not None:
                raise self._error
        finally:
            self.close()

    def close(self):
        self._cancel.set()
        loop = self._pool._loop
        if loop is not None and not self._future.done():
            try:
                loop.call_soon_threadsafe(self._future.cancel)
            except RuntimeError:
                pass


def stream_turn(pcm16, *, root, history=None, timeout=60):
    return LiveTurnStream(pcm16, root=root, history=history, timeout=timeout)


def write_wav(pcm24, wav_path):
    """Write 24kHz s16 mono PCM bytes as a WAV file (for native_s3_speaker.send_audio)."""
    import wave
    with wave.open(str(wav_path), 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(pcm24)
