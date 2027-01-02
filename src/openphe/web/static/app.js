import { PHEViewer } from './viewer3d.js';
import {
  drawTempQualityChart,
  drawHtcFluxChart,
  drawPressureChart,
  drawResistanceChart,
  drawParityChart,
  drawSweepChart,
} from './charts.js';

const $ = (id) => document.getElementById(id);

const state = {
  meta: null,
  plates: [],
  project: null,
  derived: null,
  result: null,
  validation: null,
  validationSeq: 0,
  valCategory: 'all',
  selectedValStat: null,
  sizingCandidates: [],
  sweepRows: [],
  sweepVarLabel: '总板片数 N_total',
  hotSolKey: '',
  coldSolKey: '',
  hotBasis: 'wt%',
  coldBasis: 'wt%',
  solveSeq: 0,
  previewSeq: { h: 0, c: 0 },
};

let viewer = null;

function escapeHtml(val) {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function numOr(raw, fallback) {
  if (raw === null || raw === undefined || String(raw).trim() === '') return fallback;
  const v = Number(raw);
  return Number.isFinite(v) ? v : fallback;
}

function toast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove('show'), 2800);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

function populateSelect(el, pairs) {
  el.innerHTML = '';
  pairs.forEach(([val, text]) => {
    const opt = document.createElement('option');
    opt.value = val;
    opt.textContent = text;
    el.appendChild(opt);
  });
}

function findFluidMeta(fluidId) {
  if (!state.meta) return null;
  if (fluidId.toUpperCase().startsWith('INCOMP::')) {
    const body = fluidId.slice(8);
    const key = body.split('-')[0].toUpperCase();
    return state.meta.fluids.find((f) => f.is_solution && f.sol_key.toUpperCase() === key) || null;
  }
  return state.meta.fluids.find((f) => f.fluid_id === fluidId) || null;
}

function parseConcFromId(fluidId) {
  const m = fluidId.match(/-(\d+(?:\.\d+)?)%$/);
  return m ? parseFloat(m[1]) : null;
}

function updateTypeVisibility() {
  const isBrazed = $('a-type').value === 'brazed';
  $('wrap-braze').style.display = isBrazed ? '' : 'none';
  $('wrap-gasket').style.display = isBrazed ? 'none' : '';
  $('lbl-wedge').textContent = isBrazed ? '边部钎焊封边宽 (mm)' : '垫片密封槽宽 (mm)';
}

function updateSpecVisibility(side) {
  const spec = $(`${side}-spec`).value;
  $(`${side}-qin-wrap`).style.display = spec === 'PQ' ? '' : 'none';
}

function clearCalibrationProvenance() {
  if (state._programmaticFormFill) return;
  state.beforePlateCalibration = null;
  if (state.project && state.project.solver) {
    state.project.solver.calib_source_plate = '';
    state.project.solver.calib_base_snapshot = {};
  }
}

function projectToForm(proj) {
  state._programmaticFormFill = true;
  try {
    const p = proj.plate;
    const a = proj.assembly;
    const ps = proj.passes;
    const op = proj.operating;
    const sv = proj.solver;

    $('p-name').value = p.name || '';
    $('a-type').value = a.exchanger_type || 'brazed';
    $('p-Lp').value = p.L_p;
    $('p-Wp').value = p.W_p;
    $('p-Leff').value = p.L_eff_override > 0 ? p.L_eff_override : '';
    $('p-Weff').value = p.W_eff_override > 0 ? p.W_eff_override : '';
    $('p-h').value = p.b_press;
    $('p-pitch').value = p.pitch;
    $('p-beta').value = p.beta;
    $('p-delta').value = p.delta;
    $('p-Dport').value = p.D_port;
    $('p-comp').value = p.comp_pitch_mm || '';
    $('p-vol').value = p.channel_volume_ml || '';
    $('p-vol-c').value = p.channel_volume_cold_ml || '';
    $('p-kb').value = p.kb;
    $('p-wedge').value = p.w_edge;
    $('p-material').value = p.material;
    if ($('p-area-model')) {
      const am = (p.area_model === 'bphe_port_net') ? 'bphe_port_net' : 'core_rect';
      $('p-area-model').value = am;
      if ($('port-area-box')) $('port-area-box').style.display = am === 'bphe_port_net' ? '' : 'none';
    }
    if ($('p-port-eta')) $('p-port-eta').value = p.port_zone_eta ?? 0.80;
    if ($('p-port-collar')) $('p-port-collar').value = p.port_collar_mm ?? 5.0;

    $('p-asym').checked = !!p.asymmetric;
    $('asym-box').style.display = p.asymmetric ? '' : 'none';
    $('p-h-c').value = p.b_press_cold || '';
    $('p-pitch-c').value = p.pitch_cold || '';
    $('p-beta-c').value = p.beta_cold || '';
    $('p-kb-c').value = p.kb_cold || '';

    $('p-tmix').checked = !!p.thermal_mixing;
    $('tmix-box').style.display = p.thermal_mixing ? '' : 'none';
    $('p-betaH').value = p.beta_H || 65;
    $('p-betaL').value = p.beta_L || 30;
    $('p-fM').value = p.frac_M ?? 0;
    $('p-fH').value = p.frac_H ?? 0.5;

    $('a-ntotal').value = a.n_total;
    if (ps.flow_arrangement) { ps.arrangement = ps.flow_arrangement; delete ps.flow_arrangement; }
    if (a.nozzle_layout) { ps.nozzle_layout = a.nozzle_layout; delete a.nozzle_layout; }
    $('ps-arr').value = ps.arrangement || 'counter';
    $('ps-nh').value = ps.n_pass_hot || 1;
    $('ps-nc').value = ps.n_pass_cold || 1;
    $('a-nozzle').value = ps.nozzle_layout || 'U';
    $('a-orient').value = a.orientation || 'vertical';
    if ($('a-hdir')) $('a-hdir').value = a.hot_flow_dir || 'down';
    if ($('a-cdir')) {
      const arr = ps.arrangement || 'counter';
      const hDir = a.hot_flow_dir === 'up' ? 'up' : 'down';
      const defCold = (a.orientation !== 'horizontal')
        ? (arr === 'parallel' ? hDir : (hDir === 'down' ? 'up' : 'down'))
        : (a.cold_flow_dir || 'up');
      $('a-cdir').value = a.cold_flow_dir || defCold;
    }
    const bfRaw = String(a.braze_filler || 'Cu').trim();
    const bfUpper = bfRaw.toUpperCase();
    const bfCode = ['Cu', 'Ni', 'SS', 'Al'].includes(bfRaw) ? bfRaw
      : (bfUpper.includes('NI') || bfRaw.includes('镍')) ? 'Ni'
      : (bfUpper.includes('SS') || bfUpper.includes('STAINLESS') || bfRaw.includes('不锈钢')) ? 'SS'
      : (bfUpper.includes('AL') || bfRaw.includes('铝')) ? 'Al' : 'Cu';
    $('a-braze').value = bfCode;
    $('a-gasket').value = a.gasket_material || 'EPDM';
    $('a-pdes').value = a.P_design_MPa;
    $('a-tdes').value = a.T_design_C;
    updateTypeVisibility();

    $('op-mode').value = op.duty_mode || 'liquid_liquid';
    loadSideToForm('h', op.hot);
    loadSideToForm('c', op.cold);

    $('s-backend').value = sv.property_backend || 'auto';
    $('s-sph').value = sv.sp_corr_hot || 'Martin1996';
    $('s-spc').value = sv.sp_corr_cold || 'Martin1996';
    $('s-evap').value = sv.evap_corr || 'Amalfi2016';
    $('s-cond').value = sv.cond_corr || 'LongoCond2015';
    $('s-tpdp').value = sv.tp_dp_corr || 'MSH1986';
    $('s-nseg').value = sv.n_segments || 40;
    $('s-auto-mesh').checked = sv.auto_mesh_refine === true;
    $('s-tol').value = sv.tolerance || 1e-4;
    $('s-htscale').value = sv.calib_ht_scale ?? 1.0;
    $('s-dpscale').value = sv.calib_dp_scale ?? 1.0;
    $('s-htscale-hot').value = sv.calib_ht_scale_hot ?? 1.0;
    $('s-htscale-cold').value = sv.calib_ht_scale_cold ?? 1.0;
    $('s-dpscale-hot').value = sv.calib_dp_scale_hot ?? 1.0;
    $('s-dpscale-cold').value = sv.calib_dp_scale_cold ?? 1.0;
    $('s-wallvisc').checked = sv.enable_wall_viscosity !== false;
    $('s-evap-dryout-blend').checked = sv.evap_dryout_blend !== false;
    $('s-evap-dryout-onset').value = sv.evap_dryout_onset ?? 0.88;
    $('s-longo-area-basis').value = sv.longo_evap_area_basis || 'plate';
    $('s-longo-h0-mode').value = sv.longo_h0_mode || 'legacy';
    $('s-cC').value = sv.custom_C ?? 0.30;
    $('s-cm').value = sv.custom_m ?? 0.68;
    $('s-cn').value = sv.custom_n ?? 0.333;
    $('s-cK1').value = sv.custom_K1 ?? 1.20;
    $('s-cn1').value = sv.custom_n1 ?? -0.25;
  } finally {
    state._programmaticFormFill = false;
  }
}

