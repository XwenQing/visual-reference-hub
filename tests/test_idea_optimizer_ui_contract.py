"""Executable UI contracts for explicit application of model-generated plans."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def frontend_function(name):
    source = (ROOT / 'static' / 'app.js').read_text()
    match = re.search(rf'^  (?:async )?function {name}\([^\n]*\).*?(?=^  (?:async )?function |\Z)', source, re.M | re.S)
    assert match, f'Missing frontend behavior: {name}'
    return match.group(0)


def run_node(script):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for frontend contract checks')
    result = subprocess.run([node, '-e', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_plan_application_requires_explicit_action_and_preserves_reference_controls():
    functions = '\n'.join(frontend_function(name) for name in (
        'ideaDefaultMode', 'ideaResponseCurrent', 'applyIdeaPlan',
    ))
    run_node(r'''
const assert = require('node:assert/strict');
const fields = {
  brief: {value: '用户后来修改的描述'}, keywords: {value: 'old'},
  'ai-mode': {value: 'none'}, 'precision-must-have': {value: 'old'},
  'precision-exclude': {value: 'old'}, 'precision-enabled': {checked: false},
  'source-urls': {value: 'https://www.behance.net/artist'},
  'visual-target-external': {checked: false}, 'visual-target-eagle': {checked: true},
};
const sourceFields = [{value: 'pinterest', checked: false}, {value: 'behance', checked: true}, {value: 'huaban', checked: false}];
const focusFields = [{value: 'layout', checked: false}, {value: 'color', checked: true}];
const $ = id => fields[id];
const document = {querySelectorAll(selector) { return selector.includes('precision-focus') ? focusFields : sourceFields; }};
const state = {aiApiAvailable: false, aiAvailable: true};
const ideaState = {sequence: 4, id: 'current', loading: false, result: {optimized_text: 'preview'}, error: ''};
const visualSearchState = {images: [{key: 'image', crop: {x: .1}, role: 'negative'}]};
const plan = {optimized_text: '优化后的海报方向', keywords: ['poster', 'layout'], sources: ['pinterest'], focus: ['layout'], must_have: '大字', exclude: '摄影'};
const ideaPreviewPlan = () => plan;
const validateIdeaPlan = () => '';
const sourceUrls = () => fields['source-urls'].value ? [fields['source-urls'].value] : (fields.brief.value.includes('https://huaban.com/boards/123/') ? ['https://huaban.com/boards/123/'] : []);
const classifySourceUrl = url => url.includes('huaban.com') ? 'huaban' : 'behance';
const rememberVisualScope = () => {};
const renderSourceLinkHelp = () => {};
const renderSearchForm = () => {};
const renderIdeaOptimizer = () => {};
const ideaDraftFingerprint = () => 'fingerprint';
const toast = () => {};
''' + functions + r'''
assert.equal(ideaDefaultMode(), 'codex', 'No-model search defaults to an available independent optimizer');
fields['ai-mode'].value = 'api';
assert.equal(ideaDefaultMode(), 'api');
fields['ai-mode'].value = 'none';
assert.equal(ideaResponseCurrent(4, 'current'), true);
assert.equal(ideaResponseCurrent(3, 'current'), false, 'Old request cannot replace the preview');
assert.equal(ideaResponseCurrent(4, 'previous'), false, 'Another task cannot replace the preview');
assert.equal(fields.brief.value, '用户后来修改的描述', 'Merely receiving a plan does not change the draft');
ideaState.loading = true;
applyIdeaPlan();
assert.equal(fields.brief.value, '用户后来修改的描述', 'Cannot apply while a refinement is running');
ideaState.loading = false;
applyIdeaPlan();
assert.equal(fields.brief.value, plan.optimized_text);
assert.equal(fields.keywords.value, 'poster，layout');
assert.equal(fields['precision-must-have'].value, '大字');
assert.equal(sourceFields[0].checked, true);
assert.equal(sourceFields[1].checked, true, 'Source-link platforms must survive plan application');
assert.equal(focusFields[0].checked, true);
assert.equal(focusFields[1].checked, false);
assert.equal(fields['ai-mode'].value, 'none', 'Applying a plan cannot turn on a search model');
assert.equal(fields['precision-enabled'].checked, false);
assert.equal(fields['visual-target-external'].checked, false, 'Applying a plan cannot expand the search target');
assert.equal(fields['source-urls'].value, 'https://www.behance.net/artist');
assert.deepEqual(visualSearchState.images, [{key: 'image', crop: {x: .1}, role: 'negative'}]);
fields['source-urls'].value = '';
fields.brief.value = '参考这个画板 @https://huaban.com/boards/123/';
applyIdeaPlan();
assert.equal(fields.brief.value, plan.optimized_text);
assert.equal(fields['source-urls'].value, 'https://huaban.com/boards/123/', 'Applying an optimized brief must first preserve URLs extracted from the previous brief');
assert.equal(sourceFields[2].checked, true, 'The inline board source remains selected after application');
assert.deepEqual(sourceUrls(), ['https://huaban.com/boards/123/']);
''')


def test_optimizer_has_explicit_preview_apply_and_stop_controls():
    html = (ROOT / 'static' / 'index.html').read_text()
    for identifier in ['idea-toggle', 'idea-panel', 'idea-mode', 'idea-optimize', 'idea-cancel',
                       'idea-preview', 'idea-preview-text', 'idea-instruction', 'idea-apply']:
        assert f'id="{identifier}"' in html
    version = re.search(r'^VERSION = "([^"]+)"', (ROOT / 'app.py').read_text(), re.M).group(1)
    assert f'/static/app.js?v={version}' in html
    assert f'/static/style.css?v={version}' in html


def test_cancel_while_creation_is_pending_and_ignore_results_after_reset():
    functions = '\n'.join(frontend_function(name) for name in (
        'ideaResponseCurrent', 'cancelIdeaRequest', 'consumeIdeaResponse',
        'runIdeaOptimization', 'cancelIdeaOptimization', 'resetIdeaOptimizer',
    ))
    run_node(r'''
const assert = require('node:assert/strict');
const fields = {brief: {value: '原始文字'}, 'idea-instruction': {value: ''}, 'idea-mode': {value: 'api'}, keywords: {value: ''}};
const $ = id => fields[id];
const string = value => value == null ? '' : String(value);
const state = {aiApiAvailable: true, aiAvailable: false};
const ideaState = {sequence: 0, id: '', loading: false, cancelling: false, result: null, requestCount: 0};
const precisionInput = () => ({must_have: '', exclude: '', focus: ['layout']});
const selectedSources = () => ['pinterest'];
const sourceUrls = () => [];
const splitKeywords = () => [];
const ideaDraftFingerprint = () => fields.brief.value;
const renderIdeaOptimizer = () => {};
const setIdeaPreview = plan => { if (plan.optimized_text) throw new Error('Cancelled or stale result must not reach the preview'); };
const scheduleIdeaPoll = () => { throw new Error('Cancelled task cannot start polling'); };
const toast = () => {};
let resolveCreation;
const calls = [];
const api = (url, options) => {
  calls.push({url, body: options.body});
  if (url === '/api/idea-optimizations') return new Promise(resolve => { resolveCreation = resolve; });
  if (url.endsWith('/cancel')) return Promise.resolve({id: url.split('/')[3], status: 'cancelled', ai_request_count: 1, error: ''});
  throw new Error('Unexpected endpoint ' + url);
};
''' + functions + r'''
(async () => {
  const run = runIdeaOptimization();
  assert.equal(ideaState.loading, true);
  await cancelIdeaOptimization();
  assert.equal(ideaState.cancelling, true, 'Cancellation is not claimed until the server identifies and cancels the task');
  resolveCreation({id: 'first', status: 'queued', result: null});
  await run;
  assert.equal(ideaState.status, 'cancelled');
  assert.equal(ideaState.cancelling, false);
  assert.equal(fields.brief.value, '原始文字');
  assert.equal(calls[1].url, '/api/idea-optimizations/first/cancel');
  const second = runIdeaOptimization();
  resetIdeaOptimizer();
  fields.brief.value = '清空后用户新输入';
  resolveCreation({id: 'second', status: 'running', result: null});
  await second;
  await Promise.resolve();
  assert.equal(ideaState.id, '');
  assert.equal(ideaState.result, null);
  assert.equal(fields.brief.value, '清空后用户新输入');
  assert.equal(calls[3].url, '/api/idea-optimizations/second/cancel', 'Late task creation must cancel the orphaned task');
  assert.equal(calls.some(call => call.url.includes('/api/jobs') || call.url.includes('eagle')), false);
})().catch(error => { console.error(error); process.exitCode = 1; });
''')


def test_model_response_only_changes_preview_and_failure_keeps_previous_plan():
    functions = '\n'.join(frontend_function(name) for name in ('ideaResponseCurrent', 'consumeIdeaResponse'))
    run_node(r'''
const assert = require('node:assert/strict');
const string = value => value == null ? '' : String(value);
const ideaState = {sequence: 3, id: 'new', loading: true, result: {optimized_text: '上一版'}, error: ''};
const originalDraft = {text: '用户在运行期间改过的想法'};
let preview = null;
const setIdeaPreview = plan => { preview = plan; };
const renderIdeaOptimizer = () => {};
const scheduleIdeaPoll = () => {};
''' + functions + r'''
consumeIdeaResponse({status: 'complete', result: {optimized_text: '过期方案'}}, 2, 'old');
assert.equal(preview, null);
consumeIdeaResponse({status: 'complete', result: {optimized_text: '新方案'}, ai_request_count: 1}, 3, 'new');
assert.equal(preview.optimized_text, '新方案');
assert.equal(originalDraft.text, '用户在运行期间改过的想法');
consumeIdeaResponse({status: 'failed', error: '模型服务暂不可用', result: null}, 3, 'new');
assert.equal(ideaState.result.optimized_text, '新方案', 'A failed refinement must retain the usable previous preview');
assert.equal(ideaState.error, '模型服务暂不可用');
''')


def test_missing_optimizer_task_ends_polling_and_allows_retry():
    functions = '\n'.join(frontend_function(name) for name in ('ideaResponseCurrent', 'handleIdeaRequestFailure'))
    run_node(r'''
const assert = require('node:assert/strict');
const ideaState = {sequence: 2, id: 'lost', loading: true, cancelling: false, result: {optimized_text: '上一版'}, pollFailures: 0};
let scheduled = 0;
const scheduleIdeaPoll = () => { scheduled++; };
const renderIdeaOptimizer = () => {};
''' + functions + r'''
const missing = Object.assign(new Error('任务不存在'), {status: 404});
handleIdeaRequestFailure(missing, 2, 'lost');
assert.equal(ideaState.loading, false);
assert.equal(ideaState.cancelling, false);
assert.equal(ideaState.remoteUncertain, false);
assert.equal(ideaState.status, 'failed');
assert.equal(ideaState.result.optimized_text, '上一版');
assert.equal(scheduled, 0, 'An expired in-memory task must not loop forever');
ideaState.id = 'stop-lost'; ideaState.cancelling = true;
handleIdeaRequestFailure(missing, 2, 'stop-lost', 'cancel');
assert.equal(ideaState.cancelling, false);
assert.equal(scheduled, 0);
ideaState.id = 'network'; ideaState.loading = true;
for (let attempt = 0; attempt < 3; attempt++) handleIdeaRequestFailure(Object.assign(new Error('服务错误'), {status: 503}), 2, 'network');
assert.equal(scheduled, 2, 'Transient failures get a bounded retry budget');
assert.equal(ideaState.loading, false);
assert.equal(ideaState.remoteUncertain, true, 'Unconfirmed remote work stays stoppable before another model request');
''')


def test_api_errors_keep_http_status_for_optimizer_recovery():
    functions = frontend_function('api')
    run_node(r'''
const assert = require('node:assert/strict');
const string = value => value == null ? '' : String(value);
const fetch = async () => ({status: 404, ok: false, json: async () => ({detail: '任务不存在'})});
''' + functions + r'''
(async () => { await assert.rejects(() => api('/missing'), error => error.status === 404 && error.message === '任务不存在'); })().catch(error => { console.error(error); process.exitCode = 1; });
''')


def test_preview_keywords_follow_bilingual_unique_length_contract():
    functions = frontend_function('validateIdeaPlan')
    run_node(r'''
const assert = require('node:assert/strict');
const base = {optimized_text: '暖色海报，突出大字排版', keywords: ['暖色海报', 'warm poster'], sources: ['pinterest'], focus: ['layout'], must_have: '', exclude: ''};
''' + functions + r'''
assert.equal(validateIdeaPlan(base), '');
assert.match(validateIdeaPlan({...base, keywords: ['海报', 'a'.repeat(121)]}), /1–120/);
assert.match(validateIdeaPlan({...base, keywords: ['海报', '   ']}), /1–120/);
assert.match(validateIdeaPlan({...base, keywords: ['海报', 'Poster', 'poster']}), /重复/);
assert.match(validateIdeaPlan({...base, keywords: ['海报', ' Poster ', 'poster']}), /重复/);
assert.match(validateIdeaPlan({...base, keywords: ['poster', 'layout']}), /中文/);
assert.match(validateIdeaPlan({...base, keywords: ['海报', '排版']}), /英文/);
assert.equal(validateIdeaPlan({...base, keywords: ['海报', 'a'.repeat(120)]}), '');
assert.equal(validateIdeaPlan({...base, keywords: ['海报 poster', '123']}), '', 'Match the engine requirement: Chinese and English must occur somewhere in the keyword list');
''')


def test_refinement_uses_edited_preview_conditions_without_applying_them():
    functions = '\n'.join(frontend_function(name) for name in ('ideaResponseCurrent', 'validateIdeaPlan', 'runIdeaOptimization'))
    run_node(r'''
const assert = require('node:assert/strict');
const fields = {brief: {value: '当前补充的想法'}, 'idea-instruction': {value: '继续强化文字'}, 'idea-mode': {value: 'api'}, keywords: {value: '旧海报,old poster'}};
const $ = id => fields[id];
const string = value => value == null ? '' : String(value);
const state = {aiApiAvailable: true};
const ideaState = {sequence: 0, id: '', loading: false, cancelling: false, result: {optimized_text: '上次模型方案'}};
const preview = {optimized_text: '手工编辑后的预览', keywords: ['字体海报', 'typography poster'], sources: ['huaban'], must_have: '只要大字排版', exclude: '不含摄影', focus: ['typography'], explanation: '用户确认后的方向', assumptions: []};
const mainPrecision = {must_have: '原表单暖色调', exclude: '原表单排除3D', focus: ['color']};
const mainSources = ['pinterest'];
const originalFields = JSON.stringify(fields);
const ideaPreviewPlan = () => preview;
const precisionInput = () => mainPrecision;
const selectedSources = () => mainSources;
const splitKeywords = () => ['旧海报', 'old poster'];
const sourceUrls = () => ['https://www.behance.net/artist'];
const ideaDraftFingerprint = () => originalFields;
const renderIdeaOptimizer = () => {};
const consumeIdeaResponse = () => {};
const requests = [];
const api = async (url, options) => { requests.push({url, payload: JSON.parse(options.body)}); return {id: 'request-' + requests.length, status: 'failed', error: 'mock'}; };
''' + functions + r'''
(async () => {
  await runIdeaOptimization();
  const next = requests[0].payload;
  assert.deepEqual(next.sources, ['huaban'], 'Manual preview platform choices must define allowed refinement sources');
  assert.deepEqual(next.keywords, preview.keywords);
  assert.equal(next.must_have, preview.must_have);
  assert.equal(next.exclude, preview.exclude);
  assert.deepEqual(next.focus, preview.focus);
  assert.deepEqual(next.previous_plan, preview);
  assert.equal(next.text, '当前补充的想法');
  assert.deepEqual(next.source_urls, ['https://www.behance.net/artist']);
  assert.equal(JSON.stringify(fields), originalFields, 'Refinement must leave the main draft unchanged before Apply');
  assert.deepEqual(mainSources, ['pinterest']);
  assert.equal(mainPrecision.must_have, '原表单暖色调');
  ideaState.result = null; ideaState.loading = false;
  await runIdeaOptimization();
  const initial = requests[1].payload;
  assert.deepEqual(initial.sources, mainSources);
  assert.deepEqual(initial.keywords, ['旧海报', 'old poster']);
  assert.equal(initial.must_have, mainPrecision.must_have);
  assert.deepEqual(initial.focus, ['color']);
  assert.equal('previous_plan' in initial, false);
})().catch(error => { console.error(error); process.exitCode = 1; });
''')
