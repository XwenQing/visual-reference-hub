"""Execute the browser's batch payload and cancellation contracts without network IO."""
from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def frontend_functions(*names):
    source = (ROOT / 'static' / 'app.js').read_text()
    result = []
    for name in names:
        match = re.search(rf'^  (?:async )?function {name}\([^\n]*\).*?(?=^  (?:async )?function |\Z)', source, re.M | re.S)
        assert match, f'Missing frontend behavior: {name}'
        body = match.group(0)
        closing = re.search(r'\n  }(?=\n|$)', body)
        result.append(body[:closing.end()] if closing else body)
    return '\n'.join(result)


def run_node(script):
    executable = shutil.which('node')
    if not executable:
        pytest.skip('Node is required for frontend contract checks')
    result = subprocess.run([executable, '-e', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


class Inputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if 'id' in values:
            self.fields[values['id']] = (tag, values)


def test_form_exposes_integer_batch_range_without_increasing_per_batch_limit():
    parser = Inputs()
    parser.feed((ROOT / 'static' / 'index.html').read_text())
    assert 'batch-count' in parser.fields, 'External searches need a batch count control'
    tag, field = parser.fields['batch-count']
    assert tag == 'input'
    assert {key: field.get(key) for key in ('type', 'min', 'max', 'step', 'value')} == {
        'type': 'number', 'min': '1', 'max': '10', 'step': '1', 'value': '1',
    }
    assert 'required' in field
    assert parser.fields['limit'][1]['max'] == '60'
    assert parser.fields['visual-stop-button'][1]['type'] == 'button'


def test_batch_controls_validate_external_count_and_preserve_local_only_draft():
    functions = frontend_functions('batchCountInput', 'renderBatchControls')
    run_node(r'''
const assert = require('node:assert/strict');
const fields = {'batch-count': {value: '3'}, 'limit': {value: '24'}, 'limit-label': {}, 'batch-count-help': {}, 'visual-target-external': {checked: true}};
const $ = id => fields[id];
let organize = false;
const collectionSearch = () => organize;
''' + functions + r'''
assert.equal(batchCountInput(), 3);
renderBatchControls();
assert.equal(fields['batch-count'].disabled, false);
assert.match(fields['batch-count-help'].textContent, /24/);
assert.match(fields['batch-count-help'].textContent, /72/);
for (const value of ['', '0', '11', '1.5', 'invalid']) {
  fields['batch-count'].value = value;
  assert.equal(batchCountInput(), null, 'External batches must be an integer in 1–10: ' + value);
}
fields['batch-count'].value = '7';
fields['visual-target-external'].checked = false;
renderBatchControls();
assert.equal(fields['batch-count'].disabled, true);
assert.equal(batchCountInput(), 1, 'Eagle-only search is always a single local recall');
assert.equal(fields['batch-count'].value, '7', 'Changing the target must preserve the user draft');
organize = true;
renderBatchControls();
assert.equal(fields['batch-count'].disabled, false);
assert.equal(batchCountInput(), 7, 'Collection search uses the same external batch setting');
''')


SEARCH_FIXTURE = r'''
const assert = require('node:assert/strict');
const fields = {
  brief: {value: '海报参考'}, keywords: {value: '海报,poster'}, 'visual-keywords': {value: '海报,poster'},
  'ai-mode': {value: 'none'}, limit: {value: '24'}, 'batch-count': {value: '3'},
  'visual-target-external': {checked: true}, 'eagle-target-select': {value: '__new__'},
  'eagle-folder-name': {value: '海报'}, 'eagle-subfolder-select': {value: ''},
  'pinterest-cookies': {value: ''}, 'eagle-import': {checked: false}, 'form-error': {},
  'connection-error': {}, 'visual-results': {}, 'detail-dialog': {close() {}}, 'library-title': {scrollIntoView() {}},
};
const $ = id => fields[id];
const string = value => value == null ? '' : String(value);
const list = value => Array.isArray(value) ? value : [];
const activeStatuses = new Set(['queued', 'planning', 'searching', 'downloading', 'classifying', 'syncing']);
const state = {view: 'visual', loading: false, libraryKey: 'library', aiApiAvailable: true, collectionReadSeq: 0};
const visualSearchState = {id: '', sequence: 0, mode: 'text', images: [], data: null, loading: false,
  uploading: false, submitting: false, cancelRequested: false, cancelPending: false, cancelError: '',
  selected: new Set(), favoriteOverrides: new Map(), favoritePending: new Set(), feedbackPending: new Set(), feedbackDrafts: new Map(),
};
let organize = false;
const collectionSearch = () => organize;
const document = {querySelectorAll: () => fields['visual-target-external'].checked ? [{value: 'external'}] : [{value: 'eagle'}]};
const window = {matchMedia: () => ({matches: false})};
const sourceDraft = () => ({text: fields.brief.value});
const selectedSources = () => ['pinterest'];
const splitKeywords = value => value.split(',').filter(Boolean);
const sourceInput = () => ({source_urls: [], discover_following: false, max_following_authors: 3, pixiv_cookies: ''});
const sourceUrls = () => [];
const precisionInput = () => ({enabled: false});
const syncLinkedSources = () => {};
const renderVisualView = () => {};
const renderSearchForm = () => {};
const rememberVisualScope = () => {};
const rememberTarget = () => {};
const resetFilters = () => {};
const resetIdeaOptimizer = () => {};
const resetVisualImage = () => {};
const toastMessages = [];
const toast = message => toastMessages.push(message);
const formError = message => { visualSearchState.error = message; };
const setJob = job => { state.selectedJob = job; state.selectedId = job.id; };
const scheduled = new Map(); let nextTimer = 0;
const setTimeout = callback => { scheduled.set(++nextTimer, callback); return nextTimer; };
const clearTimeout = id => scheduled.delete(id);
'''

SEARCH_FUNCTIONS = (
    'batchCountInput', 'visualResponseCurrent', 'visualResponseData', 'consumeVisualResponse',
    'scheduleVisualPoll', 'cancelVisualRequest', 'cancelVisualSearch', 'runVisualSearch',
)


def test_visual_collection_and_retry_forward_batches_and_local_only_ignores_them():
    functions = frontend_functions(*SEARCH_FUNCTIONS, 'runCollectionSearch', 'retryVisualExternal')
    run_node(SEARCH_FIXTURE + r'''
const requests = [];
const api = async (url, options) => {
  requests.push({url, payload: JSON.parse(options.body)});
  return {id: url === '/api/jobs' ? 'job' : 'search', status: 'complete', query: {targets: ['external']}, external_results: []};
};
''' + functions + r'''
(async () => {
  await runVisualSearch();
  assert.equal(requests[0].payload.batch_count, 3);
  assert.equal(requests[0].payload.limit, 24);
  fields['visual-target-external'].checked = false;
  await runVisualSearch();
  assert.equal(requests[1].payload.batch_count, 1);
  assert.equal(fields['batch-count'].value, '3');
  fields['visual-target-external'].checked = true;
  organize = true;
  await runCollectionSearch({preventDefault() {}});
  assert.equal(requests[2].url, '/api/jobs');
  assert.equal(requests[2].payload.batch_count, 3);
  organize = false;
  fields['visual-keywords'].value = '海报,poster';
  await retryVisualExternal();
  assert.equal(requests[3].url, '/api/visual-searches/search/external');
  assert.equal(requests[3].payload.batch_count, 3);
})().catch(error => { console.error(error); process.exitCode = 1; });
''')


def test_invalid_batch_draft_never_starts_visual_collection_or_retry():
    functions = frontend_functions(*SEARCH_FUNCTIONS, 'runCollectionSearch', 'retryVisualExternal')
    run_node(SEARCH_FIXTURE + r'''
const api = async () => { throw new Error('Invalid batch count must not reach the server'); };
''' + functions + r'''
(async () => {
  for (const value of ['', '0', '11', '1.5']) {
    fields['batch-count'].value = value;
    await runVisualSearch();
    assert.match(visualSearchState.error, /1.*10/);
    organize = true;
    await runCollectionSearch({preventDefault() {}});
    assert.match(visualSearchState.error, /1.*10/);
    organize = false; visualSearchState.id = 'search';
    await retryVisualExternal();
    assert.match(visualSearchState.error, /1.*10/);
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
''')


def test_stop_before_creation_waits_for_backend_and_keeps_polling_with_saved_results():
    functions = frontend_functions(*SEARCH_FUNCTIONS)
    run_node(SEARCH_FIXTURE + r'''
let resolveCreation; const calls = [];
const running = {id: 'search', status: 'running', external_results: [{id: 'saved'}],
  external: {status: 'searching', batches: {current: 2, completed: 1, total: 3}, cancel_requested: true}, cancel_requested: true};
const api = (url, options) => {
  calls.push(url);
  if (url === '/api/visual-searches') return new Promise(resolve => { resolveCreation = resolve; });
  if (url.endsWith('/cancel')) return Promise.resolve(running);
  if (url === '/api/visual-searches/search') return Promise.resolve({...running, status: 'cancelled', cancel_requested: false, external: {...running.external, status: 'cancelled', cancel_requested: false}});
  throw new Error('Unexpected endpoint ' + url);
};
''' + functions + r'''
(async () => {
  const pending = runVisualSearch();
  await cancelVisualSearch();
  assert.equal(visualSearchState.loading, true, 'Creation still needs an id before cancellation can be confirmed');
  assert.equal(visualSearchState.cancelRequested, true);
  resolveCreation(running);
  await pending;
  assert.deepEqual(calls, ['/api/visual-searches', '/api/visual-searches/search/cancel']);
  assert.equal(visualSearchState.loading, true, 'A cancel-requested envelope is not a terminal acknowledgement');
  assert.equal(visualSearchState.data.external_results[0].id, 'saved');
  assert.ok(scheduled.size, 'Cancellation must keep polling until the backend confirms');
  await [...scheduled.values()].at(-1)();
  assert.equal(visualSearchState.loading, false);
  assert.equal(visualSearchState.cancelRequested, false);
  assert.equal(visualSearchState.data.status, 'cancelled');
  assert.equal(visualSearchState.data.external_results[0].id, 'saved');
})().catch(error => { console.error(error); process.exitCode = 1; });
''')


def test_clear_cancels_late_creation_and_ignores_old_poll_and_cancel_responses():
    functions = frontend_functions(*SEARCH_FUNCTIONS, 'clearVisualSearch')
    run_node(SEARCH_FIXTURE + r'''
let resolveCreation; let resolveCancel; const calls = [];
const api = (url, options) => {
  calls.push(url);
  if (url === '/api/visual-searches') return new Promise(resolve => { resolveCreation = resolve; });
  if (url.endsWith('/cancel')) return new Promise(resolve => { resolveCancel = resolve; });
  throw new Error('Unexpected endpoint ' + url);
};
''' + functions + r'''
(async () => {
  const pending = runVisualSearch();
  clearVisualSearch(false);
  fields.brief.value = '用户新输入';
  visualSearchState.id = 'new'; visualSearchState.data = {id: 'new', status: 'running', external_results: [{id: 'new-image'}]}; visualSearchState.loading = true;
  resolveCreation({id: 'old', status: 'running', external_results: [{id: 'old-image'}]});
  await pending;
  assert.equal(calls[1], '/api/visual-searches/old/cancel', 'A task returned after clearing must be stopped');
  resolveCancel({id: 'old', status: 'cancelled', external_results: []});
  await Promise.resolve();
  consumeVisualResponse({id: 'old', status: 'complete', external_results: [{id: 'old-image'}]}, 1, 'old');
  assert.equal(visualSearchState.id, 'new');
  assert.equal(visualSearchState.data.external_results[0].id, 'new-image');
  assert.equal(fields.brief.value, '用户新输入');
  assert.equal(fields['batch-count'].value, '3', 'Clearing search results must preserve quantity settings');
})().catch(error => { console.error(error); process.exitCode = 1; });
''')


def test_stop_while_retry_is_pending_waits_for_new_round_before_cancelling():
    functions = frontend_functions(*SEARCH_FUNCTIONS, 'retryVisualExternal')
    run_node(SEARCH_FIXTURE + r'''
visualSearchState.id = 'search';
visualSearchState.data = {id: 'search', status: 'complete', external_results: [{id: 'previous'}]};
let resolveRetry; const calls = [];
const api = (url, options) => {
  calls.push(url);
  if (url.endsWith('/external')) return new Promise(resolve => { resolveRetry = resolve; });
  if (url.endsWith('/cancel')) return Promise.resolve({id: 'search', status: 'cancelled', external_results: [{id: 'saved'}], external: {status: 'cancelled'}});
  throw new Error('Unexpected endpoint ' + url);
};
''' + functions + r'''
(async () => {
  const pending = retryVisualExternal();
  await cancelVisualSearch();
  assert.deepEqual(calls, ['/api/visual-searches/search/external'], 'Stopping the previous round must not race ahead of retry creation');
  assert.equal(visualSearchState.data.external_results[0].id, 'previous');
  resolveRetry({id: 'search', status: 'running', external_results: [{id: 'saved'}], external: {status: 'searching'}});
  await pending;
  assert.equal(calls[1], '/api/visual-searches/search/cancel');
  assert.equal(visualSearchState.data.status, 'cancelled');
  assert.equal(visualSearchState.data.external_results[0].id, 'saved');
})().catch(error => { console.error(error); process.exitCode = 1; });
''')


def test_unconfirmed_cancel_and_poll_errors_keep_results_and_allow_stop_retry():
    functions = frontend_functions(*SEARCH_FUNCTIONS)
    run_node(SEARCH_FIXTURE + r'''
visualSearchState.id = 'search'; visualSearchState.loading = true;
visualSearchState.data = {id: 'search', status: 'running', external_results: [{id: 'saved'}]};
let failedCancel = true;
const api = async url => {
  if (!url.endsWith('/cancel') || failedCancel) throw new Error('暂时不可连接');
  return {id: 'search', status: 'cancelled', external_results: [{id: 'saved'}], external: {status: 'cancelled'}};
};
''' + functions + r'''
(async () => {
  await cancelVisualSearch();
  assert.equal(visualSearchState.loading, true);
  assert.equal(visualSearchState.cancelRequested, true);
  assert.equal(visualSearchState.cancelPending, false);
  assert.match(visualSearchState.cancelError, /停止未确认/);
  assert.ok(scheduled.size);
  await [...scheduled.values()].at(-1)();
  assert.equal(visualSearchState.loading, true, 'Polling failure is not a cancellation acknowledgement');
  assert.ok(scheduled.size);
  assert.equal(visualSearchState.data.external_results[0].id, 'saved');
  failedCancel = false;
  await cancelVisualSearch();
  assert.equal(visualSearchState.loading, false);
  assert.equal(visualSearchState.data.status, 'cancelled');
  consumeVisualResponse({id: 'search', status: 'running', external_results: []}, visualSearchState.sequence, 'search');
  assert.equal(visualSearchState.data.status, 'cancelled', 'An old in-flight poll cannot reopen a stopped search');
  assert.equal(visualSearchState.data.external_results[0].id, 'saved');
})().catch(error => { console.error(error); process.exitCode = 1; });
''')


def test_progress_uses_cumulative_results_and_cancellation_confirmation_for_both_views():
    functions = frontend_functions('batchProgressText', 'visualSearchStatusText', 'renderVisualView', 'renderProgress')
    run_node(r'''
const assert = require('node:assert/strict');
const fields = new Map();
const $ = id => {
  if (!fields.has(id)) fields.set(id, {style: {}, classList: {toggle() {}}, setAttribute() {}, replaceChildren() {}, append() {}});
  return fields.get(id);
};
const string = value => value == null ? '' : String(value);
const list = value => Array.isArray(value) ? value : [];
const statusLabels = {searching: '搜索图片', cancelled: '已停止'};
const activeStatuses = new Set(['searching']);
const state = {view: 'visual', selectedJob: null, eagleLibrary: '', cancelJobId: '', jobCancelPending: false};
const visualSearchState = {loading: true, uploading: false, cancelRequested: false, error: '', data: {status: 'running',
  external: {status: 'searching', batches: {current: 2, completed: 1, total: 3}, progress: {message: '继续搜索'}}, precision: {enabled: true}}};
let accepted = [{id: 'a'}, {id: 'b'}]; let pending = [{id: 'c'}, {id: 'd'}, {id: 'e'}];
const visualItems = kind => kind === 'local' ? [] : accepted;
const visualReviewItems = status => status === 'accepted' ? accepted : (status === 'pending' ? pending : []);
const renderViewShell = () => {};
const renderSearchForm = () => {};
const renderVisualResults = () => {};
const activeJob = () => activeStatuses.has(state.selectedJob?.status);
const items = () => state.selectedJob?.items || [];
const jobPrecisionEnabled = () => !!state.selectedJob?.precision?.enabled;
const jobSelectionCounts = () => ({accepted: 2, pending: 3, rejected: 0});
''' + functions + r'''
renderVisualView();
assert.match($('visual-search-status').textContent, /第 2\/3 批/);
assert.match($('visual-search-status').textContent, /累计保存 5 张/);
assert.match($('visual-search-status').textContent, /匹配 2 张/);
accepted.push({id: 'f'});
renderVisualView();
assert.match($('visual-search-status').textContent, /累计保存 6 张/);
visualSearchState.cancelRequested = true;
renderVisualView();
assert.match($('visual-search-status').textContent, /正在停止/);
assert.doesNotMatch($('visual-search-status').textContent, /已停止/);
visualSearchState.loading = false; visualSearchState.cancelRequested = false; visualSearchState.data.status = 'cancelled';
renderVisualView();
assert.match($('visual-search-status').textContent, /已停止/);
state.view = 'job'; state.selectedJob = {id: 'job', status: 'searching', cancel_requested: true, batches: {current: 2, completed: 1, total: 3}, progress: {}, precision: {enabled: true}, items: [{}, {}, {}, {}, {}]};
renderProgress();
assert.match($('job-status').textContent, /正在停止/);
assert.match($('progress-message').textContent, /第 2\/3 批/);
assert.match($('progress-message').textContent, /累计保存 5 张/);
assert.equal($('cancel-button').disabled, true);
''')


def test_normal_stop_does_not_announce_success_until_job_is_cancelled():
    functions = frontend_functions('cancelSelectedJob')
    run_node(r'''
const assert = require('node:assert/strict');
const state = {selectedId: 'job', selectedJob: {id: 'job', status: 'searching'}, cancelJobId: '', jobCancelPending: false};
const activeJob = () => state.selectedJob.status === 'searching';
const $ = () => ({disabled: false});
const renderProgress = () => {};
const schedulePoll = () => {};
const jobUrl = (id, suffix) => '/api/jobs/' + id + suffix;
const messages = [];
const toast = message => messages.push(message);
const setJob = job => { state.selectedJob = job; };
const api = async () => ({id: 'job', status: 'searching', cancel_requested: true, items: [{id: 'saved'}]});
''' + functions + r'''
(async () => {
  await cancelSelectedJob();
  assert.equal(state.selectedJob.status, 'searching');
  assert.equal(state.selectedJob.items[0].id, 'saved');
  assert.equal(messages.some(message => message.startsWith('已停止')), false, 'Cancellation intent cannot be announced as backend completion');
})().catch(error => { console.error(error); process.exitCode = 1; });
''')