function loadSideToForm(side, stream) {
  const fm = findFluidMeta(stream.fluid_id);
  const sel = $(`${side}-fluid`);
  if (fm) sel.value = fm.fluid_id;
  else sel.value = stream.fluid_id;

  const isSol = !!(fm && fm.is_solution);
  $(`${side}-conc-wrap`).style.display = isSol ? '' : 'none';
  if (side === 'h') { state.hotSolKey = isSol ? fm.sol_key : ''; state.hotBasis = 'wt%'; }
  else { state.coldSolKey = isSol ? fm.sol_key : ''; state.coldBasis = 'wt%'; }
  if (isSol) {
    const solMeta = state.meta?.solutions?.[fm.sol_key];
    const basisSel = $(`${side}-basis`);
    const volOpt = basisSel?.querySelector('option[value="vol%"]');
    if (volOpt) volOpt.disabled = solMeta ? !solMeta.supports_vol_pct : false;
    const basis = (solMeta && !solMeta.supports_vol_pct) ? 'wt%' : (stream.conc_basis || 'wt%');
    if (side === 'h') state.hotBasis = basis; else state.coldBasis = basis;
    const wt = basis === 'vol%' ? stream.concentration_pct : parseConcFromId(stream.fluid_id) ?? stream.concentration_pct ?? 35;
    $(`${side}-conc`).value = wt;
    basisSel.value = basis;
  }

  $(`${side}-flow`).value = stream.flow_value;
  $(`${side}-unit`).value = stream.flow_unit || 'm³/h';
  $(`${side}-Tin`).value = stream.T_in_C;
  $(`${side}-Pin`).value = stream.P_in_kPa;
  $(`${side}-spec`).value = stream.use_inlet_quality ? 'PQ' : 'TP';
  $(`${side}-qin`).value = stream.x_in ?? 0.2;
  $(`${side}-losses`).value = (stream.local_loss_k || []).join(",");
  $(`${side}-inventory`).value = stream.inventory_model || "homogeneous";
  $(`${side}-oil`).value = stream.oil_free ? 0 : (stream.oil_conc_pct ?? 0);
  $(`${side}-dpmax`).value = stream.dP_allow_kPa ?? 50;
  $(`${side}-foul`).value = ((stream.R_fouling ?? 0) * 1e5).toFixed(2);
  $(`${side}-dist`).value = stream.dP_distributor_kPa ?? 0;
  const locEl = $(`${side}-inlet-loc`);
  if (locEl) locEl.value = stream.inlet_state_location || 'nozzle';
  updateSpecVisibility(side);
  refreshFluidPreview(side);
}

function formToProject() {
  const proj = structuredClone(state.project);
  const p = proj.plate;
  const a = proj.assembly;
  const ps = proj.passes;
  const op = proj.operating;
  const sv = proj.solver;

  p.name = $('p-name').value.trim() || 'OpenPHE-Plate';
  p.L_p = parseFloat($('p-Lp').value) || 500;
  p.W_p = parseFloat($('p-Wp').value) || 200;
  const leffVal = parseFloat($('p-Leff').value);
  p.L_eff_override = (Number.isFinite(leffVal) && leffVal > 0) ? leffVal : 0.0;
  const weffVal = parseFloat($('p-Weff').value);
  p.W_eff_override = (Number.isFinite(weffVal) && weffVal > 0) ? weffVal : 0.0;
  p.b_press = parseFloat($('p-h').value) || 2.0;
  p.pitch = parseFloat($('p-pitch').value) || 8.0;
  p.beta = parseFloat($('p-beta').value) || 45;
  p.delta = parseFloat($('p-delta').value) || 0.4;
  p.D_port = parseFloat($('p-Dport').value) || 40;
  p.comp_pitch_mm = numOr($('p-comp').value, 0);
  if (p.comp_pitch_mm < 0 || (p.comp_pitch_mm > 0 && p.comp_pitch_mm < p.delta + 0.2 - 1e-9)) throw new Error('压紧板节距应留空、填 0 或至少比板厚大 0.2 mm');
  p.kb = parseFloat($('p-kb').value) || 1.0;
  p.w_edge = parseFloat($('p-wedge').value) || 4.0;
  p.material = $('p-material').value;
  if ($('p-area-model')) {
    p.area_model = $('p-area-model').value === 'bphe_port_net' ? 'bphe_port_net' : 'core_rect';
  }
  if ($('p-port-eta')) {
    const eta = Number($('p-port-eta').value);
    if (!Number.isFinite(eta) || eta < 0 || eta > 1) throw new Error('角孔周边参与系数 η_port 必须在 0 至 1 之间');
    p.port_zone_eta = eta;
  }
  if ($('p-port-collar')) {
    const col = Number($('p-port-collar').value);
    if (!Number.isFinite(col) || col < 0 || col > 30) throw new Error('角孔封边环宽必须在 0 至 30 mm 之间');
    p.port_collar_mm = col;
  }

  p.asymmetric = $('p-asym').checked;
  function volume(id) {
    const el = $(id);
    const v = Number(el.value);
    if (el.validity?.badInput || !Number.isFinite(v) || v < 0 || v > 1e6) throw new Error('单流道净容积应为 0 至 1000000 mL');
    return v;
  }
  p.channel_volume_ml = volume('p-vol');
  p.channel_volume_cold_ml = p.asymmetric ? volume('p-vol-c') : 0;
  if (p.channel_volume_ml && p.comp_pitch_mm) throw new Error('同侧压紧板节距与单流道净容积不能同时指定');
  p.b_press_cold = numOr($('p-h-c').value, 0);
  p.pitch_cold = numOr($('p-pitch-c').value, 0);
  p.beta_cold = numOr($('p-beta-c').value, 0);
  p.kb_cold = numOr($('p-kb-c').value, 0);

  p.thermal_mixing = $('p-tmix').checked;
  p.beta_H = numOr($('p-betaH').value, 65);
  p.beta_L = numOr($('p-betaL').value, 30);
  p.frac_H = Math.max(0, Math.min(1, numOr($('p-fH').value, 0.5)));
  p.frac_M = numOr($('p-fM').value, 0);
  if (p.thermal_mixing && (p.frac_M < 0 || p.frac_M + p.frac_H > 1+1e-9)) throw new Error('H、M 比例之和须 ≤ 1');
  p.frac_L = Math.max(0, 1 - p.frac_H - p.frac_M);

  a.exchanger_type = $('a-type').value;
  a.n_total = Math.max(4, parseInt($('a-ntotal').value, 10) || 40);
  ps.nozzle_layout = $('a-nozzle').value;
  a.orientation = $('a-orient').value;
  if ($('a-hdir')) a.hot_flow_dir = $('a-hdir').value || 'down';
  if ($('a-cdir')) a.cold_flow_dir = $('a-cdir').value || 'up';
  a.braze_filler = $('a-braze').value || 'Cu';
  a.gasket_material = $('a-gasket').value;
  a.P_design_MPa = numOr($('a-pdes').value, 3.0);
  a.T_design_C = numOr($('a-tdes').value, 150);

  const prevPlate = state.project?.plate;
  const prevType = state.project?.assembly?.exchanger_type;
  if (a.library_source_plate && prevPlate) {
    const geomKeys = [
      'name', 'L_p', 'W_p', 'L_eff_override', 'W_eff_override', 'b_press', 'pitch', 'beta',
      'delta', 'D_port', 'kb', 'comp_pitch_mm', 'channel_volume_ml', 'channel_volume_cold_ml', 'w_edge', 'material',
      'area_model', 'port_zone_eta', 'port_collar_mm',
      'asymmetric', 'b_press_cold', 'pitch_cold',
      'beta_cold', 'kb_cold', 'thermal_mixing', 'beta_H', 'beta_L', 'frac_H', 'frac_M', 'frac_L',
    ];
    const plateChanged = a.exchanger_type !== prevType || geomKeys.some((k) => {
      const nv = p[k], ov = prevPlate[k] ?? (
        k.startsWith('channel_volume_') ? 0
          : k === 'area_model' ? 'core_rect'
          : k === 'port_zone_eta' ? 0.80
          : k === 'port_collar_mm' ? 5.0
          : undefined
      );
      return (typeof nv === 'number' && typeof ov === 'number')
        ? Math.abs(nv - ov) > 1e-12
        : String(nv ?? '') !== String(ov ?? '');
    });
    if (plateChanged) {
      a.library_source_plate = '';
      a.library_n_min = 0;
      a.library_n_max = 0;
      a.library_P_design_MPa = 0;
      a.library_geom_digest = '';
    }
  }

  ps.arrangement = $('ps-arr').value;
  ps.n_pass_hot = Math.max(1, parseInt($('ps-nh').value, 10) || 1);
  ps.n_pass_cold = Math.max(1, parseInt($('ps-nc').value, 10) || 1);

  op.duty_mode = $('op-mode').value;
  readSideFromForm('h', op.hot);
  readSideFromForm('c', op.cold);

  const nextCalib = {
    sp_corr_hot: $('s-sph').value,
    sp_corr_cold: $('s-spc').value,
    calib_ht_scale: numOr($('s-htscale').value, 1.0),
    calib_dp_scale: numOr($('s-dpscale').value, 1.0),
    calib_ht_scale_hot: numOr($('s-htscale-hot').value, 1.0),
    calib_ht_scale_cold: numOr($('s-htscale-cold').value, 1.0),
    calib_dp_scale_hot: numOr($('s-dpscale-hot').value, 1.0),
    calib_dp_scale_cold: numOr($('s-dpscale-cold').value, 1.0),
    custom_C: numOr($('s-cC').value, 0.30),
    custom_m: numOr($('s-cm').value, 0.68),
    custom_n: numOr($('s-cn').value, 0.333),
    custom_K1: numOr($('s-cK1').value, 1.20),
    custom_n1: numOr($('s-cn1').value, -0.25),
  };
  const calibEdited = Boolean(sv.calib_source_plate) && Object.entries(nextCalib).some(([k, v]) => {
    const prev = sv[k];
    return typeof v === 'number'
      ? Math.abs(v - Number(prev)) > 1e-12
      : String(v ?? '') !== String(prev ?? '');
  });
  if (calibEdited) {
    sv.calib_source_plate = '';
    sv.calib_base_snapshot = {};
    state.beforePlateCalibration = null;
  }

  sv.property_backend = $('s-backend').value;
  sv.sp_corr_hot = nextCalib.sp_corr_hot;
  sv.sp_corr_cold = nextCalib.sp_corr_cold;
  sv.evap_corr = $('s-evap').value;
  sv.cond_corr = $('s-cond').value;
  sv.tp_dp_corr = $('s-tpdp').value;
  sv.n_segments = Math.max(10, Math.min(120, parseInt($('s-nseg').value, 10) || 40));
  sv.auto_mesh_refine = $('s-auto-mesh').checked === true;
  sv.tolerance = numOr($('s-tol').value, 1e-4);
  sv.calib_ht_scale = nextCalib.calib_ht_scale;
  sv.calib_dp_scale = nextCalib.calib_dp_scale;
  sv.calib_ht_scale_hot = nextCalib.calib_ht_scale_hot;
  sv.calib_ht_scale_cold = nextCalib.calib_ht_scale_cold;
  sv.calib_dp_scale_hot = nextCalib.calib_dp_scale_hot;
  sv.calib_dp_scale_cold = nextCalib.calib_dp_scale_cold;
  sv.enable_wall_viscosity = $('s-wallvisc').checked;
  sv.evap_dryout_blend = $('s-evap-dryout-blend').checked === true;
  sv.evap_dryout_onset = Math.max(0.50, Math.min(0.98, numOr($('s-evap-dryout-onset').value, 0.88)));
  sv.longo_evap_area_basis = $('s-longo-area-basis').value || 'plate';
  sv.longo_h0_mode = $('s-longo-h0-mode').value || 'legacy';
  sv.custom_C = nextCalib.custom_C;
  sv.custom_m = nextCalib.custom_m;
  sv.custom_n = nextCalib.custom_n;
  sv.custom_K1 = nextCalib.custom_K1;
  sv.custom_n1 = nextCalib.custom_n1;

  state.project = proj;
  return proj;
}

