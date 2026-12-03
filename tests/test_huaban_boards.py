"""Board scope, pagination, provenance and the user's @ URL input."""
import contextlib
import json
import io
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

import app
import collectors
import huaban_browser as hb
import source_discovery as discovery


BOARD = 'https://huaban.com/boards/97628846'


def page(*ids, board_id=97628846):
    return {'board': {'board_id': board_id, 'title': '排版参考',
                      'user': {'username': '收藏者'}},
            'pins': [{'pin_id': pin_id, 'board_id': board_id,
                      'raw_text': f'参考 {pin_id}', 'user': {'username': '收藏者'},
                      'file': {'url': f'https://gd-hbimg-edge.huabanimg.com/{pin_id}.png',
                               'type': 'image/png', 'width': 480, 'height': 360}}
                     for pin_id in ids]}


@pytest.mark.parametrize('value', [BOARD, BOARD + '/', '@ ' + BOARD,
                                 'https://www.huaban.com/boards/97628846/?tracking=1'])
def test_board_link_normalizes_and_is_accepted_by_requests(value):
    link = discovery.parse_source_link(value)
    assert link is not None
    assert (link.source, link.kind, link.url) == ('huaban', 'board', BOARD)
    body = app.VisualSearchRequest(source_urls=[value], targets=['external'], sources=['huaban'])
    assert body.source_urls == [BOARD]
    assert app.NewJob(brief='画板参考', sources=['huaban'], source_urls=[value]).source_urls == [BOARD]


@pytest.mark.parametrize('value', ['https://huaban.com.evil.test/boards/97628846',
    'https://huaban.com/boards/97628846/pins', 'https://huaban.com/boards/nope',
    'https://huaban.com/boards/97628846/../123', 'https://u:p@huaban.com/boards/97628846',
    'https://huaban.com/pins/123', 'https://huaban.com/user/123'])
def test_board_support_does_not_accept_other_huaban_paths(value):
    assert discovery.parse_source_link(value) is None


def test_inline_board_mention_becomes_direct_external_collection():
    body = app.VisualSearchRequest(text='@ ' + BOARD)
    assert body.text == '' and body.source_urls == [BOARD]
    assert body.sources == ['huaban'] and body.targets == ['external']
    job = app.NewJob(brief='@ ' + BOARD, eagle_import=False)
    assert job.source_urls == [BOARD] and job.sources == ['huaban']
    assert job.brief == '花瓣画板参考'
    assert job.ai_mode == 'none' and body.ai_mode == 'none'
    described = app.VisualSearchRequest(text='红色排版 @ ' + BOARD, targets=['external'], sources=['huaban'])
    assert described.text == '红色排版' and described.source_urls == [BOARD]


def test_inline_board_keeps_explicit_other_links_and_model_preferences():
    pin = 'https://www.pinterest.com/pin/123/'
    body = app.VisualSearchRequest(text='@ ' + BOARD, sources=['pinterest'], source_urls=[pin],
                                  targets=['external'], ai_mode='api')
    assert body.source_urls == [pin, BOARD] and body.sources == ['pinterest', 'huaban']
    assert body.ai_mode == 'api'


def test_inline_board_keeps_local_image_search_scope():
    body = app.VisualSearchRequest(text='@ ' + BOARD, image_id='a' * 32, targets=['eagle', 'external'])
    assert body.targets == ['eagle', 'external'] and body.ai_mode == 'api'


def test_invalid_inline_huaban_link_never_becomes_keyword_search():
    from pydantic import ValidationError
    with pytest.raises(ValidationError, match='花瓣.*画板'):
        app.VisualSearchRequest(text='@ https://huaban.com/boards/nope')


@pytest.mark.parametrize('fields', [{'source_urls': None}, {'sources': None}, {'targets': None}])
def test_malformed_inline_request_is_validation_error(fields):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        app.VisualSearchRequest(text='@ ' + BOARD, **fields)


