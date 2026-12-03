import json
import stat
import subprocess
import sys
import os
import pytest

import api_settings as settings


def test_existing_key_reference_never_enters_saved_or_public_configuration(tmp_path, monkeypatch):
    source = tmp_path / 'existing.env'
    source.write_text('OPENAI_API_KEY=secret-test-value\n')
    target = tmp_path / 'config' / 'ai.json'
    monkeypatch.setattr(settings, 'CONFIG_PATH', target)
    public = settings.save_config({'base_url': 'https://example.org/v1', 'model': 'test',
                                  'key_file': str(source), 'key_env': 'OPENAI_API_KEY'})
    assert public['available'] and public['key_source'] == 'existing_file'
    assert 'secret-test-value' not in json.dumps(public)
    assert 'secret-test-value' not in target.read_text()
    assert settings.resolved_config()['api_key'] == 'secret-test-value'
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_blank_key_keeps_explicit_local_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'CONFIG_PATH', tmp_path / 'config' / 'ai.json')
    settings.save_config({'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'secret-test-value'})
    public = settings.save_config({'model': 'next', 'api_key': ''})
    assert settings.resolved_config()['api_key'] == 'secret-test-value'
    assert public['model'] == 'next' and 'api_key' not in public


def test_secret_pasted_into_model_name_is_not_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'CONFIG_PATH', tmp_path / 'config' / 'ai.json')
    with pytest.raises(ValueError):
        settings.save_config({'base_url': 'https://example.org/v1', 'model': 'secret-fixture-only', 'api_key': 'secret-fixture-only'})
    assert not settings.CONFIG_PATH.exists()


def test_config_path_environment_reuses_existing_private_config(tmp_path):
    path = tmp_path / 'shared config' / 'ai.json'
    path.parent.mkdir()
    path.write_text(json.dumps({'base_url': 'https://example.org/v1', 'model': 'fixture-model',
                                'api_key': 'fixture-private-secret'}))
    original = path.read_bytes()
    code = 'import json, api_settings; print(json.dumps(api_settings.public_config()))'
    result = subprocess.run([sys.executable, '-c', code], cwd=settings.ROOT,
                            env={**os.environ, 'REFERENCE_HUB_CONFIG': str(path)},
                            text=True, capture_output=True, timeout=10, check=True)
    public = json.loads(result.stdout)
    assert public['model'] == 'fixture-model' and public['key_configured']
    assert 'fixture-private-secret' not in result.stdout
    assert path.read_bytes() == original