function readSideFromForm(side, stream) {
  const selVal = $(`${side}-fluid`).value;
  const solKey = side === 'h' ? state.hotSolKey : state.coldSolKey;
  if (solKey) {
    stream.fluid_id = 'SOL::' + solKey;
    stream.conc_basis = (side === 'h' ? state.hotBasis : state.coldBasis) || 'wt%';
    delete stream._resolved_fluid_id;
    stream.concentration_pct = numOr($(`${side}-conc`).value, 35);
  } else {
    stream.fluid_id = selVal;
  }
  stream.flow_value = numOr($(`${side}-flow`).value, 0);
  stream.flow_unit = $(`${side}-unit`).value;
  stream.T_in_C = numOr($(`${side}-Tin`).value, 0);
  stream.P_in_kPa = numOr($(`${side}-Pin`).value, 300);
  stream.use_inlet_quality = $(`${side}-spec`).value === 'PQ';
  stream.x_in = numOr($(`${side}-qin`).value, 0.2);
  const lossText = $(`${side}-losses`).value.trim();
  const fields = lossText.split(/[,，]/);
  if (lossText && (fields.length !== 5 || fields.some(v => !v.trim() || !Number.isFinite(Number(v)) || Number(v) < 0))) throw new Error('须提供五个非负有限的局部阻力系数 K');
  stream.local_loss_k = lossText ? fields.map(Number) : null;
  stream.inventory_model = $(`${side}-inventory`).value;
  const oilVal = numOr($(`${side}-oil`).value, 0);
  stream.oil_conc_pct = oilVal;
  stream.oil_free = oilVal <= 0;
  stream.dP_allow_kPa = numOr($(`${side}-dpmax`).value, 50);
  stream.R_fouling = numOr($(`${side}-foul`).value, 0) * 1e-5;
  stream.dP_distributor_kPa = numOr($(`${side}-dist`).value, 0);
  const locEl = $(`${side}-inlet-loc`);
  if (locEl) stream.inlet_state_location = locEl.value || 'nozzle';
}

async function refreshFluidPreview(side, targetBasis = null) {
  const seq = ++state.previewSeq[side];
  const solKey = side === 'h' ? state.hotSolKey : state.coldSolKey;
  const basis = side === 'h' ? state.hotBasis : state.coldBasis;
  const payload = {
    fluid_id: $(`${side}-fluid`).value,
    sol_key: solKey,
    conc_val: numOr($(`${side}-conc`).value, 35),
    basis,
    target_basis: targetBasis,
    T_in_C: numOr($(`${side}-Tin`).value, 10),
    P_in_kPa: numOr($(`${side}-Pin`).value, 300),
    flow_value: numOr($(`${side}-flow`).value, 1),
    flow_unit: $(`${side}-unit`).value || 'm³/h',
    backend: $('s-backend').value || 'auto',
  };
  try {
    const r = await api('/api/fluid/convert_conc', { method: 'POST', body: JSON.stringify(payload) });
    if (seq !== state.previewSeq[side]) return;
    if (targetBasis) {
      $(`${side}-conc`).value = r.conc_val;
      if (side === 'h') state.hotBasis = r.basis;
      else state.coldBasis = r.basis;
    }
    const stream = side === 'h' ? state.project.operating.hot : state.project.operating.cold;
    stream._resolved_fluid_id = r.fluid_id;
    stream.fluid_id = r.fluid_id;
    $(`${side === 'h' ? 'hot' : 'cold'}-rho-badge`).textContent = `ρ = ${r.rho} kg/m³${r.rho_estimated ? ' (估)' : ''}`;
    $(`${side}-frz-lbl`).textContent = r.T_freeze_C !== null ? `冰点 ${r.T_freeze_C}°C` : '';
    $(`${side}-flow-hint`).textContent = `折合质量流量 ${r.m_dot_kgs.toFixed(4)} kg/s (${r.vol_m3h.toFixed(2)} m³/h) · ${r.label}`;
  } catch (err) {
    if (seq !== state.previewSeq[side]) return;
    $(`${side}-flow-hint`).textContent = `物性预览提示: ${err.message}`;
  }
}

function renderDerivedGeometry(d) {
  if (!d) return;
  state.derived = d;
  if ($('p-Leff') && d.L_eff_mm) $('p-Leff').placeholder = `自动: ${d.L_eff_mm} mm`;
  if ($('p-Weff') && d.W_eff_mm) $('p-Weff').placeholder = `自动: ${d.W_eff_mm} mm`;
  const areaLine = d.area_model === 'bphe_port_net'
    ? `<div>投影拆解: 主区 ${d.A_core_proj_m2} + 角孔带 ${d.A_port_band_eff_m2} = ${d.A_proj_m2} m²</div>`
    : `<div>投影面积: ${d.A_proj_m2 ?? '-'} m² (${escapeHtml(d.area_source || 'core_rect')})</div>`;
  const flowLine = (d.L_flow_mm && d.L_flow_mm !== d.L_eff_mm)
    ? `<div>主区/流路: ${d.L_eff_mm} / ${d.L_flow_mm} × ${d.W_eff_mm} mm</div>`
    : `<div>有效流道: ${d.L_eff_mm}×${d.W_eff_mm} mm</div>`;
  $('derived-geo-box').innerHTML = `
    <div>净间隙 b: ${d.b_hot_mm}${d.b_cold_mm !== d.b_hot_mm ? '/' + d.b_cold_mm : ''} mm</div>
    <div>净间隙来源 (热/冷): ${escapeHtml(d.b_hot_source)} / ${escapeHtml(d.b_cold_source)}</div>
    <div>单流道有效区 (热/冷): ${d.active_volume_hot_ml} / ${d.active_volume_cold_ml} mL</div>
    <div>Φ 来源 (热/冷): ${escapeHtml(d.phi_hot_source)} / ${escapeHtml(d.phi_cold_source)}</div>
    ${flowLine}
    ${areaLine}
    <div>当量直径 De (热/冷): ${d.De_hot_mm} / ${d.De_cold_mm} mm</div>
    <div>扩展系数 Φ (热/冷): ${d.Phi_hot} / ${d.Phi_cold}</div>
    <div>单片面积: ${d.A_plate_m2} m²</div>
    <div>总换热面积: ${d.A_total_m2} m²</div>
    <div>流道 (热/冷): ${d.n_channels_hot}/${d.n_channels_cold}</div>
  `;
  if (typeof viewer !== 'undefined' && viewer) viewer.setState({ project: state.project, derived: d });
}

