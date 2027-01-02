// Standalone Node regression for the validation panel. No WebGL or external network.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
const src = readFileSync(new URL('../src/openphe/web/static/app.js', import.meta.url), 'utf8');
const panel = src.slice(src.indexOf('async function loadValidation('), src.indexOf('async function runSweep('));
const els = new Map();
function $(id) {
  if (!els.has(id)) els.set(id, {querySelectorAll: () => []});
  return els.get(id);
}
const state = {validationSeq: 0, valCategory: 'all'};
const pending = [];
const api = () => new Promise(resolve => pending.push(resolve));
const load = runInNewContext(panel + '\nloadValidation', {
  $, state, api, escapeHtml: String, drawParityChart: () => {},
});
$('s-backend').value = 'auto';
const first = load();
$('s-backend').value = 'coolprop';
const second = load();
const stat = {n_points: 0, mape_pct: null, bias_pct: null, within_20_pct: null,
  within_30_pct: null, status_badge: '未验证', validated_fluids: '-', dataset_sources: '-'};
pending[1]({backend: 'coolprop', stats: [stat]});
await second;
pending[0]({backend: 'auto', stats: []});
await first;
assert.equal(state.validation.backend, 'coolprop');
assert.match($('val-tbody').innerHTML, /未验证/);
assert.doesNotMatch($('val-tbody').innerHTML, /badge-ok|0\.0%|null%/);
await load();
assert.equal(pending.length, 2);
$('s-backend').value = 'auto';
const third = load();
pending[2]({backend: 'auto', stats: [{...stat, n_points: 1, mape_pct: 0,
  bias_pct: 0, within_20_pct: 100, within_30_pct: 100, status_badge: '用户数据'}]});
await third;
assert.match($('val-tbody').innerHTML, /0\.0%/);
assert.match($('val-tbody').innerHTML, /100%/);
