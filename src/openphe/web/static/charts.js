/**
 * OpenPHE Zero-CDN Interactive HiDPI Engineering Charts
 * Supports hover tooltips, 3-zone shading, dual axes, resistance bars, and 45° Parity scatter plot.
 */

const tooltipEl = () => document.getElementById('chart-tooltip');

function showTooltip(e, html) {
  const el = tooltipEl();
  if (!el) return;
  el.innerHTML = html;
  el.style.display = 'block';
  const x = Math.min(window.innerWidth - 295, e.clientX + 14);
  const y = Math.min(window.innerHeight - 130, e.clientY + 12);
  el.style.left = `${x}px`;
  el.style.top = `${y}px`;
}

function hideTooltip() {
  const el = tooltipEl();
  if (el) el.style.display = 'none';
}

function prepCanvas(canvas) {
  const rect = canvas.parentElement.getBoundingClientRect();
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.max(260, rect.width);
  const h = Math.max(190, rect.height);
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return { ctx, w, h };
}

function drawGridAndAxes(ctx, pad, w, h, yMin, yMax, yLabel, nTicks = 5, xLabel = '轴向位置 z/L') {
  const pw = w - pad.l - pad.r;
  const ph = h - pad.t - pad.b;

  ctx.strokeStyle = '#e2e8f0';
  ctx.lineWidth = 1;
  ctx.font = '10.5px "Consolas", monospace';
  ctx.fillStyle = '#64748b';

  for (let i = 0; i <= nTicks; i++) {
    const frac = i / nTicks;
    const y = pad.t + ph * (1 - frac);
    const val = yMin + (yMax - yMin) * frac;
    ctx.beginPath();
    ctx.moveTo(pad.l, y);
    ctx.lineTo(pad.l + pw, y);
    ctx.stroke();
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    ctx.fillText(Math.abs(val) >= 1000 ? val.toFixed(0) : val.toFixed(1), pad.l - 6, y);
  }

  for (let i = 0; i <= 5; i++) {
    const x = pad.l + (pw * i) / 5;
    ctx.beginPath();
    ctx.moveTo(x, pad.t);
    ctx.lineTo(x, pad.t + ph);
    ctx.stroke();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    ctx.fillText((i * 0.2).toFixed(1), x, pad.t + ph + 5);
  }

  ctx.strokeStyle = '#94a3b8';
  ctx.strokeRect(pad.l, pad.t, pw, ph);

  ctx.fillStyle = '#334155';
  ctx.font = '600 11px "Segoe UI", sans-serif';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'bottom';
  ctx.fillText(yLabel, pad.l, pad.t - 5);

  ctx.textAlign = 'center';
  ctx.textBaseline = 'bottom';
  ctx.fillText(xLabel, pad.l + pw / 2, h - 2);

  return { pw, ph };
}

function drawLegend(ctx, items, xRight, yTop) {
  ctx.font = '600 10.5px "Segoe UI", sans-serif';
  let curX = xRight;
  for (let i = items.length - 1; i >= 0; i--) {
    const it = items[i];
    const tw = ctx.measureText(it.label).width;
    curX -= tw + 22;
    ctx.strokeStyle = it.color;
    ctx.lineWidth = it.dashed ? 1.8 : 2.4;
    ctx.setLineDash(it.dashed ? [4, 3] : []);
    ctx.beginPath();
    ctx.moveTo(curX, yTop);
    ctx.lineTo(curX + 13, yTop);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = '#334155';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText(it.label, curX + 16, yTop);
  }
}

function attachHover(canvas, handler) {
  canvas.onmousemove = (e) => handler(e);
  canvas.onmouseleave = () => hideTooltip();
}