function renderResults(res) {
  state.result = res;
  if (res.derived_geometry) renderDerivedGeometry(res.derived_geometry);

  const qFlux = res.heat_flux_avg_kW_m2 ?? (res.Q_total_kW / Math.max(res.A_total_m2, 1e-6));
  const overPct = res.overdesign_clean_pct ?? 0;
  const ebPct = res.energy_balance_err_pct ?? 0;
  const cellPct = res.cell_residual_pct ?? 0;
  const minPinch = (res.segments && res.segments.length)
    ? Math.min(...res.segments.map((s) => s.T_hot_C - s.T_cold_C))
    : 0;

  $('kpi-Q').textContent = `${res.Q_total_kW.toFixed(2)} kW`;
  $('kpi-Q-sub').textContent = `平均热流 ${qFlux.toFixed(1)} kW/m² · 面积 ${res.A_total_m2.toFixed(2)} m²`;

  $('kpi-U').textContent = `${res.U_avg.toFixed(0)} W/m²K`;
  $('kpi-U-sub').textContent = `洁净 ${(res.U_clean ?? 0).toFixed(0)} · 过余 ${overPct >= 0 ? '+' : ''}${overPct.toFixed(1)}%`;

  $('kpi-LMTD').textContent = `${res.LMTD_K.toFixed(2)} K`;
  const mTag = res.solver_method === 'bvp'
    ? `BVP 残差 ${cellPct.toFixed(3)}%`
    : `焓平衡误差 ${ebPct.toFixed(3)}%`;
  $('kpi-LMTD-sub').textContent = `${res.converged ? '✓ 已收敛' : '⚠ 未收敛'} · ε=${(res.effectiveness * 100).toFixed(1)}% · ${mTag}`;

  const dphAllow = state.project.operating.hot.dP_allow_kPa ?? 50;
  const dpcAllow = state.project.operating.cold.dP_allow_kPa ?? 50;
  $('kpi-dPh').textContent = `${res.dp_hot.hydraulic_kPa.toFixed(2)} / ${res.dp_hot.total_kPa.toFixed(2)} kPa`;
  $('kpi-dPh-sub').textContent = res.dp_hot.hydraulic_kPa <= dphAllow ? `✓ 本体 ≤ ${dphAllow} kPa 达标` : `⚠ 超出允许压降 ${dphAllow} kPa`;

  $('kpi-dPc').textContent = `${res.dp_cold.hydraulic_kPa.toFixed(2)} / ${res.dp_cold.total_kPa.toFixed(2)} kPa`;
  $('kpi-dPc-sub').textContent = res.dp_cold.hydraulic_kPa <= dpcAllow ? `✓ 本体 ≤ ${dpcAllow} kPa 达标` : `⚠ 超出允许压降 ${dpcAllow} kPa`;

  // Warnings Banner
  const wb = $('warnings-banner');
  $('kpi-LMTD-sub').textContent += ' · ΔP残差 ' + res.pressure_residual_kPa.toFixed(3) + ' kPa · ' +
    (res.property_domain_valid ? '物性域正常' : '物性域无效');
  if (res.correlation_domain_note) {
    $('kpi-LMTD-sub').textContent += ' · 关联式限用，仅供诊断';
  }
  const mesh = res.mesh_verification;
  if (mesh) {
    const meshLabel = mesh.status === 'fixed' ? '固定网格（未复核）' : mesh.status === 'stable' ? '网格复核通过' : '网格待复核';
    $('kpi-LMTD-sub').textContent += ' · ' + meshLabel + ' N=' + ((res.segments || []).length || mesh.actual_n);
  }
  if (!res.converged) {
    wb.className = 'banner banner-err';
    wb.innerHTML = `<strong>⚠ 求解未完全收敛 (${res.solver_method})</strong>` + (res.warnings || []).map((w) => `<div>• ${escapeHtml(w)}</div>`).join('');
  } else if (res.warnings && res.warnings.length) {
    wb.className = 'banner banner-warn';
    wb.innerHTML = `<strong>工程校核提示 (${res.warnings.length} 项)：</strong>` + res.warnings.map((w) => `<div>• ${escapeHtml(w)}</div>`).join('');
  } else {
    wb.className = 'banner banner-ok';
    wb.textContent = `✓ 计算完全收敛 [${res.solver_method}，${res.iterations} 步] · 能量守恒、防冻裕度与压降全部达标。`;
  }

  // Draw 4 charts
  drawTempQualityChart($('chart-temp'), res);
  drawHtcFluxChart($('chart-htc'), res);
  drawPressureChart($('chart-dp'), res);
  drawResistanceChart($('chart-res'), res);

  // Summary Table
  const refs = res.reference_rows || [];
  const zc = res.zones_cold || {};
  const mh = res.mech_hydraulics || {};
  const auditSide = side => refs.filter(r => r.side === side)
    .map(r => `${r.label} ${r.corr} · ${r.summary}`).join(' / ') || '—';
  const basisSide = side => refs.filter(r => r.side === side && r.basis_label)
    .map(r => r.basis_label).join(' / ') || '—';
  const geoNotes = [...new Set(refs.flatMap(r => r.geometry_notes || []))];

  const rows = [
    ...(Object.keys(res.film_comparison || {}).length ? [[
      '两相换热系数对照', res.film_comparison.hot?.summary || '—',
      res.film_comparison.cold?.summary || '—', '同一两相段，未加油修正与标定，差值不代表实测误差'
    ]] : []),
    ...(Object.keys(res.longo_boiling || {}).length ? [[
      'Longo 蒸发敏感性', res.longo_boiling.hot?.summary || '—',
      res.longo_boiling.cold?.summary || '—', '固定两相段，油修正前，单项变化，不参与选型'
    ]] : []),
    ...(Object.keys(res.longo_comparison || {}).length ? [[
      'Longo 整体判据对照', res.longo_comparison.hot?.summary || '—',
      res.longo_comparison.cold?.summary || '—', '固定温压曲线，不参与选型'
    ]] : []),
    ['介质与物性后端', `${res.hot_fluid_label} [${res.backend_hot}]`, `${res.cold_fluid_label} [${res.backend_cold}]`, 'NIST REFPROP / CoolProp'],
    ['质量 / 体积流量', `${res.m_dot_hot_kgs.toFixed(4)} kg/s (${res.vol_hot_m3h.toFixed(2)} m³/h)`, `${res.m_dot_cold_kgs.toFixed(4)} kg/s (${res.vol_cold_m3h.toFixed(2)} m³/h)`, '进口密度换算'],
    ['进出口温度', `${res.T_hot_in_C.toFixed(2)} → ${res.T_hot_out_C.toFixed(2)} °C`, `${res.T_cold_in_C.toFixed(2)} → ${res.T_cold_out_C.toFixed(2)} °C`, `最小夹点 ΔT = ${minPinch.toFixed(2)} K`],
    ['进出口相态', `${res.phase_hot_in} → ${res.phase_hot_out}`, `${res.phase_cold_in} → ${res.phase_cold_out}`, `三区占比 (冷): ${(zc.subcooled_area_pct ?? 0).toFixed(0)}% / ${(zc.two_phase_area_pct ?? 0).toFixed(0)}% / ${(zc.superheated_area_pct ?? 0).toFixed(0)}%`],
    ['对流传热系数 h / Re', `${res.h_hot_avg.toFixed(0)} W/m²K (Re=${res.Re_hot_avg.toFixed(0)})`, `${res.h_cold_avg.toFixed(0)} W/m²K (Re=${res.Re_cold_avg.toFixed(0)})`, `总 U = ${res.U_avg.toFixed(0)} W/m²K (洁净 ${(res.U_clean ?? 0).toFixed(0)})`],
    ['流速 / 质量流速 G', `${res.v_ch_hot.toFixed(2)} m/s (${res.G_hot.toFixed(1)} kg/m²s)`, `${res.v_ch_cold.toFixed(2)} m/s (${res.G_cold.toFixed(1)} kg/m²s)`, `角孔流速: ${res.v_port_hot.toFixed(2)} / ${res.v_port_cold.toFixed(2)} m/s`],
    ['本体水力压降 (摩擦+角孔)', `${res.dp_hot.hydraulic_kPa.toFixed(2)} (${res.dp_hot.friction_kPa.toFixed(2)}+${res.dp_hot.port_kPa.toFixed(2)}) kPa`, `${res.dp_cold.hydraulic_kPa.toFixed(2)} (${res.dp_cold.friction_kPa.toFixed(2)}+${res.dp_cold.port_kPa.toFixed(2)}) kPa`, '用于校核允许压降'],
    ['含分液器与静压总压降', `${res.dp_hot.total_kPa.toFixed(2)} kPa (静压 ${res.dp_hot.gravity_kPa.toFixed(2)})`, `${res.dp_cold.total_kPa.toFixed(2)} kPa (分液 ${res.dp_cold.distributor_kPa.toFixed(1)}, 静压 ${res.dp_cold.gravity_kPa.toFixed(2)})`, '选泵 / 系统阻力口径'],
    ...(
      (res.dp_hot.local_losses_kPa && Object.keys(res.dp_hot.local_losses_kPa).length) ||
      (res.dp_cold.local_losses_kPa && Object.keys(res.dp_cold.local_losses_kPa).length)
        ? [[
            '实测局部压降分解 (kPa)',
            Object.entries(res.dp_hot.local_losses_kPa || {}).map(([k, v]) => `${k}:${Number(v).toFixed(2)}`).join(', ') || '默认角孔关联式',
            Object.entries(res.dp_cold.local_losses_kPa || {}).map(([k, v]) => `${k}:${Number(v).toFixed(2)}`).join(', ') || '默认角孔关联式',
            '按实测五项局部 K 系数核算',
          ]]
        : []
    ),
    ['壁面剪切 / 偏流 m²', `${(mh.wall_shear_hot_Pa ?? 0).toFixed(1)} Pa · m²=${res.maldist_m2_hot.toFixed(3)}`, `${(mh.wall_shear_cold_Pa ?? 0).toFixed(1)} Pa · m²=${res.maldist_m2_cold.toFixed(3)}`, `多流程 F_mp=${res.F_multipass.toFixed(3)} · 端板=${res.end_plate_factor.toFixed(3)}`],
    ['内部容积 / 充注量', `${res.vol_internal_hot_L.toFixed(2)} L / ${res.charge_hot_kg.toFixed(3)} kg`, `${res.vol_internal_cold_L.toFixed(2)} L / ${res.charge_cold_kg.toFixed(3)} kg`, `干重 ${res.weight_dry_kg.toFixed(1)} kg / 湿重 ${res.weight_wet_kg.toFixed(1)} kg`],
    ['原文几何口径', basisSide('hot'), basisSide('cold'), '流道 Dh=2b/Φ，Huang 核沸腾用 d_b，换热用 A_plate'],
    ['同工质参考（待核实）', auditSide('hot'), auditSide('cold'),
      ['按相态及指标分组，未匹配工况', ...geoNotes].join(' / ')],
  ];

  $('summary-tbody').innerHTML = rows.map(
    ([k, h, c, n]) => `<tr><td><b>${escapeHtml(k)}</b></td><td class="mono">${escapeHtml(h)}</td><td class="mono">${escapeHtml(c)}</td><td style="color:var(--text-muted)">${escapeHtml(n)}</td></tr>`
  ).join('');

  if (viewer) viewer.setState({ project: state.project, result: res, derived: res.derived_geometry });
}

