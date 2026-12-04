"""HTTP integration with real temporary storage and mocked local Eagle only."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

from fastapi.testclient import TestClient
from PIL import Image
import pytest

import app as hub
import art_collector_routes as routes
from art_collector.config import Config
from art_collector.eagle_client import EagleClient, EagleError
from art_collector.semantic_search import SemanticSearch
from art_collector.storage import atomic_json

ROOT = Path(__file__).resolve().parents[1]
PREFIX = '/api/art-collector'


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv('ART_COLLECTOR_DATA_DIR', str(tmp_path))
    monkeypatch.delenv('ART_COLLECTOR_ROOT', raising=False)
    monkeypatch.setenv('EAGLE_API_TOKEN', 'integration-secret-token')
    monkeypatch.setattr(EagleClient, 'request', Mock(return_value={}))
    monkeypatch.setattr(EagleClient, 'healthcheck', lambda self: {'online': True, 'application': {'version': '4', 'preferences': {'developer': {'apiToken': 'private-preferences-token'}}}})
    monkeypatch.setattr(EagleClient, 'init_eagle_folders', lambda self, template, dry_run=False: {
        'dry_run': dry_run, 'root_folder_id': 'local-root',
        'folders': {f'{i:02}': f'folder-{i}' for i in range(8)}, 'operations': []})
    monkeypatch.setattr(EagleClient, 'list_items', lambda self, folder_ids=None: [])
    with TestClient(hub.app) as value:
        yield value


def seed_manifest(tmp_path, run='run_20261202', **extra):
    manifest = {'run_id': run, 'status': 'completed', 'finished_at': '2026-12-02T10:00:00+08:00',
                'totals': {'imported': 3}, **extra}
    atomic_json(tmp_path / 'manifests' / (run + '.json'), manifest)
    return manifest


def test_status_summarizes_state_without_eagle_credentials(client, tmp_path):
    seed_manifest(tmp_path)
    atomic_json(tmp_path / 'pending/pq_a.json', {'status': 'pending'})
    atomic_json(tmp_path / 'pending/pq_b.json', {'status': 'replayed_verified'})
    atomic_json(tmp_path / 'evolution/overrides.json', {'seed.weight': 1.1})
    (tmp_path / 'evolution/lessons.jsonl').write_text('{"lesson":"test"}\n')
    (tmp_path / 'evolution/events.jsonl').write_text(json.dumps({'event_type': 'drift_alert', 'mutation': {'after': 'review'}}) + '\n')
    response = client.get(PREFIX + '/status')
    assert response.status_code == 200
    result = response.json()
    assert result['eagle']['online'] and result['eagle']['folders_complete']
    assert result['pending_count'] == 1
    assert result['schedule']['times'] == ['09:00', '21:00']
    assert result['schedule']['timezone'] == 'Asia/Shanghai'
    assert result['schedule']['native_os'] in ('macos', 'windows', 'unsupported')
    assert result['runs'][0]['totals']['imported'] == 3
    assert result['evolution'] == {'overrides': {'seed.weight': 1.1}, 'alerts': ['review'], 'lessons_count': 1}
    assert 'private-preferences-token' not in response.text
    assert 'integration-secret-token' not in response.text
    assert 'apiToken' not in response.text


def test_status_offline_is_available(client, monkeypatch):
    monkeypatch.setattr(EagleClient, 'healthcheck', lambda self: {'online': False})
    assert client.get(PREFIX + '/status').json()['eagle']['online'] is False


@pytest.mark.parametrize('dry_run', [True, False])
def test_init_eagle_and_replay(client, tmp_path, dry_run):
    result = client.post(PREFIX + '/init-eagle', json={'dry_run': dry_run})
    assert result.status_code == 200 and result.json()['dry_run'] is dry_run
    assert (tmp_path / 'eagle_mapping.json').exists() is not dry_run
    result = client.post(PREFIX + '/replay-pending', json={'limit': 100, 'dry_run': dry_run})
    assert result.status_code == 200
    assert result.json()['status'] == ('dry_run' if dry_run else 'completed')


@pytest.mark.parametrize('target, fragment', [('macos', '<plist'), ('windows', '<Task')])
def test_schedule_dry_run_is_only_preview(client, tmp_path, target, fragment):
    response = client.post(PREFIX + '/schedule', json={'times': '21:15,08:20', 'os': target, 'dry_run': True})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['times'] == ['08:20', '21:15']
    assert fragment in result['artifact']
    assert result['config_path'] == str(ROOT / 'art_collector_bundle/config/pipeline.json')
    assert not (tmp_path / 'schedule_override.json').exists()
    assert not (tmp_path / 'schedule-run.cmd').exists()


def test_schedule_apply_uses_writable_overlay_and_survives_config_reload(client, tmp_path, monkeypatch):
    import art_collector.scheduler as scheduler
    source = ROOT / 'art_collector_bundle/config/pipeline.json'
    original = source.read_bytes()
    runner = Mock()
    artifacts = tmp_path / 'scheduled'
    monkeypatch.setattr(scheduler.sys, 'platform', 'darwin')
    # Use the real scheduler, redirecting the OS artifact and native command runner.
    def isolated_schedule(config_path, times, **kwargs):
        assert Path(config_path) == source
        return scheduler.schedule(config_path, times, output_dir=artifacts, runner=runner, **kwargs)
    monkeypatch.setattr(routes, 'schedule', isolated_schedule)
    result = client.post(PREFIX + '/schedule', json={'times': '07:30,20:10', 'os': 'auto', 'dry_run': False})
    assert result.status_code == 200, result.text
    assert Path(result.json()['artifact_path']).read_text() == result.json()['artifact']
    assert runner.call_count == 2
    assert source.read_bytes() == original
    assert json.loads((tmp_path / 'schedule_override.json').read_text())['schedule']['runs'] == ['07:30', '20:10']
    assert Config(root=ROOT / 'art_collector_bundle', data_dir=tmp_path).pipeline['schedule']['runs'] == ['07:30', '20:10']
    assert client.get(PREFIX + '/status').json()['schedule']['times'] == ['07:30', '20:10']


def test_invalid_schedule_is_friendly_and_does_not_write(client, tmp_path):
    result = client.post(PREFIX + '/schedule', json={'times': '25:99', 'os': 'macos', 'dry_run': False})
    assert result.status_code == 400
    assert not (tmp_path / 'schedule_override.json').exists()


def test_run_history_and_missing_run(client, tmp_path):
    manifest = seed_manifest(tmp_path)
    atomic_json(tmp_path / 'manifests/old.json', {'run_id': 'old', 'finished_at': '2026-11-01'})
    (tmp_path / 'manifests/broken.json').write_text('invalid')
    assert client.get(PREFIX + '/runs').json()['runs'][0] == manifest
    assert client.get(PREFIX + '/runs/run_20261202').json() == manifest
    assert client.get(PREFIX + '/runs/missing').status_code == 404
    assert client.get(PREFIX + '/runs/..%5Cprivate').status_code == 404


def test_hybrid_search_and_staging_preview(client, tmp_path):
    image = tmp_path / 'staging/run_one/骑士.png'
    image.parent.mkdir(parents=True)
    Image.new('RGB', (32, 32), 'blue').save(image)
    index = SemanticSearch(tmp_path / 'search.db')
    try:
        index.index({'id': 'knight', 'title': '月下骑士', 'total_score': 24, 'local_path': str(image),
                     'facets': {'pose_action': ['跪姿'], 'vibe_temperament': ['高冷'], 'archetype_role': ['骑士'], 'prop_env_elements': ['剑']}})
    finally:
        index.close()
    result = client.post(PREFIX + '/search', json={'query': '高冷 持剑 骑士 跪姿', 'image_path': None, 'limit': 10})
    assert result.status_code == 200, result.text
    payload = result.json()
    assert payload['backend'].startswith('sqlite')
    item = payload['results'][0]
    assert item['title'] == '月下骑士' and item['total_score'] == 24
    assert item['match_score'] > 0 and item['facets']['pose_action'] == ['跪姿']
    assert client.get(item['preview_url']).content == image.read_bytes()
    assert client.post(PREFIX + '/search', json={'query': '', 'image_path': str(image)}).status_code == 200
    assert client.post(PREFIX + '/search', json={'query': '', 'image_path': str(ROOT / 'app.py')}).status_code == 404


def test_search_does_not_create_preview_for_paths_outside_staging(client, monkeypatch, tmp_path):
    monkeypatch.setattr(SemanticSearch, 'search', lambda *a, **kw: [{'id': 'outside', 'local_path': str(tmp_path / 'outside.png'), 'preview_url': 'https://invalid'}])
    item = client.post(PREFIX + '/search', json={'query': 'test'}).json()['results'][0]
    assert 'preview_url' not in item


@pytest.mark.parametrize('url', ['/files/run/..%5Cprivate.png', '/files/run/%2E%2E%2Fprivate.png', '/files/..%5Cprivate/file.png', '/files/run/missing.png', '/files/run/config.json'])
def test_file_traversal_and_nonimages_are_rejected(client, tmp_path, url):
    atomic_json(tmp_path / 'staging/run/config.json', {'secret': True})
    assert client.get(PREFIX + url).status_code == 404


def test_file_and_manifest_symlinks_cannot_escape(client, tmp_path):
    secret = tmp_path / 'private.png'
    secret.write_bytes(b'private')
    folder = tmp_path / 'staging/run'
    folder.mkdir(parents=True)
    (folder / 'link.png').symlink_to(secret)
    (tmp_path / 'staging/escape').symlink_to(tmp_path, target_is_directory=True)
    assert client.get(PREFIX + '/files/run/link.png').status_code == 404
    assert client.get(PREFIX + '/files/escape/private.png').status_code == 404
    atomic_json(tmp_path / 'private.json', {'secret': True})
    (tmp_path / 'manifests').mkdir()
    (tmp_path / 'manifests/link.json').symlink_to(tmp_path / 'private.json')
    assert client.get(PREFIX + '/runs/link').status_code == 404
    assert client.get(PREFIX + '/runs').json()['runs'] == []


@pytest.mark.parametrize('mode', ['post-run', 'weekly'])
def test_evolve_tracks_eagle_changes_and_guardrails(client, tmp_path, monkeypatch, mode):
    atomic_json(tmp_path / 'evolution/eagle_snapshot.json', [
        {'id': 'moved', 'folders': ['a']}, {'id': 'deleted', 'folders': ['a']}])
    monkeypatch.setattr(EagleClient, 'list_items', lambda self: [{'id': 'moved', 'folders': ['b']}, {'id': 'new', 'folders': ['a']}])
    response = client.post(PREFIX + '/evolve', json={'mode': mode, 'dry_run': True, 'apply_safe_updates': False})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['mode'] == mode
    assert result['feedback']['moved_folder_count'] == 1
    assert result['feedback']['deleted_or_trashed_count'] == 1
    assert result['feedback']['manual_user_added_count'] == 1
    assert all(event['guardrail_check']['immutable_rules_intact'] for event in result['events'])
    assert not (tmp_path / 'evolution/events.jsonl').exists()
    response = client.post(PREFIX + '/evolve', json={'mode': mode, 'dry_run': False, 'apply_safe_updates': False})
    assert response.status_code == 200 and (tmp_path / 'evolution/events.jsonl').is_file()


@pytest.mark.parametrize('endpoint', ['init-eagle', 'evolve'])
def test_eagle_offline_errors_are_503_and_never_disclose_tokens(client, monkeypatch, endpoint):
    def offline(*args, **kwargs):
        raise EagleError('http://localhost:41595/?token=integration-secret-token')
    monkeypatch.setattr(EagleClient, 'init_eagle_folders', offline)
    monkeypatch.setattr(EagleClient, 'list_items', offline)
    response = client.post(PREFIX + '/' + endpoint, json={'dry_run': False})
    assert response.status_code == 503
    assert '41595' in response.json()['detail']
    assert 'integration-secret-token' not in response.text


@pytest.mark.parametrize('endpoint, body', [('search', {'limit': 101}), ('replay-pending', {'limit': 0}), ('schedule', {'os': 'linux'}), ('evolve', {'mode': 'unknown'})])
def test_invalid_requests(client, endpoint, body):
    assert client.post(PREFIX + '/' + endpoint, json=body).status_code == 422


def test_local_only_middleware_protects_new_router(client):
    assert client.get(PREFIX + '/status', headers={'host': 'example.com'}).status_code == 403
    assert client.post(PREFIX + '/init-eagle', headers={'origin': 'https://example.com'}, json={}).status_code == 403


def test_data_directory_precedence_and_injection(monkeypatch, tmp_path):
    monkeypatch.delenv('ART_COLLECTOR_DATA_DIR', raising=False)
    monkeypatch.delenv('REFERENCE_HUB_DATA', raising=False)
    monkeypatch.setattr(routes, 'ROOT', tmp_path)
    monkeypatch.setenv('ART_COLLECTOR_ROOT', str(ROOT / 'art_collector_bundle'))
    def directory(**kwargs):
        instance = routes._get_app(**kwargs)
        try:
            return instance.config.data_dir
        finally:
            instance.close()
            instance.eagle.client.close()
    assert directory() == tmp_path / 'data/art_collector'
    monkeypatch.setenv('REFERENCE_HUB_DATA', str(tmp_path / 'desktop-data'))
    assert directory() == tmp_path / 'desktop-data/art_collector'
    monkeypatch.setenv('ART_COLLECTOR_DATA_DIR', str(tmp_path / 'override'))
    assert directory() == tmp_path / 'override'
    assert directory(data_dir=tmp_path / 'injected') == tmp_path / 'injected'


def test_daily_tab_contract():
    html = (ROOT / 'static/index.html').read_text()
    js = (ROOT / 'static/app.js').read_text()
    for ident in ('view-collections', 'view-visual', 'view-jobs', 'view-daily', 'daily-panel',
                  'daily-init', 'daily-replay', 'daily-times', 'daily-os',
                  'daily-schedule-preview', 'daily-schedule-apply', 'daily-search-form',
                  'daily-query', 'daily-search', 'daily-results', 'daily-runs', 'daily-evolve'):
        assert f'id="{ident}"' in html
        assert f"$('{ident}')" in js
    assert '<button id="view-daily" class="view-tab" type="button" aria-pressed="false">画师日更</button>' in html
    assert 'id="daily-panel" class="daily-panel" aria-label="画师日更" hidden' in html
    for endpoint in ('status', 'runs', 'init-eagle', 'replay-pending', 'search', 'schedule', 'evolve'):
        assert endpoint in js


def test_staged_bundle_imports_and_config_loads_without_pyyaml(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location('art_payload_builder', ROOT / 'scripts/build_desktop.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    payload = tmp_path / 'app'
    builder.stage_application(payload)
    environment = {**os.environ, 'ART_COLLECTOR_DATA_DIR': str(tmp_path / 'data'), 'ART_COLLECTOR_ROOT': str(payload / 'art_collector_bundle')}
    script = """