def test_board_collection_downloads_and_keeps_provenance(monkeypatch, tmp_path):
    from PIL import Image
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setenv('HUABAN_BROWSER_CDP_PORT', '9335')
    monkeypatch.setenv('HUABAN_BROWSER_CONFIG_DIR', str(tmp_path))
    def pages(self, board_id, **kwargs):
        yield page(100, 99)
    def download(self, url, **kwargs):
        raw = io.BytesIO()
        Image.new('RGB', (480, 360), 'red' if '/100.' in url else 'blue').save(raw, format='PNG')
        return hb.BrowserImage(raw.getvalue(), 'image/png', url)
    monkeypatch.setattr(hb.HuabanBrowserBridge, 'iter_board_pages', pages)
    monkeypatch.setattr(hb.HuabanBrowserBridge, 'download', download)
    request = app.NewJob(brief='@ ' + BOARD, ai_mode='none', limit=2, eagle_import=False)
    result = app.execute_job(app.make_job(request)['id'], request)
    assert result['status'] == 'complete' and len(result['items']) == 2
    assert result['ai_request_count'] == 0 and result['eagle']['status'] == 'disabled'
    for item in result['items']:
        assert item['seed_url'] == BOARD and item['curator'] == '收藏者' and item['author'] == ''
        assert Path(item['local_path']).is_file()


def test_board_collector_preserves_scope_and_curator_without_keyword_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv('HUABAN_BROWSER_CDP_PORT', '9335')
    monkeypatch.setattr(collectors, '_search_huaban', lambda *a: pytest.fail('keyword fallback'))
    monkeypatch.setattr(discovery, 'collect_seeds', lambda *a: pytest.fail('anonymous extractor fallback'))
    def pages(self, board_id, **kwargs):
        assert board_id == '97628846' and kwargs['limit'] == 3
        yield page(100, 99)
        yield page(99, 98)
    monkeypatch.setattr(hb.HuabanBrowserBridge, 'iter_board_pages', pages, raising=False)
    result = collectors.search_source('huaban', ['unrelated query'], 3,
        {'source_urls': [BOARD], 'huaban_browser_config_dir': str(tmp_path)})
    assert [item.source_url for item in result] == [f'https://huaban.com/pins/{n}/' for n in (100, 99, 98)]
    assert all(item.seed_url == BOARD and item.curator == '收藏者' and item.author == '' for item in result)


def test_board_collector_keeps_partial_results_and_stops_after_refusal(monkeypatch, tmp_path):
    monkeypatch.setenv('HUABAN_BROWSER_CDP_PORT', '9335')
    def pages(self, board_id, **kwargs):
        yield page(100)
        raise hb.HuabanBrowserError('private page error', code='rate_limited', http_status=429)
    monkeypatch.setattr(hb.HuabanBrowserBridge, 'iter_board_pages', pages, raising=False)
    warnings = []
    result = collectors.search_source('huaban', [], 3,
        {'source_urls': [BOARD], 'warnings': warnings, 'huaban_browser_config_dir': str(tmp_path)})
    assert len(result) == 1 and result[0].seed_url == BOARD
    assert '429' in ' '.join(warnings) and 'private page error' not in ' '.join(warnings)


def test_collector_continues_past_signed_duplicates_on_current_huaban_cdn(monkeypatch, tmp_path):
    monkeypatch.setenv('HUABAN_BROWSER_CDP_PORT', '9335')
    def pages(self, board_id, **kwargs):
        first = page(100, 99)
        first['pins'][0]['file']['url'] = 'https://gd-hbimg-edge.huabanimg.com/shared.png?auth_key=a'
        first['pins'][1]['file']['url'] = 'https://gd-hbimg-edge.huabanimg.com/shared.png?auth_key=b'
        yield first
        yield page(98)
    monkeypatch.setattr(hb.HuabanBrowserBridge, 'iter_board_pages', pages)
    result = collectors.search_source('huaban', [], 2, {'source_urls': [BOARD], 'huaban_browser_config_dir': str(tmp_path)})
    assert [item.source_url for item in result] == ['https://huaban.com/pins/100/', 'https://huaban.com/pins/98/']


def test_board_requires_browser_and_never_attempts_public_download(monkeypatch):
    monkeypatch.delenv('HUABAN_BROWSER_CDP_PORT', raising=False)
    with pytest.raises(collectors.SourceError, match='专用浏览器'):
        collectors.search_source('huaban', ['ignored'], 2, {'source_urls': [BOARD]})


def test_missing_first_board_does_not_skip_valid_second_board(monkeypatch, tmp_path):
    monkeypatch.setenv('HUABAN_BROWSER_CDP_PORT', '9335')
    def pages(self, board_id, **kwargs):
        if board_id == '1':
            raise hb.HuabanBrowserError('private', code='http_error', http_status=404)
        yield page(100)
    monkeypatch.setattr(hb.HuabanBrowserBridge, 'iter_board_pages', pages)
    warnings = []
    result = collectors.search_source('huaban', [], 2, {'source_urls': ['https://huaban.com/boards/1', BOARD],
        'warnings': warnings, 'huaban_browser_config_dir': str(tmp_path)})
    assert len(result) == 1 and result[0].seed_url == BOARD
    assert '404' in ' '.join(warnings)


