"""Small browser-independent checks for the precision controls' import boundaries."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def frontend_function(name):
    source = (ROOT / 'static' / 'app.js').read_text()
    match = re.search(rf'^  function {name}\([^\n]*\).*?(?=^  (?:async )?function |\Z)', source, re.M | re.S)
    assert match, name
    return match.group(0)


def test_precision_ui_model_guards_and_import_selection():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for frontend contract checks')
    functions = '\n'.join(frontend_function(name) for name in (
        'precisionInput', 'reviewStatus', 'visualReviewItems', 'canImportVisualResult', 'feedbackComplete',
    ))
    script = r'''
const assert = require('node:assert/strict');
const fields = {
  'precision-enabled': {checked: true}, 'ai-mode': {value: 'api'},
  'visual-target-external': {checked: true}, 'precision-must-have': {value: ' 大字海报 '},
  'precision-exclude': {value: ' 摄影 '}, 'precision-min-score': {value: '70'},
  'precision-max-author': {value: '4'}, 'precision-max-project': {value: '2'},
};
const $ = id => fields[id];
const document = {querySelectorAll: () => [{value: 'layout'}, {value: 'color'}]};
const collectionSearch = () => false;
const string = value => value == null ? '' : String(value);
const list = value => Array.isArray(value) ? value : [];
const visualSearchState = {id: 'search', loading: false, data: {status: 'complete',
  external_results: [{id: 'approved', selection_status: 'accepted'}, {id: 'unexpected', selection_status: 'rejected'}],
  review_results: [{id: 'waiting', selection_status: 'pending'}, {id: 'excluded', selection_status: 'rejected'}, {id: 'unknown'}],
}};
const visualItems = () => visualSearchState.data.external_results;
''' + functions + r'''
assert.equal(precisionInput().enabled, true);
assert.deepEqual(precisionInput().focus, ['layout', 'color']);
assert.equal(precisionInput().must_have, '大字海报');
assert.equal(precisionInput().min_score, 70);
assert.equal(precisionInput().candidate_multiplier, 2);
fields['ai-mode'].value = 'none';
assert.equal(precisionInput().enabled, false, 'No-model collection cannot claim model review');
fields['ai-mode'].value = 'api';
fields['visual-target-external'].checked = false;
assert.equal(precisionInput().enabled, false, 'Eagle-only search cannot claim model review');
assert.deepEqual(visualReviewItems('accepted').map(item => item.id), ['approved']);
assert.deepEqual(visualReviewItems('pending').map(item => item.id), ['waiting', 'unknown']);
assert.deepEqual(visualReviewItems('rejected').map(item => item.id), ['unexpected', 'excluded']);
assert.equal(canImportVisualResult({id: 'approved', selection_status: 'accepted'}), true);
assert.equal(canImportVisualResult({id: 'unexpected', selection_status: 'rejected'}), false);
assert.equal(canImportVisualResult({id: 'waiting', selection_status: 'pending'}), false);
assert.equal(feedbackComplete(), true);
visualSearchState.loading = true;
assert.equal(feedbackComplete(), false);
visualSearchState.loading = false;
visualSearchState.data.status = 'searching';
assert.equal(feedbackComplete(), false);
'''
    result = subprocess.run([node, '-e', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
