import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
const src = readFileSync(new URL('../src/openphe/web/static/app.js', import.meta.url), 'utf8');
const els = new Map();
function $(id) {
  if (!els.has(id)) els.set(id, {value: '', checked: false});
  return els.get(id);
}
const state = {project: {plate:{}, assembly:{}, passes:{}, operating:{}, solver:{}}};
const read = runInNewContext(src.slice(src.indexOf('function numOr('),src.indexOf('function toast('))
    + src.slice(src.indexOf('function formToProject('),src.indexOf('function readSideFromForm('))
    + '\nformToProject', {$, structuredClone, state, readSideFromForm() {}});
$('p-delta').value = '0.4';
$('p-comp').value = '2.5';
assert.equal(read().plate.comp_pitch_mm, 2.5);
$('p-comp').value = '0.45';
assert.throws(read, /压紧板节距/);
assert.equal(state.project.plate.comp_pitch_mm, 2.5);
$('p-comp').value = '';
assert.equal(read().plate.comp_pitch_mm, 0);
