"""Public, credential-free configuration summaries; never probes paid services."""
import os
from urllib.parse import urlsplit

from web.character_runtime import ROLES, character_route


ROLE_NAMES = {'hika': '绯华', 'ayame': '菖蒲', 'mugi': '麦', 'hotaru': '水无月萤'}


def configured_secret(name):
    return isinstance(name, str) and bool(os.getenv(name, '').strip())


def service_host(url):
    try:
        parsed = urlsplit(url)
        return (parsed.hostname or '') if parsed.scheme in ('http', 'https') else ''
    except (ValueError, TypeError):
        return ''


def model_label(value):
    # Some local OpenAI-compatible servers accept a filesystem path as model ID.
    # The settings screen must not disclose that server path.
    if not isinstance(value, str):
        return ''
    if value.startswith(('/', '\\')) or (len(value) > 1 and value[1] == ':'):
        return '本地模型'
    return value[:200]


def summary(provider, status, **details):
    return {'provider': provider, 'status': status, 'configured': status == 'configured', **details}


def default_text_status():
    host = service_host(os.getenv('API_BASE', 'https://api.openai.com/v1'))
    status = 'invalid_config' if not host else 'configured' if configured_secret('API_KEY') else 'missing_key'
    return summary('openai', status, model=model_label(os.getenv('MODEL', 'deepseek-v3.2')), host=host)


def default_voice_status():
    if os.getenv('TTS_ENABLED', 'true').lower() != 'true':
        return summary('cloud', 'disabled', reason='global_disabled')
    present = configured_secret('TTS_API_KEY') or configured_secret('API_KEY')
    return summary('cloud', 'configured' if present else 'missing_key')


class ServiceStatusSnapshot:
    """Request-scoped cache, including failures; lists do not reload a role per row."""

    def __init__(self):
        self.character_models_enabled = os.getenv('CHARACTER_MODELS_ENABLED', 'false').lower() == 'true'
        self.default_text = default_text_status()
        self.default_voice = default_voice_status()
        self._roles = {}

    def for_role(self, slug):
        if not self.character_models_enabled or slug not in ROLES:
            return {'text': self.default_text, 'voice': self.default_voice, 'uses_default': True}
        if slug not in self._roles:
            self._roles[slug] = self._role_status(slug)
        return self._roles[slug]

    def _role_status(self, slug):
        try:
            route = character_route(slug)
            if not isinstance(route, dict):
                raise ValueError('Invalid route')
            provider = 'dashscope' if route.get('provider') == 'dashscope' else 'openai'
            # DashScopeCustomChat uses this native endpoint, independently of api_base.
            host = 'dashscope.aliyuncs.com' if provider == 'dashscope' else service_host(route['api_base'])
            key_env = route.get('key_env') or ('DASHSCOPE_API_KEY' if provider == 'dashscope' else None)
            key_ready = not key_env or configured_secret(key_env)
            gateway_ready = not route.get('gateway_secret_env') or configured_secret(route['gateway_secret_env'])
            state = 'invalid_config' if not host else 'configured' if key_ready and gateway_ready else 'missing_key'
            text = summary(provider, state, model=model_label(route['model']), host=host)
            voice = self._voice_status(route)
            return {'text': text, 'voice': voice, 'uses_default': False}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # Do not forward filesystem errors, credential variable names, or raw config.
            return {'text': summary('character', 'invalid_config', model='', host=''),
                    'voice': summary('character', 'invalid_config'), 'uses_default': False}

    def _voice_status(self, route):
        if route.get('tts_provider') == 'disabled':
            return summary('character', 'disabled', reason='not_deployed')
        if os.getenv('TTS_ENABLED', 'true').lower() != 'true':
            return summary('character', 'disabled', reason='global_disabled')
        if route.get('tts_provider') == 'runpod':
            if not route.get('runpod_endpoint_id'):
                return summary('runpod', 'invalid_config')
            present = configured_secret(route.get('tts_key_env', 'RUNPOD_API_KEY')) and configured_secret(
                route.get('worker_secret_env', 'RUNPOD_WORKER_SECRET'))
            return summary('runpod', 'configured' if present else 'missing_key')
        valid = service_host(route.get('tts_url')) and route.get('reference_audio') and route.get('reference_text')
        return summary('gpt_sovits', 'configured' if valid else 'invalid_config')

    def characters(self):
        return [{'slug': slug, 'name': ROLE_NAMES[slug], **self.for_role(slug)} for slug in ROLES]
