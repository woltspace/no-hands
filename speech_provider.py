"""Explicit local/OpenAI speech adapters. No global credential discovery."""
import io
import json
import os
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path

DEFAULTS = {
    'local': {'base_url': 'http://127.0.0.1:4077', 'stt_model': 'parakeet', 'tts_model': '', 'voice': 'alba'},
    'openai': {'base_url': 'https://api.openai.com', 'stt_model': 'gpt-transcribe', 'tts_model': 'gpt-4o-mini-tts', 'voice': 'coral'},
}


def app_key(root, name='OPENAI_API_KEY'):
    # Deliberately read only this app's .env, not inherited lodge credentials.
    path = Path(root) / '.env'
    if not path.exists():
        return ''
    for line in path.read_text().splitlines():
        key, sep, value = line.strip().partition('=')
        if sep and key == name:
            return value.strip().strip('\"\'')
    return ''


ELEVENLABS_URL = 'https://api.elevenlabs.io'  # fixed: the key never goes to a configurable host
ELEVENLABS_RATE = 24000


def _wav(pcm, rate):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
    return buf.getvalue()


_FR = set("le la les des un une et est je tu il elle nous vous ils pas que qui quoi pour avec sur dans ça "
          "c'est j'ai t'as oui non bonjour salut merci mais donc alors aussi très bien au aux du ce cette mon ton "
          "ta ma tes mes son sa ses leur on y en à été être avoir fait faire peux veux vais va demain aujourd'hui".split())
_EN = set("the a an and is are i you he she we they not that which what for with on in it it's i'm yes no "
          "hello hi thanks but so then also very well to of this my your his her our their be have do can "
          "want will going tomorrow today".split())


def guess_language(text):
    """'fr' or 'en' from the reply text itself (stopwords + French accents). Ties -> 'en'."""
    import re
    words = re.findall(r"[a-zàâçéèêëîïôûùüÿœ']+", text.lower())
    fr = sum(w in _FR for w in words) + 2 * len(re.findall(r'[àâçéèêëîïôûùüœ]', text.lower()))
    en = sum(w in _EN for w in words)
    return 'fr' if fr > en else 'en'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class SpeechProvider:
    def __init__(self, settings, root=None):
        config = settings.get('speech', {})
        self.kind = config.get('provider', 'local')
        if self.kind not in DEFAULTS:
            raise ValueError('Choose local or openai speech.')
        self.config = {**DEFAULTS[self.kind], **config}
        # Keys must never be sent to a configurable remote endpoint.
        if self.kind == 'openai':
            self.config['base_url'] = 'https://api.openai.com'
        else:
            from urllib.parse import urlsplit
            url = urlsplit(self.config['base_url'])
            if url.scheme != 'http' or url.hostname not in ('localhost', '127.0.0.1') or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment:
                raise ValueError('Local speech must use http://localhost:PORT or http://127.0.0.1:PORT.')
        self.root = Path(root or Path(__file__).parent)
        self.opener = urllib.request.build_opener(NoRedirect)

    def request(self, path, data=None, ctype='application/json', timeout=50):
        headers = {'Content-Type': ctype}
        if self.kind == 'openai':
            key = app_key(self.root)
            if not key:
                raise ValueError('Add OPENAI_API_KEY to this app’s private .env file.')
            headers['Authorization'] = 'Bearer ' + key
        request = urllib.request.Request(self.config['base_url'].rstrip('/') + path, data=data, headers=headers)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                result = response.read(8_000_001)
                if len(result) > 8_000_000:
                    raise RuntimeError('Speech response too large.')
                return result
        except urllib.error.HTTPError as error:
            # Do not echo provider response bodies, request data or credentials.
            raise RuntimeError(f'Speech provider returned HTTP {error.code}. Check the provider, model and account.') from None
        except (urllib.error.URLError, TimeoutError):
            raise RuntimeError('Speech provider is unavailable or timed out.') from None

    def speech(self, text, voice=None, override=None):
        """Optional ElevenLabs TTS (speech.tts = {provider, model, by_language{fr,en: id}, voices{route_voice: id}}).
        voice '@outbound' (errand calls) or '@premium' (owner call switched to paid) = paid voice in the reply's
        language; voices = optional per-route map. Anything unmapped, or any ElevenLabs failure, uses the normal
        provider with its default voice so a call never goes silent."""
        tts = self.config.get('tts') or {}
        voice = voice or self.config['voice']
        el_voice = None
        lang = None
        if tts.get('provider') == 'elevenlabs':
            if voice in ('@outbound', '@premium'):
                # Paid voices: one per language, picked from the reply text (by_language = {'fr': id, 'en': id}).
                by_lang = {**(tts.get('by_language') or {}), **{k: v for k, v in (override or {}).items() if k in ('en', 'fr')}}
                lang = guess_language(text)
                el_voice = by_lang.get(lang) or by_lang.get('en') or tts.get('outbound_voice')
            else:
                el_voice = (tts.get('voices') or {}).get(voice)
        if voice in ('@outbound', '@premium'):
            voice = self.config['voice']
        if el_voice:
            try:
                speed = (override or {}).get('speed') or tts.get('speed')
                return self._elevenlabs(text, el_voice, {**tts, 'language': lang or tts.get('language'), 'speed': speed})
            except Exception as error:
                print(f'ElevenLabs TTS failed ({type(error).__name__}: {error}); using {self.kind} voice', flush=True)
        return self._speech(text, voice)

    def _elevenlabs(self, text, voice_id, tts):
        import re
        if not re.fullmatch(r'[A-Za-z0-9]{10,40}', voice_id):
            raise ValueError('Invalid ElevenLabs voice id.')
        key = app_key(self.root, 'ELEVENLABS_API_KEY')
        if not key:
            raise ValueError('Add ELEVENLABS_API_KEY to this app’s private .env file.')
        body = {'text': text[:1200], 'model_id': tts.get('model', 'eleven_v4_turbo')}
        if tts.get('language'):
            body['language_code'] = tts['language']
        if isinstance(tts.get('speed'), (int, float)) and 0.7 <= tts['speed'] <= 1.2:
            body['voice_settings'] = {'speed': float(tts['speed'])}
        request = urllib.request.Request(
            f'{ELEVENLABS_URL}/v1/text-to-speech/{voice_id}?output_format=pcm_{ELEVENLABS_RATE}',
            data=json.dumps(body).encode(), headers={'xi-api-key': key, 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=float(tts.get('timeout', 12))) as response:
                pcm = response.read(8_000_001)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f'HTTP {error.code}') from None
        if not pcm or len(pcm) > 8_000_000:
            raise RuntimeError('empty or oversized audio')
        return _wav(pcm, ELEVENLABS_RATE)

    def _speech(self, text, voice):
        payload = {'input': text[:1200], 'voice': voice, 'response_format': 'wav'}
        if self.config['tts_model']:
            payload['model'] = self.config['tts_model']
        return self.request('/v1/audio/speech', json.dumps(payload).encode())

    def transcribe(self, wav):
        boundary = uuid.uuid4().hex
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{self.config["stt_model"]}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode()
        body += wav + f'\r\n--{boundary}--\r\n'.encode()
        return json.loads(self.request('/v1/audio/transcriptions', body, 'multipart/form-data; boundary=' + boundary)).get('text', '').strip()[:4000]

    def probe(self):
        """Explicit setup test: synthesize a fixed phrase and transcribe it back."""
        audio = self.speech('Hello. Your phone voice is ready.')
        if not self.transcribe(audio):
            raise RuntimeError('The voice test returned no words. Check both speech services.')
        return True
