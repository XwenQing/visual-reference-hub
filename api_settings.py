"""Local model configuration. Public responses never contain credentials."""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.getenv('REFERENCE_HUB_CONFIG', str(ROOT / 'config' / 'ai.json'))).expanduser().resolve()
LOCK = threading.RLock()


def _read() -> dict:
    with LOCK:
        if not CONFIG_PATH.is_file():
            return {'base_url': os.getenv('OPENAI_BASE_URL', ''), 'model': os.getenv('OPENAI_MODEL', ''),
                    'api_format': 'chat_completions', 'key_env': 'OPENAI_API_KEY'}
        try:
            return json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise ValueError('模型 API 配置无法读取，请重新保存设置') from None


def _file_key(path: str, variable: str) -> str:
    try:
        for line in Path(path).expanduser().read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            name, value = line.removeprefix('export ').split('=', 1)
            if name.strip() == variable:
                return value.strip().strip('"').strip("'")
    except (OSError, UnicodeError):
        pass
    return ''


def resolved_config() -> dict:
    raw = _read()
    key = raw.get('api_key', '')
    source = 'local' if key else 'none'
    if not key and raw.get('key_file'):
        key = _file_key(raw['key_file'], raw.get('key_env', 'OPENAI_API_KEY'))
        source = 'existing_file' if key else 'none'
    if not key:
        key = os.getenv(raw.get('key_env', 'OPENAI_API_KEY'), '')
        source = 'environment' if key else 'none'
    return {'base_url': raw.get('base_url', ''), 'model': raw.get('model', ''),
            'api_format': raw.get('api_format', 'chat_completions'), 'api_key': key,
            'key_source': source}


def public_config() -> dict:
    config = resolved_config()
    return {key: config[key] for key in ['base_url', 'model', 'api_format', 'key_source']} | {
        'key_configured': bool(config['api_key']),
        'available': bool(config['api_key'] and config['base_url'] and config['model']),
    }


def catalog_config(values: dict | None = None) -> dict:
    """Resolve an unsaved catalog request without forwarding another endpoint's key."""
    from model_catalog import normalize_base_url

    current = resolved_config()
    draft = values or {}
    base = normalize_base_url(draft.get('base_url', current['base_url']))
    key = str(draft.get('api_key') or '').strip()
    if not key and current['base_url']:
        saved_base = normalize_base_url(current['base_url'])
        if base == saved_base:
            key = current['api_key']
        elif current['api_key'] and urlsplit(base).hostname not in {'localhost', '127.0.0.1', '::1'}:
            raise ValueError('更换接口后，请填写这个接口的 API key，再获取模型')
    return {'base_url': base, 'api_key': key, 'current_model': current['model']}


def save_config(values: dict) -> dict:
    with LOCK:
        current = _read()
        if values.get('base_url') and current.get('base_url') and not values.get('api_key'):
            from model_catalog import normalize_base_url
            if normalize_base_url(values['base_url']) != normalize_base_url(current['base_url']) and resolved_config()['api_key']:
                raise ValueError('更换接口后，请填写这个接口的 API key，再保存配置')
        for name in ['base_url', 'model', 'api_format', 'key_file', 'key_env']:
            if name in values:
                current[name] = str(values[name]).strip()
        base = current.get('base_url', '')
        url = urlsplit(base)
        if url.scheme not in {'https', 'http'} or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('请输入有效的模型 API 接口地址')
        current['base_url'] = base.rstrip('/')
        if not current.get('model') or len(current['model']) > 150:
            raise ValueError('请填写模型名称')
        if current.get('api_format', 'chat_completions') not in {'chat_completions', 'responses'}:
            raise ValueError('接口格式不支持')
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', current.get('key_env', 'OPENAI_API_KEY')):
            raise ValueError('密钥环境变量名不合法')
        if values.get('api_key'):
            current['api_key'] = str(values['api_key']).strip()
        if values.get('clear_key'):
            current.pop('api_key', None)
            current.pop('key_file', None)
        check_key = current.get('api_key') or (_file_key(current['key_file'], current.get('key_env', 'OPENAI_API_KEY')) if current.get('key_file') else '') or os.getenv(current.get('key_env', 'OPENAI_API_KEY'), '')
        if check_key and (check_key in current['base_url'] or check_key in current['model']):
            raise ValueError('密钥请填写在密钥栏，不能放在接口地址或模型名称中')
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.parent.chmod(0o700)
        temporary = CONFIG_PATH.with_suffix('.tmp')
        descriptor = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as file:
            json.dump(current, file, ensure_ascii=False, indent=2)
        temporary.chmod(0o600)
        temporary.replace(CONFIG_PATH)
        return public_config()
