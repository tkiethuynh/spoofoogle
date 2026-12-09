"""Persistent local Piper voice with live model/speed selection; no playback."""
import os
from pathlib import Path
import tempfile
import threading
import wave
from privacy import temp_root
from speech_preferences import load as load_speech_preferences
ROOT=Path(__file__).resolve().parent
EDGE_VOICES={'vi_VN-hoaimy-edge':'vi-VN-HoaiMyNeural','vi_VN-namminh-edge':'vi-VN-NamMinhNeural'}

def _edge_tts_pcm(text,voice_id,speed=1.0):
    import asyncio,io,av,edge_tts,numpy as np
    voice=EDGE_VOICES.get(voice_id,'vi-VN-HoaiMyNeural')
    pct=int(round((float(speed)-1.0)*100))
    rate=f'{pct:+d}%'
    async def _fetch():
        comm=edge_tts.Communicate(text,voice,rate=rate)
        buf=bytearray()
        async for chunk in comm.stream():
            if chunk['type']=='audio':buf.extend(chunk['data'])
        return bytes(buf)
    mp3=asyncio.run(_fetch())
    if not mp3:raise RuntimeError('Edge-TTS returned empty audio')
    container=av.open(io.BytesIO(mp3),format='mp3')
    resampler=av.AudioResampler(format='s16',layout='mono',rate=22050)
    chunks=[]
    for frame in container.decode(audio=0):
        for rframe in resampler.resample(frame):
            chunks.append(rframe.to_ndarray().reshape(-1))
    pcm=np.concatenate(chunks).astype(np.int16).tobytes()
    return pcm,22050
class PiperSpeechWorker:
    def __init__(self):
        self.lock=threading.Lock();self.voice=None;self.closed=False;self.model_path=None
        self._ensure_voice(load_speech_preferences(ROOT))
    def _ensure_voice(self,settings):
        if str(settings.get('piper_voice','')).endswith('-edge'):
            self.voice=None;self.model_path=settings['piper_voice'];self.voice_id=settings['piper_voice'];return
        # Explicit validated profile settings take precedence over a legacy environment override.
        import json
        config=ROOT/'speech_preferences.json'
        configured=config.exists() and 'piper_voice' in json.loads(config.read_text(encoding='utf-8-sig'))
        selected=ROOT.parent/'models/piper'/(settings['piper_voice']+'.onnx')
        model=selected if configured else Path(os.environ.get('MINI_PIPER_MODEL',str(selected)))
        if model==self.model_path:return
        if not model.is_file() or not Path(str(model)+'.json').is_file():raise RuntimeError('Local Piper model and config required')
        from piper import PiperVoice
        voice=PiperVoice.load(str(model))
        if os.environ.get('MINI_PIPER_NO_SPIN')=='1':
            import onnxruntime as ort
            options=ort.SessionOptions();options.intra_op_num_threads=max(1,min(2,os.cpu_count() or 1));options.inter_op_num_threads=1
            options.add_session_config_entry('session.intra_op.allow_spinning','0')
            options.add_session_config_entry('session.inter_op.allow_spinning','0')
            voice.session=ort.InferenceSession(str(model),sess_options=options,providers=['CPUExecutionProvider'])
        self.voice=voice;self.model_path=model;self.voice_id=model.stem
    def speak(self,text_file,output_path):
        with self.lock:
            if self.closed:raise RuntimeError('Piper worker closed')
            settings=load_speech_preferences(ROOT);self._ensure_voice(settings)
            text=Path(text_file).read_text(encoding='utf-8-sig')
            if not text.strip() or len(text)>12000:raise ValueError('Invalid synthesis text')
            if str(settings.get('piper_voice','')).endswith('-edge'):
                pcm,sr=_edge_tts_pcm(text,settings['piper_voice'],settings.get('piper_speed',1.0))
                with wave.open(str(output_path),'wb') as output:
                    output.setnchannels(1);output.setsampwidth(2);output.setframerate(sr);output.writeframes(pcm)
                return
            kwargs={}
            if settings['piper_speed']!=1.0:
                from piper import SynthesisConfig
                kwargs['syn_config']=SynthesisConfig(length_scale=1.0/settings['piper_speed'])
            with wave.open(str(output_path),'wb') as output:self.voice.synthesize_wav(text,output,**kwargs)
    def warm(self):
        def prime():
            try:
                with tempfile.TemporaryDirectory(prefix='mini-piper-warm-',dir=temp_root(ROOT)) as d:
                    p=Path(d);(p/'text.txt').write_text('Gotowe.',encoding='utf-8');self.speak(p/'text.txt',p/'warm.wav')
            except Exception:pass
        threading.Thread(target=prime,name='piper-prewarm',daemon=True).start()
    def chunks(self,text):
        """Yield one sentence at a time; the consumer owns playback and backpressure."""
        from voice_agent_budget import check_cancelled
        if not isinstance(text,str) or not text.strip() or len(text)>12000:raise ValueError('Invalid synthesis text')
        with self.lock:
            if self.closed:raise RuntimeError('Piper worker closed')
            settings=load_speech_preferences(ROOT);self._ensure_voice(settings)
            if str(settings.get('piper_voice','')).endswith('-edge'):
                import numpy as np
                pcm,sr=_edge_tts_pcm(text,settings['piper_voice'],settings.get('piper_speed',1.0))
                arr=np.frombuffer(pcm,dtype=np.int16).astype(np.float32)/32768.0
                check_cancelled()
                yield arr,sr
                return
            from piper import SynthesisConfig
            iterator=iter(self.voice.synthesize(text,syn_config=SynthesisConfig(length_scale=1.0/settings['piper_speed'])))
            while True:
                check_cancelled()
                try:chunk=next(iterator)
                except StopIteration:return
                check_cancelled()
                yield chunk.audio_float_array,chunk.sample_rate
    def close(self):
        with self.lock:self.closed=True;self.voice=None
