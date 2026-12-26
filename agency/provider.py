"""Local Ollama API adapter; every call starts a fresh two-message session."""
import json
import urllib.request
import urllib.error
from urllib.parse import urlparse


def check_local_url(url):
    parsed = urlparse(url)
    if parsed.scheme != 'http' or parsed.hostname not in {'localhost', '127.0.0.1', '::1'}:
        raise ValueError('MVP supports only local HTTP endpoints (localhost / 127.0.0.1 / ::1).')
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('URL must not contain credentials, query or fragment.')
    return url.rstrip('/')


class OllamaProvider:
    def __init__(self):
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def models(self, url):
        with self.opener.open(check_local_url(url) + '/api/tags', timeout=5) as response:
            return [x['name'] for x in json.load(response)['models']]

    def complete(self, settings, messages, schema):
        if settings['provider'] != 'ollama':
            raise ValueError('This MVP supports the local Ollama provider.')
        url = check_local_url(settings['url'])
        data = {'model': settings['model'], 'messages': messages, 'stream': False,
                'keep_alive': '10m',
                'options': {'temperature': settings.get('temperature', 0),
                            'num_ctx': settings.get('num_ctx', 8192),
                            'num_predict': settings.get('num_predict', 4096)}}
        if schema is not None:
            data['format'] = schema
        request = urllib.request.Request(url + '/api/chat',
            data=json.dumps(data, ensure_ascii=False).encode(),
            headers={'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=settings.get('timeout_seconds', 300)) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError('Model response exceeds 2 MB')
            result = json.loads(raw)
            if result.get('error'):
                raise RuntimeError(result['error'])
            if result.get('done_reason') == 'length':
                raise ValueError('Model response was truncated; increase num_predict.')
            return result['message']['content'], {
                k: result.get(k) for k in ('total_duration', 'eval_count', 'prompt_eval_count')}
        except urllib.error.HTTPError as error:
            detail = error.read(2000).decode(errors='replace')
            raise RuntimeError(f'Ollama HTTP {error.code}: {detail}') from error
        except urllib.error.URLError as error:
            raise RuntimeError(f'Ollama is unavailable at {url}: {error.reason}') from error