import sys
sys.modules['yaml'] = None
import art_collector
import art_collector_routes
from art_collector.config import Config
config = Config()
assert config.validate()
instance = art_collector_routes._get_app()
assert instance.config.root == config.root
instance.close()
instance.eagle.client.close()
assert sys.modules['yaml'] is None
print('zero-PyYAML bundle import OK')
"""
    result = subprocess.run([sys.executable, '-B', '-c', script], cwd=payload, env=environment, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'zero-PyYAML bundle import OK'


def test_schedule_install_failure_is_friendly_and_keeps_saved_times(client, tmp_path, monkeypatch):
    import art_collector.scheduler as scheduler
    atomic_json(tmp_path / 'schedule_override.json', {'schedule': {
        'timezone': 'Asia/Shanghai', 'cron_times': [{'time_24h': '10:00'}]}})
    original = (tmp_path / 'schedule_override.json').read_bytes()
    def failed_runner(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0], stderr='integration-secret-token')
    def isolated_schedule(config_path, times, **kwargs):
        return scheduler.schedule(config_path, times, output_dir=tmp_path / 'scheduled', runner=failed_runner, **kwargs)
    monkeypatch.setattr(routes, 'schedule', isolated_schedule)
    response = client.post(PREFIX + '/schedule', json={'times': '11:30', 'os': 'windows', 'dry_run': False})
    assert response.status_code == 400
    assert 'integration-secret-token' not in response.text
    assert (tmp_path / 'schedule_override.json').read_bytes() == original


def test_daily_shell_preserves_other_view_visibility():
    import re
    import shutil
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for frontend behavior checks')
    source = (ROOT / 'static/app.js').read_text()
    function = re.search(r'^  function renderViewShell\(\) \{.*?^  }', source, re.M | re.S).group(0)
    script = r'''
const assert = require('node:assert/strict');
const fields = new Map();
const $ = id => {
  if (!fields.has(id)) fields.set(id, {hidden: false, attrs: {}, classes: {},
    classList: {toggle(name, value) { fields.get(id).classes[name] = value; }},
    setAttribute(name, value) { this.attrs[name] = value; }});
  return fields.get(id);
};
const state = {view: 'daily', libraryKey: 'library'};
''' + function + r'''
renderViewShell();
assert.equal($('daily-panel').hidden, false);
assert.equal($('view-daily').attrs['aria-pressed'], 'true');
for (const id of ['view-collections', 'view-visual', 'view-jobs']) assert.equal($(id).attrs['aria-pressed'], 'false');
for (const id of ['job-section', 'visual-search-panel', 'collection-grid', 'image-grid', 'empty-state', 'library-toolbar', 'collection-new-button']) assert.equal($(id).hidden, true, id);
for (const [view, button] of [['collections', 'view-collections'], ['visual', 'view-visual'], ['job', 'view-jobs'], ['collection', 'view-collections']]) {
  state.view = view; renderViewShell();
  assert.equal($('daily-panel').hidden, true);
  assert.equal($('view-daily').attrs['aria-pressed'], 'false');
  assert.equal($(button).attrs['aria-pressed'], 'true');
  assert.equal($('job-section').hidden, view !== 'job');
  assert.equal($('visual-search-panel').hidden, view !== 'visual');
}
'''
    result = subprocess.run([node], input=script, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


def test_daily_beginner_markup_and_advanced_details():
    from html.parser import HTMLParser

    class DailyMarkup(HTMLParser):
        def __init__(self):
            super().__init__()
            self.advanced = False
            self.advanced_ids = set()
            self.ids = []
            self.headings = 0
            self.time_presets = []
            self.examples = []

        def handle_starttag(self, tag, attributes):
            attrs = dict(attributes)
            if tag == 'details' and attrs.get('class') == 'daily-advanced':
                assert 'open' not in attrs
                self.advanced = True
            if attrs.get('id', '').startswith('daily-'):
                self.ids.append(attrs['id'])
                if self.advanced:
                    self.advanced_ids.add(attrs['id'])
            if 'data-daily-times' in attrs:
                self.time_presets.append(attrs['data-daily-times'])
            if 'data-daily-query' in attrs:
                self.examples.append(attrs['data-daily-query'])
            if tag == 'pre':
                assert self.advanced, 'Raw output must stay inside collapsed advanced details'
            if tag == 'h3':
                self.headings += 1

        def handle_endtag(self, tag):
            if tag == 'details':
                self.advanced = False

    html = (ROOT / 'static/index.html').read_text().split('id="daily-panel"', 1)[1].split('        </details>', 1)[0] + '</details>'
    parser = DailyMarkup()
    parser.feed(html)
    assert parser.headings == 3
    assert len(parser.ids) == len(set(parser.ids))
    assert {'daily-schedule-preview', 'daily-schedule-output', 'daily-evolution-output'} <= parser.advanced_ids
    assert parser.time_presets == ['09:00,21:00', '21:00']
    assert parser.examples == ['高冷 持剑 骑士', '强逆光 场景废墟', '优雅 礼服 人物']
    for label in ('1. 连接与每日自动收图', '2. 找灵感', '3. 今日收获', '自动识别当前电脑', '苹果电脑 (Mac)', 'Windows 电脑', '保存定时', '高级设置与技术细节（首次使用无需点开）'):
        assert label in html
    for jargon in ('Dry-Run', 'Pending', 'subject_type', 'match_score', 'aborted_error', 'auto ·'):
        assert jargon not in html


def test_daily_beginner_rendering_and_actions():
    """Execute production JS against a small DOM with isolated API responses."""
    import shutil
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for frontend behavior checks')
    source = (ROOT / 'static/app.js').read_text()
    daily = source[source.index('  function renderDailyView()'):source.index('  function showCollectionsHome()')]
    helper = source[source.index('  function node('):source.index('  function safeUrl(')]
    script = r'''
const assert = require('node:assert/strict');
class Element {
  constructor() { this.children = []; this.hidden = false; this.disabled = false; this.attrs = {}; this.handlers = {}; this.dataset = {}; this.value = ''; this.ownText = ''; }
  set textContent(value) { this.ownText = String(value); this.children = []; }
  get textContent() { return this.ownText + this.children.map(c => c.textContent).join(' '); }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.ownText = ''; this.children = items; }
  setAttribute(key, value) { this.attrs[key] = value; }
  addEventListener(key, handler) { this.handlers[key] = handler; }
  replaceWith(value) { this.replacement = value; }
}
const fields = new Map();
const $ = id => { if (!fields.has(id)) fields.set(id, new Element()); return fields.get(id); };
const times = [new Element(), new Element()];
times[0].dataset.dailyTimes = '09:00,21:00'; times[1].dataset.dailyTimes = '21:00';
const examples = [new Element()]; examples[0].dataset.dailyQuery = '高冷 持剑 骑士';
const document = {createElement: () => new Element(), activeElement: null,
  querySelectorAll: selector => selector === '[data-daily-times]' ? times : examples};
const list = value => Array.isArray(value) ? value : [];
const string = value => value == null ? '' : String(value);
let status = {eagle: {online: true, folders_complete: true}, pending_count: 0, schedule: {times: ['09:00','21:00']}};
let runs = [{status:'aborted_error', totals: {discovered:5, imported:5, rejected:0, queued_pending:0}}];
const requests = [];
const artwork = {name:'<img src=x onerror=alert(1)>', total_score:27, match_score:.92,
  preview_url:'/api/art-collector/files/run/art.png', facets:{subject_type:'角色', archetype_role:'女剑士', pose_action:'跪姿握剑', vibe_temperament:'高冷', camera_lighting:'强轮廓光', prop_env_elements:['板甲','大剑'], unknown_key:'hidden'}};
let searchResults = [artwork];
let failSearch = false;
async function api(path, options) {
  requests.push({path, body: options && JSON.parse(options.body)});
  if (path.endsWith('/status')) return status;
  if (path.endsWith('/runs')) return {runs};
  if (path.endsWith('/search')) { if (failSearch) throw Error('sqlite error'); return {backend:'sqlite-fts5-hybrid',results:searchResults}; }
  if (path.endsWith('/schedule')) return {dry_run:JSON.parse(options.body).dry_run, notes:[]};
  return {status:'completed'};
}
''' + helper + daily + r'''
(async () => {
  $('daily-os').value = 'auto';
  await loadDaily();
  assert.match($('daily-eagle').textContent, /✓ Eagle 已连接 · 画师日更 8 个分类目录已就绪/);
  assert.equal($('daily-init').hidden, true);
  assert.equal($('daily-replay').hidden, true);
  assert.equal($('daily-pending').textContent, '暂无待补导图片');
  const harvest = $('daily-runs').textContent;
  for (const label of ['发现候选 5 张', '下载成功 0 张', '原图已审 0 张', '筛选通过 0 张', '入库核验 5 张', '拦截杂图 0 张', '待补导 0 张', '部分成功（旧记录异常）', '00 待分类', '07 平面与运营']) assert.ok(harvest.includes(label), label);
  assert.ok(!harvest.includes('已查看'));
  for (const raw of ['aborted_error', 'discovered', '{']) assert.ok(!harvest.includes(raw));
  assert.equal(dailyRunLabel({status:'aborted_error', totals:{imported:0}}), '执行失败');
  assert.equal(dailyRunLabel({status:'completed'}), '已完成');
  assert.equal(dailyRunLabel({status:'completed_with_pending'}), '等待补导');
  status = {...status, eagle: {online:false, folders_complete:false}, pending_count:3};
  await loadDaily();
  assert.equal($('daily-init').hidden, false); assert.equal($('daily-replay').hidden, false);
  assert.match($('daily-pending').textContent, /有 3 张图待补进 Eagle/);
  $('daily-times').value = '12:30'; document.activeElement = $('daily-times'); await loadDaily();
  assert.equal($('daily-times').value, '12:30'); document.activeElement = null;
  times[1].handlers.click(); assert.equal($('daily-times').value, '21:00');
  assert.equal(requests.filter(r => r.path.endsWith('/schedule')).length, 0);
  await $('daily-schedule-apply').handlers.click();
  assert.deepEqual(requests.find(r => r.path.endsWith('/schedule')).body, {times:'21:00',os:'auto',dry_run:false});
  examples[0].handlers.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.find(r => r.path.endsWith('/search')).body.query, '高冷 持剑 骑士');
  assert.equal($('daily-search-summary').textContent, '找到 1 张灵感参考');
  const result = $('daily-results').textContent;
  for (const label of ['推荐 · 27/30 分', '匹配度 92%', '类型：角色', '职业：女剑士', '动作：跪姿握剑', '气质：高冷', '光影：强轮廓光', '元素：板甲/大剑']) assert.ok(result.includes(label), label);
  for (const raw of ['subject_type', 'archetype_role', 'pose_action', 'vibe_temperament', 'camera_lighting', 'match_score', 'sqlite', 'unknown_key']) assert.ok(!result.includes(raw), raw);
  assert.equal($('daily-results').children[0].children[1].textContent, artwork.name);
  renderDailyResults([{name:'No preview',preview_url:'https://untrusted.example/image.png',facets:{}}]);
  assert.equal($('daily-results').children[0].children[0].textContent, '暂无预览');
  searchResults = []; await searchDaily(); assert.match($('daily-search-summary').textContent, /还没找到/);
  failSearch = true; await searchDaily();
  assert.equal($('daily-results').attrs['aria-busy'], 'false'); assert.equal($('daily-search').disabled, false);
  assert.ok(!$('daily-status').textContent.includes('sqlite'));
  assert.equal($('daily-debug-output').textContent, 'sqlite error');
  runs = []; await loadDaily(); assert.match($('daily-runs').textContent, /还没有收图记录/);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    result = subprocess.run([node], input=script, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


def test_v0191_daily_6zone_funnel_outcomes_diff_preflight_and_async_cancel():
    """Verify v0.19.1 6-zone behaviors: 5-stage funnel, strict outcomes, schedule diff, M1 states, preflight, async poll/cancel, and zero-sample gate."""
    import shutil
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for frontend behavior checks')
    source = (ROOT / 'static/app.js').read_text()
    daily = source[source.index('  function renderDailyView()'):source.index('  function showCollectionsHome()')]
    helper = source[source.index('  function node('):source.index('  function safeUrl(')]
    script = r'''
const assert = require('node:assert/strict');
class Element {
  constructor() { this.children = []; this.hidden = false; this.disabled = false; this.checked = false; this.attrs = {}; this.handlers = {}; this.dataset = {}; this.value = ''; this.ownText = ''; this.className = ''; }
  set textContent(value) { this.ownText = String(value); this.children = []; }
  get textContent() { return this.ownText + this.children.map(c => c.textContent).join(' '); }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.ownText = ''; this.children = items; }
  setAttribute(key, value) { this.attrs[key] = value; }
  addEventListener(key, handler) { this.handlers[key] = handler; }
  replaceWith(value) { this.replacement = value; }
}
const fields = new Map();
const $ = id => { if (!fields.has(id)) fields.set(id, new Element()); return fields.get(id); };
const document = {createElement: () => new Element(), activeElement: null, querySelectorAll: () => [], querySelector: () => null};
const list = value => Array.isArray(value) ? value : [];
const string = value => value == null ? '' : String(value);
const requests = [];
let pollCount = 0;
let cancelSent = false;
let resolveFirstPoll;
const firstPoll = new Promise(resolve => { resolveFirstPoll = resolve; });
const statusPayload = {
  eagle: {online: true, folders_complete: true},
  pending_count: 0,
  checked_at: '2026-12-04T12:00:00+08:00',
  platforms: {
    artstation: {platform: 'artstation', label: 'ArtStation', access_mode: 'anonymous', state: 'online', detail: '可匿名访问', checked_at: '2026-12-04T12:00:00+08:00'},
    pinterest: {platform: 'pinterest', label: 'Pinterest', access_mode: 'anonymous', state: 'online', detail: '可匿名访问', checked_at: '2026-12-04T12:00:00+08:00'},
    x_twitter: {platform: 'x_twitter', label: 'X / Twitter', access_mode: 'anonymous', state: 'online', detail: '公开接口可能限流', checked_at: '2026-12-04T12:00:00+08:00'},
    pixiv: {platform: 'pixiv', label: 'Pixiv', access_mode: 'dedicated_chrome', state: 'needs_login', detail: '尚未登录', checked_at: '2026-12-04T12:00:00+08:00'},
    weibo: {platform: 'weibo', label: '微博', access_mode: 'qr_login', state: 'logged_in', detail: '已保存会话', checked_at: '2026-12-04T12:00:00+08:00'},
    xiaohongshu: {platform: 'xiaohongshu', label: '小红书', access_mode: 'local_service', state: 'timeout_unknown', detail: '检测超时', checked_at: '2026-12-04T12:00:00+08:00'},
  },
  schedule: {
    times: ['09:00', '21:00'],
    platforms: ['artstation', 'pinterest'],
    limit: 12,
    target_folder_id: '',
    query: '',
    installed: true,
    defaults: {limit: 12, platforms: ['artstation', 'pinterest']},
    os_health: {
      health: 'degraded',
      checked_at: '2026-12-04T12:00:00+08:00',
      os_task: {queried: true, exists: true, enabled: true, state: 'Ready', next_run_at: '2026-12-04T21:00:00+08:00', last_result_code: 8, last_result_meaning: 'download_failed'},
      last_business_run: {run_id: 'run_win_1', outcome: 'download_failed', finished_at: '2026-12-04T11:01:00+08:00'},
      dependencies: {workbench_service: 'missing', xiaohongshu: 'timeout_unknown'},
    },
  },
  observatory: {platform_yield: [], seed_leaderboard: [], drift: {pass_rate: 0, alerts: []}, preferences: {total_feedback: 0}, recent_events: []},
};
const runsPayload = {
  runs: [{
    run_id: 'run_win_1',
    status: 'aborted_error',
    outcome: 'download_failed',
    funnel: {discovered: 50, downloaded: 0, inspected: 0, passed: 0, imported_verified: 0, deduped_known: 2, pending_import: 0, replayed_from_pending: 0},
    totals: {discovered: 50, imported: 0, rejected: 0, queued_pending: 0},
    platform_breakdown: [
      {platform: 'artstation', label: 'ArtStation', attempt_state: 'attempted_ok', quota: 25, discovered: 14, downloaded: 0, inspected: 0, passed: 0, imported_verified: 0},
      {platform: 'weibo', label: '微博', attempt_state: 'not_reached', quota: 12, discovered: 0, downloaded: 0, inspected: 0, passed: 0, imported_verified: 0},
    ],
    structured_errors: [{
      error_code: 'download_fake_ip_blocked',
      failed_stage: 'download',
      platform: 'pixiv',
      message: '下载地址被解析到代理 Fake-IP 段，已按安全策略拦截',
      recoverable: true,
      retryable: true,
      next_action: {kind: 'network_diagnostic', label: '运行下载链路预检', zone: 'D'},
      count: 36,
      sample_host: 'i.pximg.net',
      run_id: 'run_win_1',
    }],
  }],
};
async function api(path, options) {
  const body = options && options.body ? JSON.parse(options.body) : null;
  requests.push({path, body});
  if (path.endsWith('/status')) return statusPayload;
  if (path.endsWith('/runs')) return runsPayload;
  if (path.endsWith('/download/preflight')) {
    return {
      checked_at: '2026-12-04T12:01:00+08:00',
      network_mode: 'fake_ip_tun',
      proxy_env_detected: true,
      fake_ip_policy: 'allowlist',
      hosts: [{platform: 'pixiv', host: 'i.pximg.net', resolved_class: 'fake_ip', verdict: 'ok_fake_ip_allowlisted', error_code: null}],
      summary: {ok: true, error_code: null, message: '下载链路预检通过', next_action: null},
    };
  }
  if (path.endsWith('/schedule/health?refresh=1')) {
    return {...statusPayload.schedule.os_health, health: 'healthy'};
  }
  if (path.endsWith('/auto-run/start')) {
    return {run_id: 'run_async_1', state: 'queued', poll_url: '/api/art-collector/auto-run/run_async_1'};
  }
  if (path.endsWith('/auto-run/run_async_1/cancel')) {
    cancelSent = true;
    return {run_id: 'run_async_1', state: 'running', stage: 'download', cancel_requested: true};
  }
  if (path.endsWith('/auto-run/run_async_1')) {
    pollCount += 1;
    if (pollCount === 1) resolveFirstPoll();
    if (!cancelSent) {
      return {run_id: 'run_async_1', state: 'running', stage: 'download', current_platform: 'pixiv', funnel: {discovered: 12, downloaded: 0, inspected: 0, passed: 0, imported_verified: 0}};
    }
    return {
      run_id: 'run_async_1',
      state: 'cancelled',
      stage: 'report',
      result: {
        run_id: 'run_async_1',
        outcome: 'cancelled',
        status: 'aborted_error',
        funnel: {discovered: 12, downloaded: 0, inspected: 0, passed: 0, imported_verified: 0, deduped_known: 0, pending_import: 0, replayed_from_pending: 0},
        platform_breakdown: [{platform: 'pixiv', label: 'Pixiv', attempt_state: 'cancelled', quota: 12, discovered: 12, downloaded: 0, inspected: 0, passed: 0, imported_verified: 0}],
        structured_errors: runsPayload.runs[0].structured_errors,
        imported_items: [],
      },
    };
  }
  return {};
}
''' + helper + daily + r'''
(async () => {
  // Make polling instantaneous in unit test
  const origSetTimeout = global.setTimeout;
  global.setTimeout = (fn) => origSetTimeout(fn, 5);
  $('daily-src-artstation').checked = true;
  $('daily-src-pinterest').checked = true;
  $('daily-src-pixiv').checked = true;
  $('daily-collect-limit').value = '50';
  await loadDaily();

  // 1. Canonical default limit 12 & diff banner detected (50 vs 12, 3 platforms vs 2)
  assert.equal(dailyDefaultLimit(), 12);
  assert.equal($('daily-schedule-diff').hidden, false);
  assert.match($('daily-schedule-diff-text').textContent, /本次 50 vs 定时 12/);

  // 2. 5-stage funnel & strict outcome & structured error & platform breakdown in Card 3
  const runsText = $('daily-runs').textContent;
  for (const text of ['下载失败', '发现候选 50 张', '下载成功 0 张', '原图已审 0 张', '筛选通过 0 张', '入库核验 0 张', '已知去重 2 张', 'Fake-IP', '未轮到']) {
    assert.ok(runsText.includes(text), text);
  }
  assert.ok(!runsText.includes('已查看'));

  // 3. Zero-sample observatory gate (never "指标稳定")
  assert.match($('daily-evo-drift').textContent, /尚无足够样本/);
  assert.ok(!$('daily-evo-drift').textContent.includes('指标稳定'));

  // 4. Unified M1 platform cards (including timeout_unknown!)
  const cardsText = $('daily-platform-cards').textContent;
  assert.ok(cardsText.includes('检测超时（状态未知）'));
  assert.ok(cardsText.includes('待登录'));
  assert.ok(cardsText.includes('可直连'));

  // 5. Real OS schedule health rendering
  assert.match($('daily-schedule-health-pill').textContent, /部分依赖异常/);
  assert.match($('daily-schedule-health-details').textContent, /系统退出码：8（下载失败）/);
  await loadScheduleHealth(true);
  assert.match($('daily-schedule-health-pill').textContent, /系统任务正常/);

  // 6. Download preflight
  await runDailyPreflight();
  assert.equal($('daily-preflight-box').hidden, false);
  assert.match($('daily-preflight-summary').textContent, /Fake-IP/);
  assert.match($('daily-preflight-hosts').textContent, /i\.pximg\.net/);

  // 7. Strict outcome summary: download_failed never falls into "暂无新图"
  const dlSummary = formatDailyCollectOutcome({outcome: 'download_failed', funnel: {discovered: 50, downloaded: 0, inspected: 0, passed: 0, imported_verified: 0}});
  assert.match(dlSummary, /下载失败/);
  assert.ok(!dlSummary.includes('暂无新图'));
  const noNewSummary = formatDailyCollectOutcome({outcome: 'no_new_items', no_new_reason: 'all_known_duplicates', degraded: true, funnel: {discovered: 5, downloaded: 0, inspected: 0, passed: 0, imported_verified: 0}});
  assert.match(noNewSummary, /已收录去重/);
  assert.match(noNewSummary, /部分已选平台访问异常/);

  // 8. Async auto-run start -> poll -> cancel (deterministic barrier, zero timer race)
  const runPromise = runDailyCollect();
  await firstPoll;
  await cancelDailyRun();
  const finalMsg = await runPromise;
  assert.equal(cancelSent, true);
  assert.ok(pollCount >= 2);
  assert.match(finalMsg, /已取消/);
  assert.equal($('daily-live-progress').hidden, true);
  global.setTimeout = origSetTimeout;
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    result = subprocess.run([node], input=script, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


def test_auto_run_endpoint_returns_safe_previews_and_folder_deltas(client, monkeypatch, tmp_path):
    img = tmp_path / 'staging/run_auto_1/cand_artstation_abc12345.png'
    img.parent.mkdir(parents=True)
    Image.new('RGB', (1000, 700), (40, 80, 120)).save(img)

    def fake_auto_run(self, platforms=None, query='', limit=10, slot='manual', dry_run=False, **kwargs):
        return {
            'run_id': 'run_auto_1',
            'status': 'completed',
            'totals': {'discovered': 1, 'downloaded': 1, 'passed': 1, 'rejected': 0, 'imported': 1, 'queued_pending': 0},
            'platform_statuses': [{'platform': 'artstation', 'label': 'ArtStation', 'status': 'ok', 'found': 1, 'note': ''}],
            'folder_deltas': [{'folder_code': '01', 'folder_id': 'folder-1', 'folder_name': '01 场景环境', 'count': 1}],
            'imported_items': [{
                'candidate_id': 'cand_artstation_abc12345',
                'title': 'Atmospheric Ruins',
                'author': 'Donglu Yu',
                'platform': 'artstation',
                'source_url': 'https://www.artstation.com/artwork/abc',
                'local_path': str(img),
                'state': 'verified',
                'folder_code': '01',
                'folder_name': '01 场景环境',
                'folder_id': 'folder-1',
                'total_score': 24,
            }],
            'eagle_counts': {'01': {'folder_id': 'folder-1', 'folder_name': '01 场景环境', 'count': 1}},
        }

    from art_collector.service import Application
    monkeypatch.setattr(Application, 'auto_run', fake_auto_run)
    response = client.post(PREFIX + '/auto-run', json={'platforms': ['artstation'], 'query': 'Donglu Yu', 'limit': 6})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload['totals']['imported'] == 1
    assert payload['imported_items'][0]['preview_url'] == '/api/art-collector/files/run_auto_1/cand_artstation_abc12345.png'
    assert 'local_path' not in payload['imported_items'][0]


def test_v0200_simplified_3tab_sidebar_settings_hub_xhs_and_0sample_gate():
    """Verify v0.20.0 UI simplification contracts: 3-tab topbar, collapsible sidebar, 7-tab Settings Hub, transparent GitHub Star link, unified connect modal, XHS service endpoints, 3-step onboarding, and strict 0-sample observatory gate."""
    import re
    import shutil

    html = (ROOT / 'static/index.html').read_text(encoding='utf-8')
    js = (ROOT / 'static/app.js').read_text(encoding='utf-8')

    # 1. Topbar simplified to 3 primary tabs; view-jobs moved into search-subtabs
    nav_block = html.split('<nav class="topbar-nav"', 1)[1].split('</nav>', 1)[0]
    assert nav_block.count('<button ') == 3
    for ident in ('view-daily', 'view-visual', 'view-collections'):
        assert f'id="{ident}"' in nav_block
    assert 'id="view-jobs"' not in nav_block
    subtabs_block = html.split('id="search-subtabs"', 1)[1].split('</div>', 1)[0]
    assert 'id="view-jobs"' in subtabs_block and 'id="search-subtab-visual"' in subtabs_block

    # 2. Collapsible sidebar + Settings Hub (7 tabs) + transparent GitHub Star link
    for ident in (
        'sidebar-toggle', 'workspace-main', 'brief-panel', 'settings-hub-button', 'settings-hub-dialog',
        'platform-connect-dialog', 'onboarding-step-1', 'onboarding-step-2', 'onboarding-step-3',
        'hub-xhs-install', 'hub-xhs-start', 'hub-xhs-stop', 'connect-xhs-install', 'about-github-star-link',
        'hub-evo-empty-gate', 'hub-evo-content', 'daily-evo-actions', 'daily-evo-grid',
    ):
        assert f'id="{ident}"' in html, ident
    for tab in ('platforms', 'schedule', 'ai', 'codex', 'preflight', 'evolution', 'about'):
        assert f'data-settings-tab="{tab}"' in html
        assert f'data-settings-pane="{tab}"' in html
    star_tag = re.search(r'<a[^>]*id="about-github-star-link"[^>]*>.*?</a>', html, re.S)
    assert star_tag is not None
    assert 'href="https://github.com/XwenQing/visual-reference-hub"' in star_tag.group(0)
    assert 'target="_blank"' in star_tag.group(0) and 'rel="noopener noreferrer"' in star_tag.group(0)
    assert 'GitHub 点 Star' in star_tag.group(0)

    # 3. All 6 daily platforms & all 9 search platforms checked by default, platform selectors hidden, disclosures collapsed by default
    for pid in ('daily-src-artstation', 'daily-src-pinterest', 'daily-src-x', 'daily-src-pixiv', 'daily-src-weibo', 'daily-src-xhs'):
        assert f'id="{pid}" type="checkbox" checked' in html, pid
    assert '<div class="daily-platform-checks" aria-label="自动检索平台" hidden>' in html
    assert '<fieldset class="source-fieldset" hidden>' in html
    assert 'id="external-auto-sources-note"' in html
    for src in ('pinterest', 'artstation', 'x', 'pixiv', 'huaban', 'behance', 'xiaohongshu', 'douyin', 'weibo'):
        assert f'name="sources" value="{src}" checked' in html, src
    for disc in ('daily-platforms-disclosure', 'daily-run-options-disclosure', 'daily-evo-disclosure'):
        tag = re.search(rf'<details[^>]*id="{disc}"[^>]*>', html)
        assert tag is not None, disc
        assert ' open' not in tag.group(0), disc
    auth_skill = (ROOT / 'skills/visual-reference-hub-auth/SKILL.md').read_text(encoding='utf-8')
    for kw in ('Pixiv', '微博', '小红书', '花瓣', '抖音', 'douyin-open-cli', '24 小时'):
        assert kw in auth_skill, kw
    for forbidden in ('永久记住', '一次登录后续免再扫', '并长期记住'):
        assert forbidden not in html and forbidden not in js, forbidden

    # 4. Frozen v0.20.0 backend endpoints & F1/F2 alignments wired in app.js
    for token in (
        '/api/art-collector/capabilities', '/api/art-collector/xhs/service',
        'xhs/service/install', 'xhs/service/start', 'xhs/service/stop',
        'windows_bootstrap', 'macos_bootstrap', "'starting'",
    ):
        assert token in js, token

    # 5. Executable Node check: strict 0-sample gate hides evo actions/grid and unlocks only on real imported/reviewed samples
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for frontend behavior checks')
    daily = js[js.index('  function renderDailyView()'):js.index('  function showCollectionsHome()')]
    helper = js[js.index('  function node('):js.index('  function safeUrl(')]
    script = r'''
const assert = require('node:assert/strict');
class Element {
  constructor() { this.children = []; this.hidden = false; this.disabled = false; this.attrs = {}; this.handlers = {}; this.dataset = {}; this.value = ''; this.ownText = ''; this.style = {}; }
  set textContent(value) { this.ownText = String(value); this.children = []; }
  get textContent() { return this.ownText + this.children.map(c => c.textContent).join(' '); }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.ownText = ''; this.children = items; }
  setAttribute(key, value) { this.attrs[key] = value; }
  addEventListener(key, handler) { this.handlers[key] = handler; }
}
const fields = new Map();
const $ = id => { if (!fields.has(id)) fields.set(id, new Element()); return fields.get(id); };
const document = {createElement: () => new Element(), activeElement: null, querySelectorAll: () => [], querySelector: () => null};
const list = value => Array.isArray(value) ? value : [];
const string = value => value == null ? '' : String(value);
async function api() { return {}; }
''' + helper + daily + r'''
// Zero imported/reviewed samples (even if discovered > 0!) -> actions & grid strictly hidden
renderEvolutionObservatory({
  platform_yield: [{platform: 'artstation', label: 'ArtStation', discovered: 14, passed: 0, rejected: 0, imported: 0, pass_rate: 0}],
  seed_leaderboard: [{seed_id: 's1', platform: 'artstation', candidates_found: 14, weight: 1.0, pass_rate: 0}],
  drift: {pass_rate: 0, alerts: []},
  preferences: {total_feedback: 0},
  recent_events: [],
});
assert.equal($('daily-evo-actions').hidden, true);
assert.equal($('daily-evo-grid').hidden, true);
assert.equal($('hub-evo-empty-gate').hidden, false);
assert.equal($('hub-evo-content').hidden, true);
assert.match($('daily-evo-drift').textContent, /尚无足够样本/);

// Once real imported samples exist -> observatory unlocks
renderEvolutionObservatory({
  platform_yield: [{platform: 'artstation', label: 'ArtStation', discovered: 10, passed: 4, rejected: 2, imported: 3, pass_rate: 0.4}],
  seed_leaderboard: [{seed_id: 's1', platform: 'artstation', term: 'ruins', candidates_found: 10, weight: 1.2, pass_rate: 0.4}],
  drift: {pass_rate: 0.4, alerts: []},
  preferences: {total_feedback: 0},
  recent_events: [],
});
assert.equal($('daily-evo-actions').hidden, false);
assert.equal($('daily-evo-grid').hidden, false);
assert.equal($('hub-evo-empty-gate').hidden, true);
assert.equal($('hub-evo-content').hidden, false);
assert.match($('hub-evo-summary').textContent, /入库 3 张/);
'''
    result = subprocess.run([node], input=script, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
