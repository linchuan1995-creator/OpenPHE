// The result panel must not substitute a legacy pooled score for missing data.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
const src = readFileSync(new URL('../src/openphe/web/static/app.js', import.meta.url), 'utf8');
const view = src.slice(src.indexOf('  const refs = res.reference_rows'), src.indexOf('  const rows = [', src.indexOf('  const refs = res.reference_rows')));
const ref = {side:'cold', label:'蒸发传热', corr:'Longo2015', summary:'N=0，无同工质同相态样本'};
const res = {reference_rows:[ref], validation_audit:{evap:{n:22, mape:18.06}}};
const output = runInNewContext(view + '\n[auditSide("hot"), auditSide("cold")]', {res});
assert.equal(output[0], '—');
assert.equal(output[1], '蒸发传热 Longo2015 · N=0，无同工质同相态样本');