export function drawTempQualityChart(canvas, result) {
  const { ctx, w, h } = prepCanvas(canvas);
  const segs = result?.segments || [];
  if (!segs.length) return;

  const pad = { l: 48, r: 44, t: 26, b: 34 };
  const temps = segs.flatMap((s) => [s.T_hot_C, s.T_cold_C, s.T_wall_C]);
  let yMin = Math.min(...temps);
  let yMax = Math.max(...temps);
  const span = Math.max(2, yMax - yMin);
  yMin -= span * 0.08;
  yMax += span * 0.1;

  const { pw, ph } = drawGridAndAxes(ctx, pad, w, h, yMin, yMax, '温度 (°C)');
  const xMap = (z) => pad.l + z * pw;
  const yMap = (t) => pad.t + ph * (1 - (t - yMin) / (yMax - yMin));

  // Shade two-phase regions
  const n = segs.length;
  segs.forEach((s, i) => {
    const isTP = s.phase_cold === 'two_phase' || s.phase_hot === 'two_phase';
    if (isTP) {
      ctx.fillStyle = 'rgba(245, 158, 11, 0.10)';
      ctx.fillRect(pad.l + (i / n) * pw, pad.t, pw / n + 0.5, ph);
    }
  });

  // Right axis for quality x (0..1)
  const hasTP = segs.some((s) => s.phase_cold === 'two_phase' || s.phase_hot === 'two_phase');
  if (hasTP) {
    ctx.fillStyle = '#0f766e';
    ctx.font = '10px "Consolas", monospace';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    [0, 0.5, 1.0].forEach((q) => {
      const y = pad.t + ph * (1 - q);
      ctx.fillText(q.toFixed(1), pad.l + pw + 5, y);
    });
    ctx.font = '600 10.5px "Segoe UI", sans-serif';
    ctx.fillText('干度 x', pad.l + pw + 3, pad.t - 10);
  }

  const plotLine = (getter, color, lw = 2.2, dashed = false) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = lw;
    ctx.setLineDash(dashed ? [5, 3] : []);
    ctx.beginPath();
    segs.forEach((s, i) => {
      const px = xMap(s.z_frac);
      const py = getter(s);
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();
    ctx.setLineDash([]);
  };

  plotLine((s) => yMap(s.T_hot_C), '#dc2626', 2.4);
  plotLine((s) => yMap(s.T_cold_C), '#2563eb', 2.4);
  plotLine((s) => yMap(s.T_wall_C), '#64748b', 1.6, true);
  if (hasTP) {
    const useColdQ = segs.some((s) => s.phase_cold === 'two_phase');
    plotLine((s) => pad.t + ph * (1 - Math.max(0, Math.min(1, useColdQ ? s.x_cold : s.x_hot))), '#0f766e', 1.8, true);
  }

  const legend = [
    { label: '热侧 T_h', color: '#dc2626' },
    { label: '冷侧 T_c', color: '#2563eb' },
    { label: '壁温 T_w', color: '#64748b', dashed: true },
  ];
  if (hasTP) legend.push({ label: '干度 x', color: '#0f766e', dashed: true });
  drawLegend(ctx, legend, pad.l + pw, 12);

  attachHover(canvas, (e) => {
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const z = (mx - pad.l) / pw;
    if (z < 0 || z > 1) return hideTooltip();
    const idx = Math.min(segs.length - 1, Math.max(0, Math.floor(z * segs.length)));
    const s = segs[idx];
    showTooltip(
      e,
      `<div><b>段 #${s.index + 1} (z/L=${s.z_frac.toFixed(2)})</b></div>` +
      `<div style="color:#fca5a5">T_hot : ${s.T_hot_C.toFixed(2)} °C (${s.phase_hot})</div>` +
      `<div style="color:#93c5fd">T_cold: ${s.T_cold_C.toFixed(2)} °C (${s.phase_cold})</div>` +
      `<div>T_wall: ${s.T_wall_C.toFixed(2)} °C | ΔT=${(s.T_hot_C - s.T_cold_C).toFixed(2)} K</div>` +
      (hasTP ? `<div style="color:#5eead4">x_hot=${s.x_hot.toFixed(3)} | x_cold=${s.x_cold.toFixed(3)}</div>` : '')
    );
  });
}

export function drawHtcFluxChart(canvas, result) {
  const { ctx, w, h } = prepCanvas(canvas);
  const segs = result?.segments || [];
  if (!segs.length) return;

  const pad = { l: 54, r: 48, t: 26, b: 34 };
  const hs = segs.flatMap((s) => [s.h_hot, s.h_cold, s.U]);
  const yMin = 0;
  const yMax = Math.max(500, Math.max(...hs) * 1.12);
  const qMax = Math.max(1, Math.max(...segs.map((s) => s.q_flux_kW_m2)) * 1.15);

  const { pw, ph } = drawGridAndAxes(ctx, pad, w, h, yMin, yMax, '传热系数 (W/m²·K)');
  const xMap = (z) => pad.l + z * pw;
  const yMap = (v) => pad.t + ph * (1 - (v - yMin) / (yMax - yMin));
  const yQ = (q) => pad.t + ph * (1 - q / qMax);

  // Right axis for heat flux
  ctx.fillStyle = '#d97706';
  ctx.font = '10px "Consolas", monospace';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  for (let i = 0; i <= 4; i++) {
    const val = (qMax * i) / 4;
    ctx.fillText(val.toFixed(1), pad.l + pw + 5, yQ(val));
  }
  ctx.font = '600 10.5px "Segoe UI", sans-serif';
  ctx.fillText('q (kW/m²)', pad.l + pw - 2, pad.t - 10);

  const plotLine = (getter, color, lw = 2.1, dashed = false) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = lw;
    ctx.setLineDash(dashed ? [5, 3] : []);
    ctx.beginPath();
    segs.forEach((s, i) => {
      const px = xMap(s.z_frac);
      const py = getter(s);
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();
    ctx.setLineDash([]);
  };

  plotLine((s) => yMap(s.h_hot), '#ef4444', 2.0);
  plotLine((s) => yMap(s.h_cold), '#2563eb', 2.0);
  plotLine((s) => yMap(s.U), '#0f766e', 2.5);
  plotLine((s) => yQ(s.q_flux_kW_m2), '#d97706', 1.8, true);

  drawLegend(ctx, [
    { label: 'h_热', color: '#ef4444' },
    { label: 'h_冷', color: '#2563eb' },
    { label: '总 U', color: '#0f766e' },
    { label: '热流 q', color: '#d97706', dashed: true },
  ], pad.l + pw, 12);

  attachHover(canvas, (e) => {
    const rect = canvas.getBoundingClientRect();
    const z = (e.clientX - rect.left - pad.l) / pw;
    if (z < 0 || z > 1) return hideTooltip();
    const s = segs[Math.min(segs.length - 1, Math.max(0, Math.floor(z * segs.length)))];
    showTooltip(
      e,
      `<div><b>段 #${s.index + 1} (z/L=${s.z_frac.toFixed(2)})</b></div>` +
      `<div style="color:#fca5a5">h_hot : ${s.h_hot.toFixed(0)} W/m²·K (Re=${s.Re_hot.toFixed(0)})</div>` +
      `<div style="color:#93c5fd">h_cold: ${s.h_cold.toFixed(0)} W/m²·K (Re=${s.Re_cold.toFixed(0)})</div>` +
      `<div style="color:#5eead4">U_loc : ${s.U.toFixed(0)} W/m²·K</div>` +
      `<div style="color:#fcd34d">q_flux: ${s.q_flux_kW_m2.toFixed(2)} kW/m²</div>`
    );
  });
}

export function drawPressureChart(canvas, result) {
  const { ctx, w, h } = prepCanvas(canvas);
  const segs = result?.segments || [];
  if (!segs.length) return;

  const pad = { l: 48, r: 18, t: 26, b: 34 };
  const ptsH = segs.map((s) => ({ z: s.z_frac, v: s.dP_hot_cum_kPa }));
  const ptsC = segs.map((s) => ({ z: s.z_frac, v: s.dP_cold_cum_kPa }));
  const maxH = Math.max(...ptsH.map((p) => p.v), 0);
  const maxC = Math.max(...ptsC.map((p) => p.v), 0);
  const yMax = Math.max(1.0, Math.max(maxH, maxC) * 1.15);
  const { pw, ph } = drawGridAndAxes(ctx, pad, w, h, 0, yMax, '累计摩擦压降 (kPa)');

  const plot = (arr, color, fill) => {
    ctx.beginPath();
    arr.forEach((pt, i) => {
      const px = pad.l + pt.z * pw;
      const py = pad.t + ph * (1 - pt.v / yMax);
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.3;
    ctx.stroke();

    ctx.lineTo(pad.l + arr[arr.length - 1].z * pw, pad.t + ph);
    ctx.lineTo(pad.l + arr[0].z * pw, pad.t + ph);
    ctx.closePath();
    ctx.fillStyle = fill;
    ctx.fill();
  };

  plot(ptsH, '#dc2626', 'rgba(220,38,38,0.08)');
  plot(ptsC, '#2563eb', 'rgba(37,99,235,0.08)');

  drawLegend(ctx, [
    { label: `热侧摩擦 (${result.dp_hot.friction_kPa.toFixed(2)} kPa)`, color: '#dc2626' },
    { label: `冷侧摩擦 (${result.dp_cold.friction_kPa.toFixed(2)} kPa)`, color: '#2563eb' },
  ], pad.l + pw, 12);

  attachHover(canvas, (e) => {
    const rect = canvas.getBoundingClientRect();
    const z = (e.clientX - rect.left - pad.l) / pw;
    if (z < 0 || z > 1) return hideTooltip();
    const idx = Math.min(segs.length - 1, Math.max(0, Math.floor(z * segs.length)));
    showTooltip(
      e,
      `<div><b>z/L = ${segs[idx].z_frac.toFixed(2)}</b></div>` +
      `<div style="color:#fca5a5">热侧累计摩擦: ${ptsH[idx].v.toFixed(3)} kPa</div>` +
      `<div style="color:#93c5fd">冷侧累计摩擦: ${ptsC[idx].v.toFixed(3)} kPa</div>` +
      `<div>本体(摩擦+角孔): 热 ${result.dp_hot.hydraulic_kPa.toFixed(2)} / 冷 ${result.dp_cold.hydraulic_kPa.toFixed(2)} kPa</div>`
    );
  });
}

export function drawResistanceChart(canvas, result) {
  const { ctx, w, h } = prepCanvas(canvas);
  if (!result || !result.resistance) return;
  const r = result.resistance;
  const bars = [
    { label: '热侧对流热阻', pct: r.R_hot_pct ?? 0, color: '#ef4444' },
    { label: '冷侧对流热阻', pct: r.R_cold_pct ?? 0, color: '#2563eb' },
    { label: '板壁导热热阻', pct: r.R_wall_pct ?? 0, color: '#64748b' },
    { label: '热侧污垢热阻', pct: r.R_foul_hot_pct ?? 0, color: '#d97706' },
    { label: '冷侧污垢热阻', pct: r.R_foul_cold_pct ?? 0, color: '#0d9488' },
  ];

  const padL = 104, padR = 54, padT = 18, padB = 34;
  const pw = w - padL - padR;
  const ph = h - padT - padB;
  const rowH = ph / bars.length;

  bars.forEach((b, i) => {
    const y = padT + i * rowH + rowH * 0.22;
    const bh = Math.max(14, rowH * 0.56);
    ctx.fillStyle = '#f1f5f9';
    ctx.beginPath();
    ctx.roundRect(padL, y, pw, bh, 4);
    ctx.fill();

    const bw = Math.max(2, (Math.min(100, b.pct) / 100) * pw);
    ctx.fillStyle = b.color;
    ctx.beginPath();
    ctx.roundRect(padL, y, bw, bh, 4);
    ctx.fill();

    ctx.fillStyle = '#334155';
    ctx.font = '600 11.5px "Segoe UI", sans-serif';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    ctx.fillText(b.label, padL - 8, y + bh / 2);

    ctx.fillStyle = '#0f172a';
    ctx.font = '700 11.5px "Consolas", monospace';
    ctx.textAlign = 'left';
    ctx.fillText(`${b.pct.toFixed(1)}%`, padL + pw + 8, y + bh / 2);
  });

  const od = result.overdesign_clean_pct ?? 0;
  ctx.fillStyle = '#475569';
  ctx.font = '600 11.5px "Segoe UI", sans-serif';
  ctx.textAlign = 'left';
  ctx.fillText(
    `主导热阻：${r.controlling_mechanism || '-'} | 洁净 U=${result.U_clean.toFixed(0)} → 污垢 U=${result.U_avg.toFixed(0)} W/m²·K | 过余面积 ${od >= 0 ? '+' : ''}${od.toFixed(1)}%`,
    12, h - 10
  );
  canvas.onmousemove = null;
}

export function drawParityChart(canvas, statItem) {
  const { ctx, w, h } = prepCanvas(canvas);
  const pts = statItem?.points || [];
  if (!pts.length) {
    ctx.fillStyle = '#64748b';
    ctx.font = '13px "Segoe UI", sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('点击左侧表格中任意关联式行查看 45° Parity 实测对比散点图', w / 2, h / 2);
    return;
  }

  const pad = { l: 56, r: 22, t: 28, b: 38 };
  const pw = w - pad.l - pad.r;
  const ph = h - pad.t - pad.b;

  const vals = pts.flatMap((p) => [p.exp, p.pred]).filter((v) => v > 0);
  const lo = Math.pow(10, Math.floor(Math.log10(Math.min(...vals) * 0.72) * 5) / 5);
  const hi = Math.pow(10, Math.ceil(Math.log10(Math.max(...vals) * 1.32) * 5) / 5);
  const llo = Math.log10(lo), lhi = Math.log10(hi);
  const xMap = (v) => pad.l + ((Math.log10(Math.max(lo, v)) - llo) / (lhi - llo)) * pw;
  const yMap = (v) => pad.t + ph * (1 - (Math.log10(Math.max(lo, v)) - llo) / (lhi - llo));

  // Grid
  ctx.strokeStyle = '#e2e8f0';
  ctx.lineWidth = 1;
  ctx.font = '10px "Consolas", monospace';
  ctx.fillStyle = '#64748b';
  for (let i = 0; i <= 4; i++) {
    const frac = i / 4;
    const val = Math.pow(10, llo + (lhi - llo) * frac);
    const x = pad.l + pw * frac;
    const y = pad.t + ph * (1 - frac);
    ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, pad.t + ph); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(pad.l + pw, y); ctx.stroke();
    const lbl = val >= 100 ? val.toFixed(0) : val >= 1 ? val.toFixed(2) : val.toFixed(3);
    ctx.textAlign = 'center'; ctx.textBaseline = 'top'; ctx.fillText(lbl, x, pad.t + ph + 5);
    ctx.textAlign = 'right'; ctx.textBaseline = 'middle'; ctx.fillText(lbl, pad.l - 5, y);
  }
  ctx.strokeStyle = '#94a3b8';
  ctx.strokeRect(pad.l, pad.t, pw, ph);

  // Diagonal reference lines (1:1, ±20%, ±30%)
  ctx.save();
  ctx.beginPath(); ctx.rect(pad.l, pad.t, pw, ph); ctx.clip();
  const drawDiag = (mult, color, dash) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = mult === 1 ? 1.8 : 1.2;
    ctx.setLineDash(dash);
    ctx.beginPath();
    ctx.moveTo(xMap(lo), yMap(lo * mult));
    ctx.lineTo(xMap(hi), yMap(hi * mult));
    ctx.stroke();
    ctx.setLineDash([]);
  };
  drawDiag(1.0, '#0f172a', []);
  drawDiag(1.2, '#0f766e', [5, 3]);
  drawDiag(0.8, '#0f766e', [5, 3]);
  drawDiag(1.3, '#d97706', [2, 3]);
  drawDiag(0.7, '#d97706', [2, 3]);
  ctx.restore();

  // Plot scatter points
  const plotted = pts.map((p) => ({
    ...p,
    px: xMap(p.exp),
    py: yMap(p.pred),
  }));
  plotted.forEach((p) => {
    const ae = Math.abs(p.err_pct);
    ctx.fillStyle = ae <= 20 ? '#0f766e' : ae <= 30 ? '#d97706' : '#dc2626';
    ctx.beginPath();
    ctx.arc(p.px, p.py, 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = '#fff';
    ctx.lineWidth = 1.3;
    ctx.stroke();
  });

  ctx.fillStyle = '#0f172a';
  ctx.font = '700 11.5px "Segoe UI", sans-serif';
  ctx.textAlign = 'left';
  ctx.fillText(
    `${statItem.display_name} (${statItem.category_cn}) · MAPE ${statItem.mape_pct.toFixed(1)}% · Bias ${statItem.bias_pct >= 0 ? '+' : ''}${statItem.bias_pct.toFixed(1)}%`,
    pad.l, 14
  );
  ctx.font = '600 11px "Segoe UI", sans-serif';
  ctx.textAlign = 'center';
  ctx.fillText('文献实测值 Experimental', pad.l + pw / 2, h - 4);

  attachHover(canvas, (e) => {
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    let best = null, bestD = 18;
    plotted.forEach((p) => {
      const d = Math.hypot(p.px - mx, p.py - my);
      if (d < bestD) { bestD = d; best = p; }
    });
    if (!best) return hideTooltip();
    showTooltip(
      e,
      `<div><b>${best.id} (${best.fluid})</b></div>` +
      `<div>实测 Exp : ${best.exp}</div>` +
      `<div>预测 Pred: ${best.pred}</div>` +
      `<div>相对偏差 : ${best.err_pct >= 0 ? '+' : ''}${best.err_pct.toFixed(1)}%</div>`
    );
  });
}

export function drawSweepChart(canvas, rows, xLabel) {
  const { ctx, w, h } = prepCanvas(canvas);
  if (!rows || !rows.length) return;

  const pad = { l: 50, r: 50, t: 26, b: 34 };
  const xs = rows.map((r) => r.x);
  const xMin = Math.min(...xs), xMax = Math.max(...xs);
  const qMax = Math.max(1, Math.max(...rows.map((r) => r.Q_kW)) * 1.12);
  const dpMax = Math.max(1, Math.max(...rows.flatMap((r) => [r.dP_hot_kPa, r.dP_cold_kPa])) * 1.15);
  const pw = w - pad.l - pad.r;
  const ph = h - pad.t - pad.b;

  // Grid
  ctx.strokeStyle = '#e2e8f0';
  ctx.font = '10px "Consolas", monospace';
  ctx.fillStyle = '#64748b';
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + ph * (1 - i / 4);
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(pad.l + pw, y); ctx.stroke();
    ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    ctx.fillText(((qMax * i) / 4).toFixed(1), pad.l - 6, y);
    ctx.textAlign = 'left';
    ctx.fillText(((dpMax * i) / 4).toFixed(1), pad.l + pw + 6, y);
  }
  ctx.strokeStyle = '#94a3b8';
  ctx.strokeRect(pad.l, pad.t, pw, ph);

  const xMap = (v) => pad.l + ((v - xMin) / Math.max(1e-9, xMax - xMin)) * pw;
  const yQ = (q) => pad.t + ph * (1 - q / qMax);
  const yP = (p) => pad.t + ph * (1 - p / dpMax);

  const plot = (getter, color, dashed = false) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.2;
    ctx.setLineDash(dashed ? [5, 3] : []);
    ctx.beginPath();
    rows.forEach((r, i) => {
      const px = xMap(r.x), py = getter(r);
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();
    ctx.setLineDash([]);
  };

  plot((r) => yQ(r.Q_kW), '#0f766e');
  plot((r) => yP(r.dP_hot_kPa), '#dc2626', true);
  plot((r) => yP(r.dP_cold_kPa), '#2563eb', true);

  rows.forEach((r) => {
    const px = xMap(r.x), py = yQ(r.Q_kW);
    ctx.fillStyle = r.converged ? '#0f766e' : '#dc2626';
    ctx.beginPath(); ctx.arc(px, py, 4, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = '#475569';
    ctx.textAlign = 'center'; ctx.textBaseline = 'top';
    ctx.fillText(String(r.x), px, pad.t + ph + 5);
  });

  ctx.fillStyle = '#0f766e';
  ctx.font = '600 11px "Segoe UI", sans-serif';
  ctx.textAlign = 'left'; ctx.fillText('换热量 Q (kW)', pad.l, 12);
  ctx.fillStyle = '#334155';
  ctx.textAlign = 'right'; ctx.fillText('压降 ΔP (kPa)', pad.l + pw, 12);
  ctx.textAlign = 'center'; ctx.fillText(xLabel, pad.l + pw / 2, h - 4);

  attachHover(canvas, (e) => {
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    let best = null, bestD = 30;
    rows.forEach((r) => {
      const d = Math.abs(xMap(r.x) - mx);
      if (d < bestD) { bestD = d; best = r; }
    });
    if (!best) return hideTooltip();
    showTooltip(
      e,
      `<div><b>${xLabel} = ${best.x}</b> (${best.converged ? '已收敛' : '未收敛'})</div>` +
      `<div style="color:#5eead4">Q = ${best.Q_kW.toFixed(2)} kW | U = ${best.U_avg.toFixed(0)}</div>` +
      `<div style="color:#fca5a5">ΔP_hot = ${best.dP_hot_kPa.toFixed(2)} kPa</div>` +
      `<div style="color:#93c5fd">ΔP_cold = ${best.dP_cold_kPa.toFixed(2)} kPa</div>`
    );
  });
}
