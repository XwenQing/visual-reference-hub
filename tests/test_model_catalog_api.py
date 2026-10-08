import json

import pytest
from fastapi.testclient import TestClient

import api_settings
import app
import model_catalog


@pytest.fixture
def saved_api(tmp_path, monkeypatch):
    monkeypatch.setattr(api_settings, 'CONFIG_PATH', tmp_path / 'config' / 'ai.json')
    api_settings.save_config({'base_url': 'https://saved.example/v1', 'model': 'saved-model',
                              'api_key': 'saved-fixture-key'})
    return api_settings.CONFIG_PATH


def test_saved_catalog_uses_existing_key_without_echo_or_inference(saved_api, monkeypatch):
    calls = []
    def discover(config):
        calls.append(config)
        return {'base_url': config['base_url'], 'models': [{'id': 'model-a'}], 'count': 1}
    monkeypatch.setattr(model_catalog, 'discover_models', discover)
    original = saved_api.read_bytes()
    with TestClient(app.app) as client:
        response = client.get('/api/settings/ai/models')
    assert response.status_code == 200
    assert calls[0]['api_key'] == 'saved-fixture-key'
    assert response.json()['current_model'] == 'saved-model'
    assert 'saved-fixture-key' not in response.text
    assert saved_api.read_bytes() == original


def test_same_endpoint_draft_can_reuse_key_but_another_endpoint_cannot(saved_api, monkeypatch):
    calls = []
    def discover(config):
        calls.append(config)
        return {'base_url': config['base_url'], 'models': [], 'count': 0}
    monkeypatch.setattr(model_catalog, 'discover_models', discover)
    with TestClient(app.app) as client:
        same = client.post('/api/settings/ai/models', json={'base_url': 'https://saved.example/v1/responses/'})
        other = client.post('/api/settings/ai/models', json={'base_url': 'https://other.example/v1', 'api_key': ''})
    assert same.status_code == 200 and calls[0]['api_key'] == 'saved-fixture-key'
    assert other.status_code == 400 and 'API key' in other.json()['detail']
    assert len(calls) == 1
    assert 'saved-fixture-key' not in other.text


def test_draft_new_key_is_ephemeral_and_does_not_change_saved_model(saved_api, monkeypatch):
    calls = []
    def discover(config):
        calls.append(config)
        return {'base_url': config['base_url'], 'models': [{'id': 'model-b'}], 'count': 1}
    monkeypatch.setattr(model_catalog, 'discover_models', discover)
    original = saved_api.read_bytes()
    with TestClient(app.app) as client:
        response = client.post('/api/settings/ai/models', json={
            'base_url': 'https://other.example/v1', 'api_key': 'draft-fixture-key'})
    assert response.status_code == 200
    assert calls[0]['api_key'] == 'draft-fixture-key'
    assert 'draft-fixture-key' not in response.text
    assert saved_api.read_bytes() == original


def test_keyless_local_catalog_never_reuses_remote_secret(saved_api, monkeypatch):
    calls = []
    monkeypatch.setattr(model_catalog, 'discover_models', lambda config: calls.append(config) or {
        'base_url': config['base_url'], 'models': [], 'count': 0})
    with TestClient(app.app) as client:
        response = client.post('/api/settings/ai/models', json={'base_url': 'http://localhost:11434/v1'})
    assert response.status_code == 200 and calls[0]['api_key'] == ''


def test_save_cannot_make_discovery_send_existing_key_to_changed_endpoint(saved_api):
    original = saved_api.read_bytes()
    with TestClient(app.app) as client:
        response = client.post('/api/settings/ai', json={'base_url': 'https://other.example/v1', 'model': 'next'})
    assert response.status_code == 400
    assert saved_api.read_bytes() == original
    assert json.loads(original)['model'] == 'saved-model'


def test_catalog_body_validation_and_cross_origin_do_not_expose_keys():
    with TestClient(app.app) as client:
        invalid = client.post('/api/settings/ai/models', json={'api_key': ['secret-fixture-value']})
        cross_origin = client.post('/api/settings/ai/models', json={'api_key': 'secret-fixture-value'},
                                   headers={'Origin': 'https://unrelated.example'})
    assert invalid.status_code == 422 and cross_origin.status_code == 403
    assert 'secret-fixture-value' not in invalid.text + cross_origin.text