def fake_board_transport(monkeypatch, tmp_path, values):
    bridge = hb.HuabanBrowserBridge(config_dir=tmp_path)
    expressions, closed = [], []
    @contextlib.contextmanager
    def tab(deadline):
        try:
            yield {'id': 'hidden-test'}
        finally:
            closed.append(True)
    def cdp(tab, expression, deadline):
        expressions.append(expression)
        value = next(values)
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(bridge, '_tab', tab)
    monkeypatch.setattr(bridge, '_cdp', cdp)
    return bridge, expressions, closed


def test_browser_paginates_by_last_pin_and_closes_hidden_page(monkeypatch, tmp_path):
    bridge, expressions, closed = fake_board_transport(monkeypatch, tmp_path, iter([page(100, 99), page(98)]))
    result = list(bridge.iter_board_pages('97628846', limit=3))
    assert [p['pin_id'] for body in result for p in body['pins']] == [100, 99, 98]
    assert closed == [True]
    # Execute emitted JS: verifies the actual requests, rather than source text.
    node = shutil.which('node')
    if node:
        script = '''let urls=[];global.fetch=async(u)=>{urls.push(u);return {ok:true,text:async()=>'{"pins":[]}'}};
        (async()=>{for(const expr of EXPRS)await eval(expr);process.stdout.write(JSON.stringify(urls))})()'''
        run = subprocess.run([node, '-e', script.replace('EXPRS', json.dumps(expressions))], text=True, capture_output=True, check=True)
        from urllib.parse import urlsplit, parse_qs
        urls = json.loads(run.stdout)
        assert all(urlsplit(url).path == '/v3/boards/97628846/pins' for url in urls)
        assert parse_qs(urlsplit(urls[0]).query)['sort'] == ['seq']
        assert parse_qs(urlsplit(urls[1]).query)['max'] == ['99']


def test_browser_stops_on_repeated_cursor(monkeypatch, tmp_path):
    bridge, expressions, closed = fake_board_transport(monkeypatch, tmp_path, iter([page(100), page(100)]))
    result = list(bridge.iter_board_pages('97628846', limit=10))
    assert len(result) == 1 and len(expressions) == 2 and closed == [True]


def test_browser_image_limit_does_not_count_videos_or_duplicate_assets(monkeypatch, tmp_path):
    first = page(100, 99)
    first['pins'][0]['file']['type'] = 'video/mp4'
    second = page(98)
    second['pins'][0]['file']['url'] = first['pins'][1]['file']['url'] + '?auth_key=new'
    bridge, expressions, closed = fake_board_transport(monkeypatch, tmp_path, iter([first, second, page(97)]))
    pages = list(bridge.iter_board_pages('97628846', limit=2))
    assert len(pages) == 3 and closed == [True]


@pytest.mark.parametrize('response', [page(1, board_id=123), {'pins': 'bad'}, {'unexpected': []}])
def test_browser_rejects_malformed_or_wrong_board_response(monkeypatch, tmp_path, response):
    bridge, expressions, closed = fake_board_transport(monkeypatch, tmp_path, iter([response]))
    with pytest.raises(hb.HuabanBrowserError, match='board'):
        list(bridge.iter_board_pages('97628846', limit=2))
    assert closed == [True]


def test_browser_cancellation_closes_page(monkeypatch, tmp_path):
    bridge, expressions, closed = fake_board_transport(monkeypatch, tmp_path, iter([page(100), page(99)]))
    cancelled = False
    pages = bridge.iter_board_pages('97628846', limit=2, cancel=lambda: cancelled)
    assert next(pages)['pins'][0]['pin_id'] == 100
    cancelled = True
    with pytest.raises(hb.HuabanBrowserError) as error:
        next(pages)
    assert error.value.code == 'cancelled' and closed == [True] and len(expressions) == 1