async function runSolve() {
  const seq = ++state.solveSeq;
  const btn = $('btn-solve');
  const prev = btn.dataset.origHtml || btn.innerHTML;
  btn.dataset.origHtml = prev;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span> 计算中...';
  try {
    const proj = formToProject();
    const res = await api('/api/solve', { method: 'POST', body: JSON.stringify(proj) });
    if (seq !== state.solveSeq) return;
    renderResults(res);
    toast(`校核完成：Q = ${res.Q_total_kW.toFixed(2)} kW，U = ${res.U_avg.toFixed(0)} W/(m²·K)`);
  } catch (err) {
    if (seq !== state.solveSeq) return;
    $('warnings-banner').className = 'banner banner-err';
    $('warnings-banner').textContent = `计算错误：${err.message}`;
    toast(`计算失败：${err.message}`);
  } finally {
    if (seq === state.solveSeq) {
      btn.disabled = false;
      btn.innerHTML = prev;
    }
  }
}

async function loadTemplate(key) {
  document.querySelectorAll('.tpl-btn').forEach((b) => b.classList.toggle('active', b.dataset.tpl === key));
  const data = await api(`/api/template/${key}`);
  state.project = data.project;
  state.beforePlateCalibration = null;
  projectToForm(state.project);
  renderDerivedGeometry(data.derived_geometry);
  await runSolve();
}

async function loadPlates() {
  const data = await api('/api/plates');
  state.plates = data.plates || [];
  const sel = $('sel-quick-plate');
  sel.innerHTML = '<option value="">— 从开放板片库快速加载 —</option>';
  state.plates.forEach((p, idx) => {
    const opt = document.createElement('option');
    opt.value = String(idx);
    opt.textContent = `${p.plate.name} (${p.exchanger_type === 'brazed' ? 'BPHE' : 'GPHE'} · ${p.A_plate_m2} m² · ${p.calibration_badge})`;
    sel.appendChild(opt);
  });

  $('lib-tbody').innerHTML = state.plates.map((p, idx) => `
    <tr>
      <td><b>${escapeHtml(p.plate.name)}</b></td>
      <td>${p.exchanger_type === 'brazed' ? '钎焊 BPHE' : '可拆 GPHE'}</td>
      <td class="mono">${escapeHtml(p.plate.L_p)}×${escapeHtml(p.plate.W_p)}</td>
      <td class="mono">${escapeHtml(p.plate.b_press)} / ${escapeHtml(p.plate.pitch)} / ${escapeHtml(p.plate.beta)}°</td>
      <td class="mono">${escapeHtml(p.De_mm)}</td>
      <td class="mono">${escapeHtml(p.A_plate_m2)} m²</td>
      <td><span class="badge ${p.is_calibrated ? 'badge-teal' : 'badge-slate'}">${escapeHtml(p.calibration_badge)}</span></td>
      <td><button class="btn btn-sm btn-primary" data-apply-plate="${idx}">选用</button></td>
    </tr>
  `).join('');

  $('lib-tbody').querySelectorAll('[data-apply-plate]').forEach((b) => {
    b.onclick = () => {
      applyLibraryEntry(state.plates[parseInt(b.dataset.applyPlate, 10)]);
      $('lib-modal').classList.remove('open');
    };
  });
}

function applyLibraryEntry(entry, opts = {}) {
  if (!entry) return;
  const { autoSolve = true, nTotal = null } = opts;
  const proj = formToProject();
  proj.plate = structuredClone(entry.plate);
  proj.assembly.exchanger_type = entry.exchanger_type;
  proj.assembly.P_design_MPa = entry.P_design_MPa;
  proj.assembly.library_source_plate = `${entry.exchanger_type}:${entry.plate.name}`;
  proj.assembly.library_n_min = Number.isFinite(Number(entry.n_min)) ? parseInt(entry.n_min, 10) : 0;
  proj.assembly.library_n_max = Number.isFinite(Number(entry.n_max)) ? parseInt(entry.n_max, 10) : 0;
  proj.assembly.library_P_design_MPa = Number.isFinite(Number(entry.P_design_MPa)) ? Number(entry.P_design_MPa) : 0;
  proj.assembly.library_geom_digest = entry.geometry_digest || '';
  if (nTotal !== null && nTotal >= 4) {
    proj.assembly.n_total = nTotal;
  }
  if (state.beforePlateCalibration) {
    Object.assign(proj.solver, state.beforePlateCalibration);
    state.beforePlateCalibration = null;
  } else if (proj.solver.calib_source_plate && proj.solver.calib_base_snapshot) {
    Object.assign(proj.solver, proj.solver.calib_base_snapshot);
  }
  proj.solver.calib_source_plate = '';
  proj.solver.calib_base_snapshot = {};
  const isCalib = Boolean(!entry.calibration_stale && (entry.is_calibrated || (entry.calib_mode && entry.calib_mode !== 'generic')));
  const cC = entry.custom_C ?? entry.calib_custom_C;
  const cm = entry.custom_m ?? entry.calib_custom_m;
  const cn = entry.custom_n ?? entry.calib_custom_n;
  const cK1 = entry.custom_K1 ?? entry.calib_custom_K1;
  const cn1 = entry.custom_n1 ?? entry.calib_custom_n1;
  if (isCalib) {
    const baseSnap = Object.fromEntries(
      ['sp_corr_hot','sp_corr_cold','calib_ht_scale','calib_dp_scale','calib_ht_scale_hot','calib_ht_scale_cold','calib_dp_scale_hot','calib_dp_scale_cold','custom_C','custom_m','custom_n','custom_K1','custom_n1']
        .map(k => [k, proj.solver[k]]));
    state.beforePlateCalibration = baseSnap;
    proj.solver.calib_base_snapshot = structuredClone(baseSnap);
    proj.solver.calib_source_plate = `${entry.exchanger_type}:${entry.plate.name}`;
    proj.solver.calib_ht_scale_hot = 1.0;
    proj.solver.calib_ht_scale_cold = 1.0;
    proj.solver.calib_dp_scale_hot = 1.0;
    proj.solver.calib_dp_scale_cold = 1.0;
    if (entry.calib_mode === 'scale') {
      proj.solver.calib_ht_scale = numOr(entry.calib_ht_scale, 1.0);
      proj.solver.calib_dp_scale = numOr(entry.calib_dp_scale, 1.0);
      if (entry.calib_base_corr_hot) proj.solver.sp_corr_hot = entry.calib_base_corr_hot;
      if (entry.calib_base_corr_cold) proj.solver.sp_corr_cold = entry.calib_base_corr_cold;
      if (entry.calib_base_corr_hot === 'CustomPowerLaw' || entry.calib_base_corr_cold === 'CustomPowerLaw') {
        if (cC !== undefined) proj.solver.custom_C = cC;
        if (cm !== undefined) proj.solver.custom_m = cm;
        if (cn !== undefined) proj.solver.custom_n = cn;
        if (cK1 !== undefined) proj.solver.custom_K1 = cK1;
        if (cn1 !== undefined) proj.solver.custom_n1 = cn1;
      }
    } else if (entry.calib_mode === 'power_law') {
      proj.solver.sp_corr_hot = 'CustomPowerLaw';
      proj.solver.sp_corr_cold = 'CustomPowerLaw';
      proj.solver.calib_ht_scale = 1.0;
      proj.solver.calib_dp_scale = 1.0;
      if (cC !== undefined) proj.solver.custom_C = cC;
      if (cm !== undefined) proj.solver.custom_m = cm;
      if (cn !== undefined) proj.solver.custom_n = cn;
      if (cK1 !== undefined) proj.solver.custom_K1 = cK1;
      if (cn1 !== undefined) proj.solver.custom_n1 = cn1;
    }
  }
  state.project = proj;
  projectToForm(proj);
  if (typeof viewer !== 'undefined' && viewer) viewer.setState({ project: proj });
  toast(`已选用板型：${entry.plate.name}`);
  if (autoSolve) runSolve();
}