def test_frontend_at_board_input_selects_huaban_and_keeps_description():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node required')
    source = (Path(__file__).resolve().parents[1] / 'static/app.js').read_text()
    functions = []
    for name in ['normalizeSourceUrl', 'classifySourceUrl', 'sourceDraft', 'sourceUrls', 'syncLinkedSources']:
        match = re.search(rf'^  function {name}\([^\n]*\).*?(?=^  (?:async )?function |\Z)', source, re.M | re.S)
        assert match, name
        functions.append(match.group())
    script = r'''
const assert=require('node:assert/strict');const string=v=>v==null?'':String(v);
const fields={'brief':{value:'@ https://huaban.com/boards/97628846'},'source-urls':{value:''},'visual-target-external':{checked:false},'visual-target-eagle':{checked:true},'ai-mode':{value:'api'},'precision-enabled':{checked:true}};
const $=id=>fields[id];const visualSearchState={mode:'text'};
const inputs=[{value:'pinterest',checked:true},{value:'huaban',checked:false}];
const document={querySelector:s=>inputs.find(i=>s.includes(`value="${i.value}"`)),querySelectorAll:()=>inputs};
const renderSourceLinkHelp=()=>{};const renderSearchForm=()=>{};
''' + '\n'.join(functions) + r'''
assert.deepEqual(sourceUrls(),['https://huaban.com/boards/97628846']);
assert.equal(sourceDraft().text,'');syncLinkedSources();
assert.equal(inputs[1].checked,true);assert.equal(inputs[0].checked,false);
assert.equal(fields['visual-target-external'].checked,true);assert.equal(fields['visual-target-eagle'].checked,false);
assert.equal(fields['ai-mode'].value,'none');
fields['ai-mode'].value='api';fields['precision-enabled'].checked=true;inputs[0].checked=true;
syncLinkedSources();
assert.equal(fields['ai-mode'].value,'api');assert.equal(fields['precision-enabled'].checked,true);
assert.equal(inputs[0].checked,true);
fields.brief.value='红色排版 @ https://huaban.com/boards/97628846';
assert.equal(sourceDraft().text,'红色排版');
fields['source-urls'].value='@ https://huaban.com/boards/97628846/';
assert.equal(classifySourceUrl(fields['source-urls'].value),'huaban');
assert.equal(classifySourceUrl('https://huaban.com.evil.test/boards/97628846'),'');
fields.brief.value='@ https://huaban.com/boards/nope';fields['source-urls'].value='';
assert.deepEqual(sourceUrls(),['https://huaban.com/boards/nope']);
assert.equal(sourceDraft().text,'');
'''
    result = subprocess.run([node, '-e', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_feedback_retry_accepts_multiple_inline_board_links():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node required')
    source = (Path(__file__).resolve().parents[1] / 'static/app.js').read_text()
    functions = []
    for name in ['normalizeSourceUrl', 'classifySourceUrl', 'sourceDraft', 'sourceUrls', 'batchCountInput',
                 'visualResponseCurrent', 'consumeVisualResponse', 'retryVisualExternal']:
        match = re.search(rf'^  (?:async )?function {name}\([^\n]*\).*?(?=^  (?:async )?function |\Z)', source, re.M | re.S)
        assert match, name
        functions.append(match.group())
    script = r'''
const assert=require('node:assert/strict');const string=v=>v==null?'':String(v);
const fields={'brief':{value:Array.from({length:6},(_,i)=>`@ https://huaban.com/boards/${97628846+i}`).join('\n')},'source-urls':{value:''},'visual-keywords':{value:''},'ai-mode':{value:'none'},'batch-count':{value:'1'}};
const $=id=>fields[id];const state={view:'visual'};const visualSearchState={id:'search',mode:'text',images:[],loading:false,feedbackPending:new Set(),feedbackDrafts:new Map(),favoriteOverrides:new Map(),selected:new Set(),sequence:0};
const splitKeywords=()=>[];const syncLinkedSources=()=>{};const selectedSources=()=>['huaban'];
const sourceInput=()=>({source_urls:sourceUrls()});const precisionInput=()=>({enabled:false});
const visualResponseData=x=>x;const renderVisualView=()=>{};const scheduleVisualPoll=()=>{};
const renderSearchForm=()=>{};const activeStatuses=new Set(['queued','planning','searching','downloading','classifying','syncing']);
const toast=formError=x=>{throw new Error(x)};
let sent;const api=async(url,options)=>{sent=JSON.parse(options.body);return {status:'complete'}};
''' + '\n'.join(functions) + r'''
(async()=>{await retryVisualExternal();assert.ok(sent);assert.equal(sent.text,'');assert.equal(sent.source_urls.length,6);assert.equal(visualSearchState.error,'')})().catch(e=>{console.error(e);process.exit(1)});
'''
    result = subprocess.run([node, '-e', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