async function runSizing(mode) {
  let proj;
  try { proj = formToProject(); } catch (err) { toast(err.message); return; }
  const payload = {
    project: proj,
    mode,
    type_filter: $('sz-filter').value,
    target_mode: $('sz-mode').value,
    target_value: numOr($('sz-target').value, 180),
    safety_margin_pct: numOr($('sz-margin').value, 10),
    n_step: Number($('sz-step').value),
    n_min: parseInt($('sz-nmin').value, 10) || 10,
    n_max: parseInt($('sz-nmax').value, 10) || 160,
    dp_hot_max_kPa: numOr($('sz-dph').value, 50),
    dp_cold_max_kPa: numOr($('sz-dpc').value, 50),
    strict_minimum: $('sz-strict').checked,
    enforce_dp_limit: $('sz-enforcedp').checked,
  };
  $('sizing-tbody').innerHTML = '<tr><td colspan="10" style="text-align:center;padding:18px">正在进行反算寻优，请稍候...</td></tr>';
  try {
    const res = await api('/api/sizing', { method: 'POST', body: JSON.stringify(payload) });
    state.sizingCandidates = res.candidates || [];
    $('sz-count').textContent = res.incomplete
      ? `已评估 ${res.evaluated_count} / ${res.total_matching} 个匹配板型（未穷举，单次上限 60）`
      : `共 ${state.sizingCandidates.length} 个候选方案`;
    $('sizing-tbody').innerHTML = state.sizingCandidates.map((c, idx) => {
      const marginTxt = (c.margin_pct === null || c.margin_pct === undefined || !Number.isFinite(c.margin_pct))
        ? '—'
        : `${c.margin_pct >= 0 ? '+' : ''}${c.margin_pct.toFixed(1)}%`;
      const riskParts = [
        c.reject_reason || '',
        c.dryout_risk ? `⚠ 干涸风险：${c.dryout_note || '高干度区建议复核'}` : '',
        c.mesh_warning || '',
        ...(c.warnings || []),
      ].filter(Boolean);
      const tipAttr = riskParts.length ? ` title="${escapeHtml(riskParts.join(' · '))}"` : '';
      const riskPill = (c.feasible && (c.dryout_risk || (c.warnings && c.warnings.length)))
        ? ` <span class="badge badge-warn"${tipAttr}>${c.dryout_risk ? '⚠干涸风险' : `⚠${c.warnings.length}项提醒`}</span>`
        : '';
      return `
      <tr>
        <td><b>${escapeHtml(c.plate_name)}</b></td>
        <td>${c.exchanger_type === 'brazed' ? 'BPHE' : 'GPHE'}</td>
        <td><span class="badge ${c.feasible ? 'badge-ok' : 'badge-warn'}"${tipAttr}>${escapeHtml(c.status)}</span>${riskPill}</td>
        <td class="mono">${escapeHtml(c.n_total_opt)}</td>
        <td class="mono">${c.Q_achieved_kW.toFixed(2)}</td>
        <td class="mono">${marginTxt}</td>
        <td class="mono">${c.A_total_m2.toFixed(2)}</td>
        <td class="mono">${c.U_avg.toFixed(0)}</td>
        <td class="mono">${c.dP_hot_kPa.toFixed(1)} / ${c.dP_cold_kPa.toFixed(1)}</td>
        <td><button class="btn btn-sm btn-primary" data-adopt-sz="${idx}" ${!c.feasible || c.n_total_opt < 4 ? 'disabled' : ''}>采用并校核</button></td>
      </tr>
    `;
    }).join('');
    $('sizing-tbody').querySelectorAll('[data-adopt-sz]').forEach((b) => {
      b.onclick = () => {
        const c = state.sizingCandidates[parseInt(b.dataset.adoptSz, 10)];
        if (c.adopted_project) {
          state.project = structuredClone(c.adopted_project);
          state.beforePlateCalibration = null;
          projectToForm(state.project);
        } else if (c.source_entry) {
          applyLibraryEntry(c.source_entry, { autoSolve: false, nTotal: c.n_total_opt });
        } else {
          state.project.plate = structuredClone(c.plate);
          state.project.assembly.n_total = c.n_total_opt;
          projectToForm(state.project);
        }
        switchMainTab('results');
        runSolve();
      };
    });
  } catch (err) {
    $('sizing-tbody').innerHTML = `<tr><td colspan="10" style="color:var(--err);padding:14px">选型失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

async function loadValidation(force = false) {
  const backend = $('s-backend').value || 'auto';
  const seq = ++state.validationSeq;
  if (state.validation?.requestedBackend === backend && !force) {
    renderValidation();
    return;
  }
  state.selectedValStat = null;
  state.validation = null;
  $('val-meta').textContent = '';
  $('val-detail-box').textContent = '';
  drawParityChart($('chart-parity'), null);
  $('val-tbody').innerHTML = '<tr><td colspan="8" style="text-align:center;padding:18px">正在实时调用计算引擎核算 5 大类内置参考数据集...</td></tr>';
  try {
    const data = await api(`/api/validation?backend=${encodeURIComponent(backend)}`);
    if (seq !== state.validationSeq || backend !== ($('s-backend').value || 'auto')) return;
    state.validation = { ...data, requestedBackend: backend };
    $('val-meta').textContent = `引擎: ${data.backend} · 共 ${data.stats.length} 项基准`;
    renderValidation();
  } catch (err) {
    if (seq !== state.validationSeq) return;
    $('val-tbody').innerHTML = `<tr><td colspan="8" style="color:var(--err);padding:14px">加载失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

function renderValidation() {
  if (!state.validation) return;
  const list = state.validation.stats.filter(
    (s) => state.valCategory === 'all' || s.category === state.valCategory
  );
  if (!state.selectedValStat || !list.includes(state.selectedValStat)) {
    state.selectedValStat = list[0] || null;
  }
  $('val-tbody').innerHTML = list.map((s, i) => {
    const cls = !s.eligible_for_accuracy_claim ? 'badge-slate' : s.mape_pct <= 20 ? 'badge-ok' : s.mape_pct <= 35 ? 'badge-warn' : 'badge-err';
    const sel = s === state.selectedValStat ? 'row-selected' : '';
    return `
      <tr class="${sel}" data-vidx="${i}" style="cursor:pointer">
        <td>${s.category_cn}</td>
        <td><b>${s.display_name}</b></td>
        <td class="mono">${s.n_points}</td>
        <td class="mono"><b>${s.n_points ? s.mape_pct.toFixed(1) + '%' : '—'}</b></td>
        <td class="mono">${s.n_points ? s.bias_pct.toFixed(1) + '%' : '—'}</td>
        <td class="mono">${s.n_points ? s.within_20_pct.toFixed(0) + '%' : '—'}</td>
        <td class="mono">${s.n_points ? s.within_30_pct.toFixed(0) + '%' : '—'}</td>
        <td><span class="badge ${cls}">${s.status_badge}</span></td>
      </tr>
    `;
  }).join('');

  $('val-tbody').querySelectorAll('tr[data-vidx]').forEach((tr) => {
    tr.onclick = () => {
      state.selectedValStat = list[parseInt(tr.dataset.vidx, 10)];
      renderValidation();
    };
  });

  if (state.selectedValStat) {
    const s = state.selectedValStat;
    drawParityChart($('chart-parity'), s);
    $('val-detail-box').innerHTML = `
      <div><b>${s.display_name} (${s.category_cn})</b> · ${s.status_badge}</div>
      <div style="margin-top:4px"><b>适用范围：</b>${s.applicability_range}</div>
      <div style="margin-top:3px"><b>参考工质：</b>${escapeHtml(s.validated_fluids || '—')}</div>
      <div style="margin-top:3px"><b>数据集来源：</b>${escapeHtml(s.dataset_sources || '—')}</div>
      <div style="margin-top:3px"><b>文献说明：</b>${escapeHtml(s.published_benchmark_note || '-')}</div>
    `;
  }
}

async function runSweep() {
  let proj;
  try { proj = formToProject(); } catch (err) { toast(err.message); return; }
  const varCode = $('sw-var').value;
  const meshMode = $('sw-mesh') ? $('sw-mesh').value : 'design';
  state.sweepVarLabel = $('sw-var').selectedOptions[0].textContent;
  $('sw-col-x').textContent = state.sweepVarLabel;
  $('sweep-tbody').innerHTML = '<tr><td colspan="8" style="text-align:center;padding:14px">正在扫描...</td></tr>';
  try {
    const res = await api('/api/sweep', {
      method: 'POST',
      body: JSON.stringify({
        project: proj,
        var_code: varCode,
        start: parseFloat($('sw-start').value),
        end: parseFloat($('sw-end').value),
        n_points: parseInt($('sw-pts').value, 10) || 7,
        mesh_mode: meshMode,
      }),
    });
    state.sweepRows = res.rows || [];
    drawSweepChart($('chart-sweep'), state.sweepRows, state.sweepVarLabel);
    $('sweep-tbody').innerHTML = state.sweepRows.map((r) => {
      const usable = r.usable !== undefined ? Boolean(r.usable) : Boolean(r.converged);
      const badgeCls = !r.converged ? 'badge-err' : (usable ? 'badge-ok' : 'badge-warn');
      const badgeTxt = !r.converged
        ? '未收敛'
        : (usable ? '工程可用' : (r.design_limits_ok !== false && r.property_domain_valid !== false && r.dp_limits_ok === false ? '压降超限' : '收敛但超限'));
      const tipParts = [
        r.n_segments ? `分段=${r.n_segments}` : '',
        `设计限值=${r.design_limits_ok === false ? '超限' : '通过'}`,
        `压降限值=${r.dp_limits_ok === false ? '超限' : '达标'}`,
        `物性域=${r.property_domain_valid === false ? '越界' : '正常'}`,
        ...(r.warnings || []),
      ].filter(Boolean).join(' · ');
      return `
      <tr>
        <td class="mono"><b>${r.x}</b></td>
        <td class="mono">${r.Q_kW.toFixed(2)}</td>
        <td class="mono">${r.U_avg.toFixed(0)}</td>
        <td class="mono">${r.T_hot_out_C.toFixed(2)}</td>
        <td class="mono">${r.T_cold_out_C.toFixed(2)}</td>
        <td class="mono">${r.dP_hot_kPa.toFixed(2)}</td>
        <td class="mono">${r.dP_cold_kPa.toFixed(2)}</td>
        <td><span class="badge ${badgeCls}" title="${escapeHtml(tipParts)}">${badgeTxt}</span></td>
      </tr>
    `;
    }).join('');
  } catch (err) {
    $('sweep-tbody').innerHTML = `<tr><td colspan="8" style="color:var(--err);padding:12px">扫描失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

async function runPartLoad() {
  let proj;
  try { proj = formToProject(); } catch (err) { toast(err.message); return; }
  const meshMode = $('sw-mesh') ? $('sw-mesh').value : 'design';
  $('pl-tbody').innerHTML = '<tr><td colspan="11" style="text-align:center;padding:14px">正在计算 25/50/75/100% 四工况...</td></tr>';
  try {
    const res = await api('/api/partload', {
      method: 'POST',
      body: JSON.stringify({ project: proj, control_mode: $('pl-ctrl').value, mesh_mode: meshMode }),
    });
    $('pl-tbody').innerHTML = (res.points || []).map((pt) => {
      const usable = pt.usable !== undefined ? Boolean(pt.usable) : Boolean(pt.converged);
      const badgeCls = !pt.converged ? 'badge-err' : (usable ? 'badge-ok' : 'badge-warn');
      const badgeTxt = !pt.converged
        ? '未收敛'
        : (usable ? '✓ 可用' : (pt.design_limits_ok !== false && pt.property_domain_valid !== false && pt.dp_limits_ok === false ? '⚠ 压降超限' : '⚠ 超限'));
      const tipParts = [
        pt.n_segments ? `分段=${pt.n_segments}` : '',
        `设计限值=${pt.design_limits_ok === false ? '超限' : '通过'}`,
        `压降限值=${pt.dp_limits_ok === false ? '超限' : '达标'}`,
        `物性域=${pt.property_domain_valid === false ? '越界' : '正常'}`,
        ...(pt.warnings || []),
      ].filter(Boolean).join(' · ');
      return `
      <tr>
        <td class="mono"><b>${pt.load_pct.toFixed(0)}%</b></td>
        <td class="mono">${pt.Q_kW.toFixed(2)}</td>
        <td class="mono">${pt.U_avg.toFixed(0)}</td>
        <td class="mono">${pt.T_hot_out_C.toFixed(2)}</td>
        <td class="mono">${pt.T_cold_out_C.toFixed(2)}</td>
        <td class="mono">${pt.dP_hot_kPa.toFixed(2)}</td>
        <td class="mono">${pt.dP_cold_kPa.toFixed(2)}</td>
        <td class="mono">${pt.T_wall_min_C.toFixed(2)}°C</td>
        <td class="mono">${pt.min_freeze_margin_K !== null ? '+' + pt.min_freeze_margin_K.toFixed(1) + ' K' : '-'}</td>
        <td class="mono">${pt.charge_cold_kg.toFixed(3)} kg</td>
        <td><span class="badge ${badgeCls}" title="${escapeHtml(tipParts)}">${badgeTxt}</span></td>
      </tr>
    `;
    }).join('');
  } catch (err) {
    $('pl-tbody').innerHTML = `<tr><td colspan="11" style="color:var(--err);padding:12px">计算失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

async function downloadFile(url, body, filename) {
  const opts = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
  const res = await fetch(url, opts);
  if (!res.ok) throw new Error(`导出失败 HTTP ${res.status}`);
  const blob = await res.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

function switchMainTab(tabName) {
  document.querySelectorAll('.main-tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === tabName));
  document.querySelectorAll('.tab-pane').forEach((p) => p.classList.toggle('active', p.id === `tab-${tabName}`));
  if (tabName === 'viewer' && viewer) {
    requestAnimationFrame(() => viewer.resize());
  } else if (tabName === 'validation') {
    loadValidation(false);
  } else if (tabName === 'results' && state.result) {
    requestAnimationFrame(() => {
      drawTempQualityChart($('chart-temp'), state.result);
      drawHtcFluxChart($('chart-htc'), state.result);
      drawPressureChart($('chart-dp'), state.result);
      drawResistanceChart($('chart-res'), state.result);
    });
  }
}

function bindEvents() {
  $('s-backend').addEventListener('change', () => {
    if ($('tab-validation').classList.contains('active')) loadValidation();
  });
  // Dock tabs
  document.querySelectorAll('.dock-tab').forEach((b) => {
    b.onclick = () => {
      document.querySelectorAll('.dock-tab').forEach((x) => x.classList.toggle('active', x === b));
      document.querySelectorAll('.dock-pane').forEach((p) => p.classList.toggle('active', p.id === `dock-${b.dataset.dock}`));
    };
  });

  // Main tabs
  document.querySelectorAll('.main-tab').forEach((b) => {
    b.onclick = () => switchMainTab(b.dataset.tab);
  });

  // Templates
  document.querySelectorAll('.tpl-btn').forEach((b) => {
    b.onclick = () => loadTemplate(b.dataset.tpl);
  });

  $('a-type').onchange = () => {
    updateTypeVisibility();
    try { formToProject(); viewer?.setState({ project: state.project }); } catch (err) { toast(err.message); }
  };
  $('p-asym').onchange = () => { $('asym-box').style.display = $('p-asym').checked ? '' : 'none'; };
  $('p-tmix').onchange = () => { $('tmix-box').style.display = $('p-tmix').checked ? '' : 'none'; };
  $('h-spec').onchange = () => updateSpecVisibility('h');
  $('c-spec').onchange = () => updateSpecVisibility('c');

  // Fluid changes & concentration basis conversion
  ['h', 'c'].forEach((side) => {
    $(`${side}-fluid`).onchange = () => {
      const fm = findFluidMeta($(`${side}-fluid`).value);
      const isSol = !!(fm && fm.is_solution);
      $(`${side}-conc-wrap`).style.display = isSol ? '' : 'none';
      if (side === 'h') { state.hotSolKey = isSol ? fm.sol_key : ''; state.hotBasis = 'wt%'; }
      else { state.coldSolKey = isSol ? fm.sol_key : ''; state.coldBasis = 'wt%'; }
      if (isSol && state.meta.solutions[fm.sol_key]) {
        const solMeta = state.meta.solutions[fm.sol_key];
        $(`${side}-conc`).value = solMeta.default_wt_pct;
        const basisSel = $(`${side}-basis`);
        const volOpt = basisSel?.querySelector('option[value="vol%"]');
        if (volOpt) volOpt.disabled = !solMeta.supports_vol_pct;
        basisSel.value = 'wt%';
      }
      refreshFluidPreview(side);
    };
    $(`${side}-conc`).onchange = () => refreshFluidPreview(side);
    $(`${side}-basis`).onchange = () => refreshFluidPreview(side, $(`${side}-basis`).value);
    $(`${side}-flow`).onchange = () => refreshFluidPreview(side);
    $(`${side}-unit`).onchange = () => refreshFluidPreview(side);
    $(`${side}-Tin`).onchange = () => refreshFluidPreview(side);
    $(`${side}-Pin`).onchange = () => refreshFluidPreview(side);

    $(`btn-${side}-psat`).onclick = async () => {
      try {
        const fid = $(`${side}-fluid`).value;
        const r = await api('/api/fluid/psat', {
          method: 'POST',
          body: JSON.stringify({ fluid_id: fid, T_C: numOr($(`${side}-Tin`).value, 5), basis: $(`${side}-psat-basis`).value, backend: $('s-backend').value }),
        });
        $(`${side}-Pin`).value = r.P_sat_kPa;
        toast(`已填入饱和压力 Psat = ${r.P_sat_kPa} kPa`);
      } catch (err) { toast(err.message); }
    };
  });

  // Quick plate & library modal
  $('sel-quick-plate').onchange = () => {
    const idx = $('sel-quick-plate').value;
    if (idx !== '') applyLibraryEntry(state.plates[parseInt(idx, 10)]);
  };
  if ($('p-area-model')) {
    $('p-area-model').onchange = () => {
      if ($('port-area-box')) {
        $('port-area-box').style.display = $('p-area-model').value === 'bphe_port_net' ? '' : 'none';
      }
      if (!state._programmaticFormFill && typeof viewer !== 'undefined' && viewer && state.project) {
        try { viewer.setState({ project: formToProject() }); } catch (_) { /* ignore */ }
      }
    };
  }
  [
    'p-Lp', 'p-Wp', 'p-h', 'p-pitch', 'p-beta', 'p-delta', 'p-Dport',
    'p-wedge', 'p-port-eta', 'p-port-collar', 'a-type',
  ].forEach((id) => {
    const el = $(id);
    if (!el) return;
    const syncViewer = () => {
      if (state._programmaticFormFill || typeof viewer === 'undefined' || !viewer || !state.project) return;
      try {
        const proj = formToProject();
        viewer.setState({ project: proj });
      } catch (_) { /* ignore intermediate incomplete edits */ }
    };
    el.addEventListener('input', syncViewer);
    el.addEventListener('change', syncViewer);
  });
  $('btn-open-lib').onclick = () => $('lib-modal').classList.add('open');
  $('btn-close-lib').onclick = () => $('lib-modal').classList.remove('open');
  $('lib-modal').onclick = (e) => { if (e.target === $('lib-modal')) $('lib-modal').classList.remove('open'); };

  $('btn-save-to-lib').onclick = async () => {
    let proj;
    try { proj = formToProject(); } catch (err) { toast(`保存失败：${err.message}`); return; }
    try {
      const res = await api('/api/plates/upsert', {
        method: 'POST',
        body: JSON.stringify({
          plate: proj.plate,
          exchanger_type: proj.assembly.exchanger_type,
          P_design_MPa: proj.assembly.P_design_MPa,
        }),
      });
      await loadPlates();
      if (res.preserved_ratings) {
        toast(`已更新「${proj.plate.name}」几何参数（原有承压 ${res.P_design_MPa} MPa 与片数 ${res.n_min}–${res.n_max} 限值保持不变）`);
      } else {
        toast(`已保存新板型「${proj.plate.name}」到开放板片库`);
      }
    } catch (err) { toast(`保存失败：${err.message}`); }
  };

  // Solve & Exports
  $('btn-solve').onclick = () => runSolve();
  $('btn-export-xlsx').onclick = async () => {
    try {
      toast('正在生成 3-Sheet Excel 计算书...');
      if (!state.result?.run_id) throw new Error('请先完成计算');
      await downloadFile('/api/export/excel', {run_id: state.result.run_id}, 'OpenPHE_Report.xlsx');
    } catch (err) { toast(err.message); }
  };
  $('btn-export-csv').onclick = async () => {
    try {
      if (!state.result?.run_id) throw new Error('请先完成计算');
      await downloadFile('/api/export/csv', {run_id: state.result.run_id}, `OpenPHE_Segments.csv`);
    } catch (err) { toast(err.message); }
  };
  $('btn-val-csv').onclick = async () => {
    try {
      await downloadFile(`/api/export/validation_csv?backend=${encodeURIComponent($('s-backend').value)}`, null, 'OpenPHE_Validation_MAPE_Bias.csv');
    } catch (err) { toast(err.message); }
  };

  // Save / Open project JSON
  $('btn-save-proj').onclick = () => {
    let proj;
    try { proj = formToProject(); } catch (err) { toast(`保存失败：${err.message}`); return; }
    const blob = new Blob([JSON.stringify(proj, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${proj.plate.name || 'openphe'}.ophe`;
    a.click();
    URL.revokeObjectURL(a.href);
    toast('工程文件已保存');
  };
  $('btn-open-proj').onclick = () => $('file-open-project').click();
  $('file-open-project').onchange = async (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    try {
      const parsed = JSON.parse(await f.text());
      state.project = parsed;
      state.beforePlateCalibration = null;
      projectToForm(parsed);
      toast(`已载入工程：${f.name}`);
      await runSolve();
    } catch (err) { toast(`打开失败：${err.message}`); }
    e.target.value = '';
  };

  // CAD toolbar
  $('cad-mode-group').querySelectorAll('.seg-btn').forEach((b) => {
    b.onclick = () => {
      $('cad-mode-group').querySelectorAll('.seg-btn').forEach((x) => x.classList.toggle('active', x === b));
      viewer?.setMode(b.dataset.vmode);
    };
  });
  $('cad-color').onchange = () => viewer?.setColorMode($('cad-color').value);
  $('cad-explode').oninput = () => viewer?.setExplode(parseInt($('cad-explode').value, 10) / 100);
  $('cad-iso').onclick = () => viewer?.resetCamera('iso');
  $('cad-front').onclick = () => viewer?.resetCamera('front');
  $('cad-side').onclick = () => viewer?.resetCamera('side');

  // Auto-sync vertical cold_flow_dir when arrangement, hot_flow_dir, or cold passes change (P1-2)
  const syncWebFlowDirs = () => {
    if (!$('a-orient') || !$('a-hdir') || !$('a-cdir') || !$('ps-arr')) return;
    if ($('a-orient').value === 'vertical') {
      const hDir = $('a-hdir').value === 'up' ? 'up' : 'down';
      const arr = $('ps-arr').value || 'counter';
      const nc = Math.max(1, parseInt($('ps-nc')?.value || '1', 10));
      const sH0 = hDir === 'up' ? 1 : -1;
      const sC0 = arr === 'parallel' ? sH0 : (-sH0 * (((nc - 1) % 2 === 0) ? 1 : -1));
      $('a-cdir').value = sC0 > 0 ? 'up' : 'down';
    }
    try {
      const proj = formToProject();
      viewer?.setData(proj, state.result, state.derived);
    } catch (_) {}
  };
  ['ps-arr', 'ps-nc', 'ps-nh', 'a-nozzle', 'a-hdir', 'a-orient', 'a-cdir'].forEach((id) => {
    if ($(id)) $(id).addEventListener('change', syncWebFlowDirs);
  });

  // Clear plate calibration provenance & snapshots on manual user edits (F07)
  ['s-sph', 's-spc', 's-htscale', 's-dpscale', 's-cC', 's-cm', 's-cn', 's-cK1', 's-cn1'].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.addEventListener('input', clearCalibrationProvenance);
    el.addEventListener('change', clearCalibrationProvenance);
  });

  // Sizing, Validation, Sweep, Partload
  $('btn-size-single').onclick = () => runSizing('single');
  $('btn-size-library').onclick = () => runSizing('library');
  $('val-cat-group').querySelectorAll('.seg-btn').forEach((b) => {
    b.onclick = () => {
      $('val-cat-group').querySelectorAll('.seg-btn').forEach((x) => x.classList.toggle('active', x === b));
      state.valCategory = b.dataset.vcat;
      renderValidation();
    };
  });
  $('btn-val-refresh').onclick = () => loadValidation(true);
  $('btn-run-sweep').onclick = () => runSweep();
  $('btn-run-pl').onclick = () => runPartLoad();

  window.addEventListener('resize', () => {
    if (state.result && $('tab-results').classList.contains('active')) {
      drawTempQualityChart($('chart-temp'), state.result);
      drawHtcFluxChart($('chart-htc'), state.result);
      drawPressureChart($('chart-dp'), state.result);
      drawResistanceChart($('chart-res'), state.result);
    }
    if (state.selectedValStat && $('tab-validation').classList.contains('active')) {
      drawParityChart($('chart-parity'), state.selectedValStat);
    }
  });
}

async function init() {
  viewer = new PHEViewer($('cad-canvas'), $('cad-hud'), $('cad-stage'));
  bindEvents();

  const meta = await api('/api/meta');
  state.meta = meta;
  $('app-version').textContent = `v${meta.version}`;
  const bsText = String(meta.backend_status || '');
  const bsPrefix = bsText.startsWith('物性引擎') ? '' : '物性引擎：';
  $('backend-status').textContent = `${bsPrefix}${bsText}${meta.readonly_library ? ' · 公开只读库模式' : ''}`;
  if (meta.readonly_library && $('btn-save-to-lib')) {
    $('btn-save-to-lib').disabled = true;
    $('btn-save-to-lib').title = '公开云端部署为只读板片库，请点击顶部「保存工程」下载本地 .ophe 文件保存自定义板型';
    $('btn-save-to-lib').textContent = '板片库只读';
  }

  const fluidPairs = meta.fluids.map((f) => [f.fluid_id, `[${f.category}] ${f.label}`]);
  populateSelect($('h-fluid'), fluidPairs);
  populateSelect($('c-fluid'), fluidPairs);
  populateSelect($('h-unit'), meta.flow_units.map((u) => [u, u]));
  populateSelect($('c-unit'), meta.flow_units.map((u) => [u, u]));
  populateSelect($('p-material'), Object.keys(meta.plate_materials).map((m) => [m, `${m} (k=${meta.plate_materials[m].k})`]));
  populateSelect($('a-braze'), meta.braze_fillers.map(([label, code]) => [code, label]));
  populateSelect($('a-gasket'), meta.gasket_materials.map((x) => [x, x]));

  populateSelect($('s-sph'), meta.correlations.single_phase);
  populateSelect($('s-spc'), meta.correlations.single_phase);
  populateSelect($('s-evap'), meta.correlations.evaporation);
  populateSelect($('s-cond'), meta.correlations.condensation);
  populateSelect($('s-tpdp'), meta.correlations.two_phase_dp);

  $('lit-tbody').innerHTML = (meta.literature || []).map((it) => `
    <tr>
      <td><b>${escapeHtml(it.name || '')}</b><div style="font-size:11px;color:var(--text-soft)">${escapeHtml(it.citation || '')}</div></td>
      <td><span class="badge badge-slate">${escapeHtml(it.category || '')}</span><div style="margin-top:3px;font-size:11px;color:var(--primary)">${escapeHtml(it.status || '')}</div></td>
      <td>${escapeHtml(it.scope || '-')}</td>
    </tr>
  `).join('');

  await loadPlates();
  await loadTemplate('glycol_chiller');
}

init().catch((err) => {
  $('backend-status').textContent = `初始化失败：${err.message}`;
  console.error(err);
});
