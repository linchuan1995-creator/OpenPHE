/**
 * OpenPHE Zero-CDN Interactive 3D/2D Plate & Assembly Canvas Renderer
 * Supports: assembly_3d, plate_3d, plate_2d, flow_pass
 */
export class PHEViewer {
  constructor(canvas, hudEl, stageEl) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.hudEl = hudEl;
    this.stageEl = stageEl;

    this.mode = 'assembly_3d'; // assembly_3d | plate_3d | plate_2d | flow_pass
    this.colorMode = 'structure'; // structure | hot_temp | cold_temp | heat_flux
    this.explode = 0.22; // 0..1
    this.yaw = -0.62;
    this.pitch = 0.38;
    this.zoom = 1.0;

    this.project = null;
    this.result = null;
    this.derived = null;

    this._dragging = false;
    this._lastX = 0;
    this._lastY = 0;

    this._bindEvents();
    this.resize();
  }

  _bindEvents() {
    this.canvas.addEventListener('pointerdown', (e) => {
      if (this.mode === 'plate_2d' || this.mode === 'flow_pass') return;
      this._dragging = true;
      this._lastX = e.clientX;
      this._lastY = e.clientY;
      this.canvas.setPointerCapture(e.pointerId);
    });
    this.canvas.addEventListener('pointermove', (e) => {
      if (!this._dragging) return;
      const dx = e.clientX - this._lastX;
      const dy = e.clientY - this._lastY;
      this._lastX = e.clientX;
      this._lastY = e.clientY;
      this.yaw += dx * 0.0085;
      this.pitch = Math.max(-1.35, Math.min(1.35, this.pitch + dy * 0.0075));
      this.render();
    });
    const endDrag = () => { this._dragging = false; };
    this.canvas.addEventListener('pointerup', endDrag);
    this.canvas.addEventListener('pointercancel', endDrag);
    this.canvas.addEventListener('wheel', (e) => {
      if (this.mode === 'plate_2d' || this.mode === 'flow_pass') return;
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.09 : 0.92;
      this.zoom = Math.max(0.45, Math.min(2.6, this.zoom * factor));
      this.render();
    }, { passive: false });

    new ResizeObserver(() => this.resize()).observe(this.canvas.parentElement);
  }

  resize() {
    const rect = this.canvas.parentElement.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    this.w = Math.max(320, rect.width);
    this.h = Math.max(300, rect.height);
    this.canvas.width = Math.round(this.w * dpr);
    this.canvas.height = Math.round(this.h * dpr);
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.render();
  }

  setState({ project, result, derived }) {
    if (project !== undefined) this.project = project;
    if (result !== undefined) this.result = result;
    if (derived !== undefined) this.derived = derived;
    this.render();
  }

  setMode(mode) {
    this.mode = mode;
    if (this.stageEl) {
      this.stageEl.classList.toggle('light-stage', mode === 'plate_2d' || mode === 'flow_pass');
    }
    this.render();
  }

  setColorMode(cm) {
    this.colorMode = cm;
    this.render();
  }

  setExplode(val) {
    this.explode = Math.max(0, Math.min(1, val));
    this.render();
  }

  resetCamera(preset = 'iso') {
    if (preset === 'iso') {
      this.yaw = -0.62;
      this.pitch = 0.36;
      this.zoom = 1.0;
    } else if (preset === 'front') {
      this.yaw = 0.0;
      this.pitch = 0.05;
      this.zoom = 1.05;
    } else if (preset === 'side') {
      this.yaw = Math.PI / 2 - 0.08;
      this.pitch = 0.14;
      this.zoom = 1.05;
    }
    this.render();
  }

  _proj(x, y, z, scale, cx, cy) {
    const cyaw = Math.cos(this.yaw), syaw = Math.sin(this.yaw);
    const cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
    const x1 = x * cyaw + z * syaw;
    const z1 = -x * syaw + z * cyaw;
    const y2 = y * cp - z1 * sp;
    const z2 = y * sp + z1 * cp;
    const persp = 4.6 / (4.6 - z2 * 0.25);
    return {
      x: cx + x1 * scale * persp,
      y: cy - y2 * scale * persp,
      z: z2,
      s: scale * persp,
    };
  }

  _colorRampRGB(t, palette = 'thermal') {
    const u = Math.max(0, Math.min(1, t));
    if (palette === 'hot') {
      const r = Math.round(59 + 185 * u);
      const g = Math.round(130 - 80 * Math.abs(u - 0.5) * 1.4 + 45 * (1 - u));
      const b = Math.round(246 * (1 - u) + 38 * u);
      return [r, g, b];
    }
    if (palette === 'flux') {
      const r = Math.round(15 + 230 * u);
      const g = Math.round(118 + 90 * Math.sin(u * Math.PI));
      const b = Math.round(110 * (1 - u) + 25);
      return [r, g, b];
    }
    const r = Math.round(29 + 160 * u);
    const g = Math.round(78 + 145 * u);
    const b = Math.round(216 - 110 * u);
    return [r, g, b];
  }

  _colorRamp(t, palette = 'thermal') {
    const [r, g, b] = this._colorRampRGB(t, palette);
    return `rgb(${r},${g},${b})`;
  }

  _bandColorRGB(fracFromTop) {
    if (this.colorMode === 'structure' || !this.result || !this.result.segments || !this.result.segments.length) {
      return null;
    }
    const segs = this.result.segments;
    const idx = Math.min(segs.length - 1, Math.max(0, Math.floor(fracFromTop * segs.length)));
    const seg = segs[idx];
    if (this.colorMode === 'hot_temp') {
      const tMin = Math.min(...segs.map((s) => s.T_hot_C));
      const tMax = Math.max(...segs.map((s) => s.T_hot_C));
      const u = (seg.T_hot_C - tMin) / Math.max(1e-6, tMax - tMin);
      return this._colorRampRGB(u, 'hot');
    }
    if (this.colorMode === 'cold_temp') {
      const tMin = Math.min(...segs.map((s) => s.T_cold_C));
      const tMax = Math.max(...segs.map((s) => s.T_cold_C));
      const u = (seg.T_cold_C - tMin) / Math.max(1e-6, tMax - tMin);
      return this._colorRampRGB(u, 'cold');
    }
    if (this.colorMode === 'heat_flux') {
      const qMin = Math.min(...segs.map((s) => s.q_flux_kW_m2 ?? 0));
      const qMax = Math.max(...segs.map((s) => s.q_flux_kW_m2 ?? 0));
      const u = ((seg.q_flux_kW_m2 ?? 0) - qMin) / Math.max(1e-6, qMax - qMin);
      return this._colorRampRGB(u, 'flux');
    }
    return null;
  }

  _bandColor(fracFromTop) {
    const rgb = this._bandColorRGB(fracFromTop);
    return rgb ? `rgb(${rgb[0]},${rgb[1]},${rgb[2]})` : null;
  }

  _drawPoly(pts, fill, stroke = null, lw = 1) {
    const ctx = this.ctx;
    ctx.beginPath();
    pts.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
    ctx.closePath();
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = lw;
      ctx.stroke();
    }
  }

  _drawBox3D(x0, x1, y0, y1, z0, z1, colors, scale, cx, cy) {
    const V = [
      [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
      [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ].map(([x, y, z]) => this._proj(x, y, z, scale, cx, cy));
    const faces = [
      { idx: [0, 1, 2, 3], c: colors.back || colors.side },
      { idx: [4, 5, 6, 7], c: colors.front },
      { idx: [0, 1, 5, 4], c: colors.bottom || colors.side },
      { idx: [3, 2, 6, 7], c: colors.top || colors.side },
      { idx: [0, 3, 7, 4], c: colors.side },
      { idx: [1, 2, 6, 5], c: colors.side2 || colors.side },
    ];
    faces.forEach((f) => {
      f.depth = f.idx.reduce((a, k) => a + V[k].z, 0) / 4;
    });
    faces.sort((a, b) => a.depth - b.depth);
    faces.forEach((f) => {
      this._drawPoly(f.idx.map((k) => V[k]), f.c, colors.stroke || 'rgba(15,23,42,0.35)', 0.9);
    });
  }

  _drawNozzle(x, y, zStart, zEnd, radius, color, label, scale, cx, cy) {
    const segs = 12;
    const ring0 = [];
    const ring1 = [];
    for (let i = 0; i < segs; i++) {
      const a = (i / segs) * Math.PI * 2;
      const dx = Math.cos(a) * radius;
      const dy = Math.sin(a) * radius;
      ring0.push(this._proj(x + dx, y + dy, zStart, scale, cx, cy));
      ring1.push(this._proj(x + dx, y + dy, zEnd, scale, cx, cy));
    }
    const quads = [];
    for (let i = 0; i < segs; i++) {
      const ni = (i + 1) % segs;
      const pts = [ring0[i], ring0[ni], ring1[ni], ring1[i]];
      const depth = pts.reduce((s, p) => s + p.z, 0) / 4;
      quads.push({ pts, depth, shade: 0.72 + 0.28 * Math.cos((i / segs) * Math.PI * 2 - 0.8) });
    }
    quads.sort((a, b) => a.depth - b.depth);
    quads.forEach((q) => {
      this._drawPoly(q.pts, color, 'rgba(15,23,42,0.28)', 0.6);
    });
    this._drawPoly(ring1, '#1e293b', color, 2.0);
    if (label) {
      const tip = this._proj(x, y, zEnd + (zEnd > zStart ? 0.14 : -0.14), scale, cx, cy);
      this.ctx.font = '700 11px "Segoe UI", sans-serif';
      this.ctx.fillStyle = '#f8fafc';
      this.ctx.textAlign = 'center';
      this.ctx.fillText(label, tip.x, tip.y);
    }
  }

  render() {
    const ctx = this.ctx;
    ctx.clearRect(0, 0, this.w, this.h);
    if (!this.project) return;

    if (this.mode === 'assembly_3d') this._renderAssembly3D();
    else if (this.mode === 'plate_3d') this._renderPlate3D();
    else if (this.mode === 'plate_2d') this._renderPlate2D();
    else if (this.mode === 'flow_pass') this._renderFlowPass();
  }

  _renderAssembly3D() {
    const ctx = this.ctx;
    const p = this.project.plate;
    const a = this.project.assembly;
    const isBrazed = a.exchanger_type === 'brazed';
    const aspect = Math.max(0.28, Math.min(0.85, p.W_p / Math.max(50, p.L_p)));
    const H = 1.95;
    const W = H * aspect;
    const baseDepth = Math.min(1.55, Math.max(0.32, (a.n_total * ((p.b_press || 2.0) * 1.4 + p.delta)) / Math.max(180, p.L_p) * 1.7));
    const depth = baseDepth * (1 + this.explode * 1.45);
    const scale = Math.min(this.w, this.h) * 0.31 * this.zoom;
    const cx = this.w * 0.5;
    const cy = this.h * 0.52;

    // Subtle floor grid
    ctx.strokeStyle = 'rgba(148,163,184,0.12)';
    ctx.lineWidth = 1;
    for (let g = -2; g <= 2; g += 0.5) {
      const a1 = this._proj(g, -H * 0.58, -1.6, scale, cx, cy);
      const a2 = this._proj(g, -H * 0.58, 1.6, scale, cx, cy);
      ctx.beginPath(); ctx.moveTo(a1.x, a1.y); ctx.lineTo(a2.x, a2.y); ctx.stroke();
    }

    const nShow = Math.min(26, Math.max(6, Math.round(a.n_total / (a.n_total > 40 ? 3 : 2))));
    const zStart = -depth / 2;
    const zEnd = depth / 2;
    const items = [];

    // Back frame / cover plate
    const coverThick = isBrazed ? 0.045 : 0.11;
    items.push({
      z: zStart - coverThick * 0.5,
      draw: () => this._drawBox3D(
        -W / 2 - (isBrazed ? 0.01 : 0.08), W / 2 + (isBrazed ? 0.01 : 0.08),
        -H / 2 - (isBrazed ? 0.01 : 0.08), H / 2 + (isBrazed ? 0.01 : 0.08),
        zStart - coverThick, zStart,
        isBrazed
          ? { front: '#94a3b8', side: '#64748b', side2: '#475569', top: '#cbd5e1', stroke: '#334155' }
          : { front: '#0f766e', side: '#115e59', side2: '#134e4a', top: '#14b8a6', stroke: '#042f2e' },
        scale, cx, cy
      ),
    });

    // Thermal plates stack
    const nBands = 7;
    const betaRad = ((p.beta || 45) * Math.PI) / 180;
    for (let i = 0; i < nShow; i++) {
      const frac = nShow === 1 ? 0.5 : i / (nShow - 1);
      const zp = zStart + 0.03 + frac * (depth - 0.06);
      const isHotFace = i % 2 === 0;
      items.push({
        z: zp,
        draw: () => {
          const hw = W / 2;
          const hh = H / 2;
          // Draw banded plate face
          for (let b = 0; b < nBands; b++) {
            const f0 = b / nBands;
            const f1 = (b + 1) / nBands;
            const yTop = hh - f0 * H;
            const yBot = hh - f1 * H;
            const cGrad = this._bandColor((f0 + f1) * 0.5);
            const fill = cGrad || (isHotFace ? 'rgba(203,213,225,0.92)' : 'rgba(148,163,184,0.90)');
            const pts = [
              this._proj(-hw, yTop, zp, scale, cx, cy),
              this._proj(hw, yTop, zp, scale, cx, cy),
              this._proj(hw, yBot, zp, scale, cx, cy),
              this._proj(-hw, yBot, zp, scale, cx, cy),
            ];
            this._drawPoly(pts, fill, null);
          }
          // Outline & gasket/braze rim
          const rim = [
            this._proj(-hw, hh, zp, scale, cx, cy),
            this._proj(hw, hh, zp, scale, cx, cy),
            this._proj(hw, -hh, zp, scale, cx, cy),
            this._proj(-hw, -hh, zp, scale, cx, cy),
          ];
          this._drawPoly(rim, null, isBrazed ? '#b45309' : '#0f172a', isBrazed ? 1.1 : 1.7);

          // Chevron grooves on front-most or exploded plates
          if (i === nShow - 1 || i === 0 || this.explode > 0.32) {
            ctx.strokeStyle = 'rgba(15,23,42,0.34)';
            ctx.lineWidth = 0.85;
            const dir = isHotFace ? 1 : -1;
            const slope = Math.tan(Math.max(0.35, Math.min(1.2, betaRad))) * 0.24 * dir;
            for (let k = -5; k <= 5; k++) {
              const ym = k * (H * 0.082);
              const pl = this._proj(-hw * 0.84, ym - slope, zp, scale, cx, cy);
              const pm = this._proj(0, ym + slope, zp, scale, cx, cy);
              const pr = this._proj(hw * 0.84, ym - slope, zp, scale, cx, cy);
              ctx.beginPath();
              ctx.moveTo(pl.x, pl.y); ctx.lineTo(pm.x, pm.y); ctx.lineTo(pr.x, pr.y);
              ctx.stroke();
            }
          }
        },
      });
    }

    // Front cover plate (semi-transparent when colorMode != structure)
    items.push({
      z: zEnd + coverThick * 0.5,
      draw: () => this._drawBox3D(
        -W / 2 - (isBrazed ? 0.01 : 0.08), W / 2 + (isBrazed ? 0.01 : 0.08),
        -H / 2 - (isBrazed ? 0.01 : 0.08), H / 2 + (isBrazed ? 0.01 : 0.08),
        zEnd, zEnd + coverThick,
        isBrazed
          ? { front: this.colorMode === 'structure' ? '#cbd5e1' : 'rgba(203,213,225,0.22)', side: '#64748b', side2: '#475569', top: '#e2e8f0', stroke: '#334155' }
          : { front: this.colorMode === 'structure' ? '#0d9488' : 'rgba(13,148,136,0.22)', side: '#115e59', side2: '#0f766e', top: '#2dd4bf', stroke: '#042f2e' },
        scale, cx, cy
      ),
    });

    // GPHE Tie rods
    if (!isBrazed) {
      const rodPts = [
        [-W / 2 - 0.04, H / 2 + 0.04],
        [W / 2 + 0.04, H / 2 + 0.04],
        [-W / 2 - 0.04, -H / 2 - 0.04],
        [W / 2 + 0.04, -H / 2 - 0.04],
      ];
      rodPts.forEach(([rx, ry]) => {
        items.push({
          z: 0,
          draw: () => {
            const p0 = this._proj(rx, ry, zStart - 0.22, scale, cx, cy);
            const p1 = this._proj(rx, ry, zEnd + 0.22, scale, cx, cy);
            ctx.strokeStyle = '#94a3b8';
            ctx.lineWidth = 3.2;
            ctx.beginPath(); ctx.moveTo(p0.x, p0.y); ctx.lineTo(p1.x, p1.y); ctx.stroke();
          },
        });
      });
    }

    // 4 Corner Nozzles (U or Z layout) — unified with resolve_flow_directions & non-overlapping even-pass covers (P1-2, P2-4)
    const isZ = (this.project.passes.nozzle_layout || 'U') === 'Z';
    const px = W * 0.31;
    const py = H * 0.38;
    const nr = Math.min(W * 0.14, 0.11);
    const nLen = 0.24;
    const arr = this.project.passes.arrangement || 'counter';
    const nph = Math.max(1, parseInt(this.project.passes.n_pass_hot || 1, 10));
    const npc = Math.max(1, parseInt(this.project.passes.n_pass_cold || 1, 10));
    const hDir = a.hot_flow_dir === 'up' ? 'up' : 'down';
    const sH0 = hDir === 'up' ? 1 : -1;
    const sC0Expected = (arr === 'parallel')
      ? sH0
      : (-sH0 * (((npc - 1) % 2 === 0) ? 1 : -1));
    const cDir = (a.orientation !== 'horizontal')
      ? (sC0Expected > 0 ? 'up' : 'down')
      : (a.cold_flow_dir === 'down' ? 'down' : 'up');
    const hotInY = hDir === 'down' ? py : -py;
    const hotOutY = (nph % 2 === 1) ? -hotInY : hotInY;
    const coldInY = cDir === 'down' ? py : -py;
    const coldOutY = (npc % 2 === 1) ? -coldInY : coldInY;
    const zFront0 = zEnd + coverThick;
    const zFront1 = zEnd + coverThick + nLen;
    const zRear0 = zStart - coverThick;
    const zRear1 = zStart - coverThick - nLen;
    // Odd pass exits opposite height (front for U, rear for Z); even pass exits same height on opposite cover plate
    const hotInFront = true;
    const hotOutFront = (nph % 2 === 1) ? (!isZ) : false;
    let coldInFront = true;
    let coldOutFront = (npc % 2 === 1) ? (!isZ) : false;
    if (arr !== 'parallel' && npc % 2 === 0) {
      // Counterflow even cold pass: cold enters rear pass 0 and exits front last pass facing hot inlet
      coldInFront = false;
      coldOutFront = true;
    }
    const nozzles = [
      { x: -px, y: hotInY, z0: hotInFront ? zFront0 : zRear0, z1: hotInFront ? zFront1 : zRear1, c: '#ef4444', lbl: 'H-in' },
      { x: -px, y: hotOutY, z0: hotOutFront ? zFront0 : zRear0, z1: hotOutFront ? zFront1 : zRear1, c: '#f97316', lbl: 'H-out' },
      { x: px, y: coldInY, z0: coldInFront ? zFront0 : zRear0, z1: coldInFront ? zFront1 : zRear1, c: '#2563eb', lbl: 'C-in' },
      { x: px, y: coldOutY, z0: coldOutFront ? zFront0 : zRear0, z1: coldOutFront ? zFront1 : zRear1, c: '#38bdf8', lbl: 'C-out' },
    ];
    nozzles.forEach((n) => {
      items.push({
        z: (n.z0 + n.z1) * 0.5,
        draw: () => this._drawNozzle(n.x, n.y, n.z0, n.z1, nr, n.c, n.lbl, scale, cx, cy),
      });
    });

    // Sort by camera Z
    items.sort((u, v) => {
      const pu = this._proj(0, 0, u.z, scale, cx, cy).z;
      const pv = this._proj(0, 0, v.z, scale, cx, cy).z;
      return pu - pv;
    });
    items.forEach((it) => it.draw());

    // Color legend if thermal mode
    if (this.colorMode !== 'structure' && this.result && this.result.segments) {
      this._drawColorbar();
    }

    if (this.hudEl) {
      const typ = isBrazed ? '钎焊式 BPHE' : '可拆垫片式 GPHE';
      const L_b = this.derived ? `${this.derived.bundle_length_mm} mm` : '-';
      this.hudEl.textContent = `${typ} | ${p.name} | N=${a.n_total}片 | 板束厚 ${L_b} | ${this.project.passes.nozzle_layout}型接管 | 拖拽旋转 · 滚轮缩放`;
    }
  }

  _drawColorbar() {
    const ctx = this.ctx;
    const x = this.w - 38;
    const y = 26;
    const h = 150;
    const w = 14;
    const segs = this.result.segments;
    let vmin = 0, vmax = 1, unit = '', pal = 'hot';
    if (this.colorMode === 'hot_temp') {
      vmin = Math.min(...segs.map((s) => s.T_hot_C));
      vmax = Math.max(...segs.map((s) => s.T_hot_C));
      unit = '°C (热)';
      pal = 'hot';
    } else if (this.colorMode === 'cold_temp') {
      vmin = Math.min(...segs.map((s) => s.T_cold_C));
      vmax = Math.max(...segs.map((s) => s.T_cold_C));
      unit = '°C (冷)';
      pal = 'cold';
    } else {
      vmin = Math.min(...segs.map((s) => s.q_flux_kW_m2 ?? 0));
      vmax = Math.max(...segs.map((s) => s.q_flux_kW_m2 ?? 0));
      unit = 'kW/m²';
      pal = 'flux';
    }
    for (let i = 0; i < h; i++) {
      ctx.fillStyle = this._colorRamp(1 - i / h, pal);
      ctx.fillRect(x, y + i, w, 1.5);
    }
    ctx.strokeStyle = '#94a3b8';
    ctx.strokeRect(x, y, w, h);
    ctx.fillStyle = '#f8fafc';
    ctx.font = '600 10.5px "Consolas", monospace';
    ctx.textAlign = 'right';
    ctx.fillText(`${vmax.toFixed(1)} ${unit}`, x - 6, y + 8);
    ctx.fillText(`${((vmax + vmin) / 2).toFixed(1)}`, x - 6, y + h / 2 + 4);
    ctx.fillText(`${vmin.toFixed(1)}`, x - 6, y + h);
  }

  _plateEnvelope(xMm, yMm, geom) {
    const { W_mm, w_edge_mm, r_port_mm, py_mm } = geom;
    const corrHalfY = geom.corrHalfY ?? Math.max(15, py_mm - r_port_mm - 4.0);
    const distEdgeX = (W_mm * 0.5 - w_edge_mm) - Math.abs(xMm);
    const distEdgeY = corrHalfY - Math.abs(yMm);
    if (distEdgeX <= 0 || distEdgeY <= 0) return 0;
    const taper = Math.max(4.0, Math.min(18.0, W_mm * 0.06));
    let env = Math.min(1, distEdgeX / taper) * Math.min(1, distEdgeY / taper);
    if (Array.isArray(geom.portsMm)) {
      const portLandMm = geom.portLandMm ?? Math.max(4.0, Math.min(14.0, r_port_mm * 0.35));
      for (let k = 0; k < geom.portsMm.length; k++) {
        const dp = Math.hypot(xMm - geom.portsMm[k].x, yMm - geom.portsMm[k].y) - r_port_mm;
        if (dp <= portLandMm * 0.45) return 0;
        if (dp < portLandMm) {
          const t = (dp - portLandMm * 0.45) / (portLandMm * 0.55);
          env *= t * t * (3 - 2 * t);
        }
      }
    }
    return env;
  }

  _plateSurfaceHeightMm(xMm, yMm, geom) {
    const env = this._plateEnvelope(xMm, yMm, geom);
    if (env <= 0) return 0;
    const { b_press_mm, pitch_mm, betaRad } = geom;
    const cosB = geom.cosB ?? Math.cos(betaRad);
    const sinB = geom.sinB ?? Math.sin(betaRad);
    // Exact flow-axis convention: ridge tangent dx/dy = tan(beta), normal wavelength = pitch_mm (R7-12)
    const phase = (2 * Math.PI * (Math.abs(xMm) * cosB - yMm * sinB)) / pitch_mm;
    return 0.5 * b_press_mm * Math.sin(phase) * env;
  }

  _renderPlate3D() {
    const p = this.project.plate || {};
    const L_mm = Math.max(50, Number(p.L_p) || 526);
    const W_mm = Math.max(20, Number(p.W_p) || 246);
    const b_press_mm = Math.max(0.2, Number(p.b_press) || 2.0);
    const delta_mm = Math.max(0.2, Number(p.delta) || 0.4);
    const pitch_mm = Math.max(2.0, Number(p.pitch) || 7.5);
    const D_port_mm = Math.max(4.0, Number(p.D_port) || 54.0);
    const w_edge_mm = Math.max(1.0, Number(p.w_edge) || 3.5);
    const rawBeta = Number(p.beta) || 45;
    const conv = String(p.angle_convention || 'flow_axis').trim().toLowerCase();
    const betaFlowDeg = Math.max(10, Math.min(80, conv === 'horizontal' ? (90 - rawBeta) : rawBeta));
    const betaRad = (betaFlowDeg * Math.PI) / 180;
    const cosB = Math.cos(betaRad);
    const sinB = Math.sin(betaRad);

    // True port radius in mm; use datasheet Lv/Lh when provided, else physically bounded estimate
    const r_port_mm = Math.min(0.5 * D_port_mm, Math.max(2.0, W_mm * 0.45 - w_edge_mm));
    const hasMeasuredPorts = Number(p.L_v_port) > 0 && Number(p.L_h_port) > 0;
    const px_mm = hasMeasuredPorts
      ? Math.min(W_mm * 0.5 - r_port_mm - 1.0, 0.5 * Number(p.L_h_port))
      : Math.max(r_port_mm + 2.0, Math.min(W_mm * 0.5 - r_port_mm - w_edge_mm, W_mm * 0.28));
    const py_mm = hasMeasuredPorts
      ? Math.min(L_mm * 0.5 - r_port_mm - 1.0, 0.5 * Number(p.L_v_port))
      : Math.max(r_port_mm + 2.0, Math.min(L_mm * 0.5 - r_port_mm - w_edge_mm, L_mm * 0.40));

    const portsMm = [
      { x: -px_mm, y: py_mm, rgb: [239, 68, 68], c: '#ef4444' },    // Hot inlet (red)
      { x: -px_mm, y: -py_mm, rgb: [249, 115, 22], c: '#f97316' },  // Hot outlet (orange)
      { x: px_mm, y: -py_mm, rgb: [37, 99, 235], c: '#2563eb' },    // Cold inlet (deep blue)
      { x: px_mm, y: py_mm, rgb: [56, 189, 248], c: '#38bdf8' },    // Cold outlet (sky blue)
    ];

    const corrHalfY = Math.max(15, py_mm - r_port_mm - 4.0);
    const portLandMm = Math.max(4.0, Math.min(14.0, r_port_mm * 0.35));
    const collarWidthMm = Math.max(2.2, Math.min(6.0, r_port_mm * 0.14));
    const geom = {
      L_mm, W_mm, b_press_mm, pitch_mm, betaRad, cosB, sinB,
      w_edge_mm, r_port_mm, py_mm, corrHalfY, portsMm, portLandMm,
    };

    // Uniform mm -> world scale; moderate Z relief exaggeration so corrugation & wall thickness read clearly
    const mmToWorld = 2.0 / Math.max(L_mm, W_mm);
    const zExag = 3.2;
    const halfThickMm = Math.max(0.45, delta_mm * 0.65);

    // Camera auto-fit from exact 8-corner 3D bounding box so the plate never clips at zoom=1.0
    const zBoundMm = (0.5 * b_press_mm + halfThickMm) * zExag;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    const signs = [-1, 1];
    for (let i = 0; i < 2; i++) {
      for (let j = 0; j < 2; j++) {
        for (let k = 0; k < 2; k++) {
          const q = this._proj(
            signs[i] * W_mm * 0.5 * mmToWorld,
            signs[j] * L_mm * 0.5 * mmToWorld,
            signs[k] * zBoundMm * mmToWorld,
            1.0, 0.0, 0.0,
          );
          if (q.x < minX) minX = q.x;
          if (q.x > maxX) maxX = q.x;
          if (q.y < minY) minY = q.y;
          if (q.y > maxY) maxY = q.y;
        }
      }
    }
    const hudReserve = 34;
    const availW = Math.max(120, this.w - 48);
    const availH = Math.max(120, this.h - hudReserve - 36);
    const spanX = Math.max(0.05, maxX - minX);
    const spanY = Math.max(0.05, maxY - minY);
    const fitScale = Math.min(availW / spanX, availH / spanY);
    const scale = fitScale * this.zoom;
    const cx = this.w * 0.5 - 0.5 * (minX + maxX) * scale;
    const cy = (this.h - hudReserve) * 0.5 - 0.5 * (minY + maxY) * scale;

    // Headless Node test fallback (no DOM document/canvas context): emit projected quads & port rings via _drawPoly
    if (typeof document === 'undefined' || !this.ctx) {
      const lambdaX = pitch_mm / Math.max(cosB, 0.2);
      const lambdaY = pitch_mm / Math.max(sinB, 0.2);
      const hnx = Math.max(16, Math.min(40, Math.ceil((W_mm / lambdaX) * 2.0)));
      const hny = Math.max(28, Math.min(84, Math.ceil((L_mm / lambdaY) * 2.0)));
      const toW = (xMm, yMm, zMm) => this._proj(xMm * mmToWorld, yMm * mmToWorld, zMm * mmToWorld * zExag, scale, cx, cy);
      for (let iy = 0; iy < hny; iy++) {
        const y0 = -L_mm * 0.5 + (iy / hny) * L_mm;
        const y1 = -L_mm * 0.5 + ((iy + 1) / hny) * L_mm;
        const ym = 0.5 * (y0 + y1);
        for (let ix = 0; ix < hnx; ix++) {
          const x0 = -W_mm * 0.5 + (ix / hnx) * W_mm;
          const x1 = -W_mm * 0.5 + ((ix + 1) / hnx) * W_mm;
          const xm = 0.5 * (x0 + x1);
          if (portsMm.some((pt) => Math.hypot(xm - pt.x, ym - pt.y) < r_port_mm * 0.92)) continue;
          const z00 = this._plateSurfaceHeightMm(x0, y0, geom);
          const z10 = this._plateSurfaceHeightMm(x1, y0, geom);
          const z11 = this._plateSurfaceHeightMm(x1, y1, geom);
          const z01 = this._plateSurfaceHeightMm(x0, y1, geom);
          this._drawPoly([toW(x0, y0, z00), toW(x1, y0, z10), toW(x1, y1, z11), toW(x0, y1, z01)], '#cbd5e1', null, 0);
        }
      }
      portsMm.forEach((pt) => {
        const ring = [];
        for (let i = 0; i < 24; i++) {
          const a = (i / 24) * Math.PI * 2;
          ring.push(toW(pt.x + Math.cos(a) * r_port_mm, pt.y + Math.sin(a) * r_port_mm, 0));
        }
        this._drawPoly(ring, null, pt.c, 2.0);
      });
      if (this.hudEl) {
        const portTag = hasMeasuredPorts ? '孔位:图纸实测' : '孔位:估算';
        const faceTag = (Math.cos(this.yaw) * Math.cos(this.pitch)) >= 0 ? '正面' : '背面';
        this.hudEl.textContent =
          `单片 3D (${faceTag}, Z浮雕×${zExag.toFixed(1)}) | ${L_mm}×${W_mm} mm | β=${betaFlowDeg}° | h=${b_press_mm} mm | P=${pitch_mm} mm | D_port=${D_port_mm} mm (${portTag})`;
      }
      return;
    }

    // Approximate mm per screen pixel for Nyquist anti-aliasing of ultra-fine pitches
    const mmPerPx = 1.0 / Math.max(mmToWorld * scale, 1e-6);
    const nyqT = Math.max(0, Math.min(1, (pitch_mm / Math.max(mmPerPx, 0.01) - 1.1) / 1.6));
    const waveAtten = nyqT * nyqT * (3 - 2 * nyqT);

    // Offscreen 1x CSS-pixel Z-buffer rasterizer (fast, crisp, zero WebGL/CDN dependency)
    const bufW = Math.max(1, Math.round(this.w));
    const bufH = Math.max(1, Math.round(this.h));
    if (!this._plateBufCanvas) {
      this._plateBufCanvas = document.createElement('canvas');
    }
    if (this._plateBufCanvas.width !== bufW || this._plateBufCanvas.height !== bufH) {
      this._plateBufCanvas.width = bufW;
      this._plateBufCanvas.height = bufH;
      this._plateBufCtx = this._plateBufCanvas.getContext('2d');
      this._plateZBuf = new Float32Array(bufW * bufH);
      this._plateImg = this._plateBufCtx.createImageData(bufW, bufH);
    }
    const zBuf = this._plateZBuf;
    const img = this._plateImg;
    const data = img.data;
    zBuf.fill(-1e9);
    data.fill(0);

    const cyaw = Math.cos(this.yaw), syaw = Math.sin(this.yaw);
    const cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);

    // View-space studio lights (normalized)
    const L1x = -0.38, L1y = 0.48, L1z = 0.79;
    const L2x = 0.54, L2y = -0.32, L2z = 0.78;
    const H1len = Math.hypot(L1x, L1y, L1z + 1.0);
    const H1x = L1x / H1len, H1y = L1y / H1len, H1z = (L1z + 1.0) / H1len;

    // Precompute thermal color LUT along plate height (256 bins) for zero allocation in pixel loop
    let thermalLut = null;
    if (this.colorMode !== 'structure' && this.result && this.result.segments && this.result.segments.length) {
      thermalLut = new Uint8Array(256 * 3);
      for (let i = 0; i < 256; i++) {
        const rgb = this._bandColorRGB(i / 255) || [180, 192, 206];
        thermalLut[i * 3] = rgb[0];
        thermalLut[i * 3 + 1] = rgb[1];
        thermalLut[i * 3 + 2] = rgb[2];
      }
    }

    const toScreen = (xMm, yMm, zMm) => {
      const q = this._proj(xMm * mmToWorld, yMm * mmToWorld, zMm * mmToWorld, scale, cx, cy);
      return { sx: q.x, sy: q.y, sz: q.z, xMm, yMm };
    };

    const twoPiOverP = (2 * Math.PI) / pitch_mm;
    const slopeAmpBase = 0.5 * b_press_mm * zExag * waveAtten * twoPiOverP;
    const halfL = L_mm * 0.5;
    const halfW = W_mm * 0.5;

    // Helper: rasterize one triangle on the front (sign=+1) or back (sign=-1) stamped plate surface
    const rasterPlateTri = (v0, v1, v2, isFront) => {
      const area = (v1.sx - v0.sx) * (v2.sy - v0.sy) - (v2.sx - v0.sx) * (v1.sy - v0.sy);
      if (Math.abs(area) < 1e-3) return;
      const invArea = 1.0 / area;
      const minPx = Math.max(0, Math.floor(Math.min(v0.sx, v1.sx, v2.sx)));
      const maxPx = Math.min(bufW - 1, Math.ceil(Math.max(v0.sx, v1.sx, v2.sx)));
      const minPy = Math.max(0, Math.floor(Math.min(v0.sy, v1.sy, v2.sy)));
      const maxPy = Math.min(bufH - 1, Math.ceil(Math.max(v0.sy, v1.sy, v2.sy)));
      if (minPx > maxPx || minPy > maxPy) return;

      const sgn = isFront ? 1.0 : -1.0;

      for (let py = minPy; py <= maxPy; py++) {
        const yP = py + 0.5;
        const rowOff = py * bufW;
        for (let px = minPx; px <= maxPx; px++) {
          const xP = px + 0.5;
          const w0 = ((v1.sx - xP) * (v2.sy - yP) - (v2.sx - xP) * (v1.sy - yP)) * invArea;
          if (w0 < -1e-4) continue;
          const w1 = ((v2.sx - xP) * (v0.sy - yP) - (v0.sx - xP) * (v2.sy - yP)) * invArea;
          if (w1 < -1e-4) continue;
          const w2 = 1.0 - w0 - w1;
          if (w2 < -1e-4) continue;

          const sz = w0 * v0.sz + w1 * v1.sz + w2 * v2.sz;
          const idx = rowOff + px;
          if (sz <= zBuf[idx]) continue;

          const xMm = w0 * v0.xMm + w1 * v1.xMm + w2 * v2.xMm;
          const yMm = w0 * v0.yMm + w1 * v1.yMm + w2 * v2.yMm;

          // Exact circular punch-through port cutout (discard pixels inside any corner port!)
          let collarIdx = -1;
          let collarRim = 0;
          let insidePort = false;
          for (let k = 0; k < 4; k++) {
            const d = Math.hypot(xMm - portsMm[k].x, yMm - portsMm[k].y);
            if (d < r_port_mm) {
              insidePort = true;
              break;
            }
            if (d <= r_port_mm + collarWidthMm) {
              collarIdx = k;
              collarRim = (d - r_port_mm) / collarWidthMm; // 0 at hole edge, 1 at outer collar edge
            }
          }
          if (insidePort) continue;

          // Exact per-pixel analytic chevron normal (zero mesh moire)
          const env = this._plateEnvelope(xMm, yMm, geom);
          let nx = 0, ny = 0, nz = sgn;
          let waveAO = 1.0;
          if (env > 0 && waveAtten > 0.01) {
            const ax = Math.abs(xMm);
            const phase = twoPiOverP * (ax * cosB - yMm * sinB);
            const cph = Math.cos(phase);
            const sph = Math.sin(phase);
            // Smooth V-spine transition across |xMm| < 1.6 mm
            const spineS = xMm >= 0
              ? Math.min(1.0, ax / 1.6)
              : -Math.min(1.0, ax / 1.6);
            const kSlope = slopeAmpBase * env * cph;
            const dzdx = kSlope * spineS * cosB;
            const dzdy = -kSlope * sinB;
            const nLen = Math.hypot(dzdx, dzdy, 1.0);
            nx = (-sgn * dzdx) / nLen;
            ny = (-sgn * dzdy) / nLen;
            nz = sgn / nLen;
            waveAO = 0.90 + 0.10 * sgn * sph * env;
          }

          // Rotate normal into view space
          const nx1 = nx * cyaw + nz * syaw;
          const nz1 = -nx * syaw + nz * cyaw;
          const ny2 = ny * cp - nz1 * sp;
          const nz2 = ny * sp + nz1 * cp;

          // Two-light Blinn-Phong metallic shading
          const d1 = Math.max(0, nx1 * L1x + ny2 * L1y + nz2 * L1z);
          const d2 = Math.max(0, nx1 * L2x + ny2 * L2y + nz2 * L2z);
          const diff = 0.72 * d1 + 0.28 * d2;
          const ndh = Math.max(0, nx1 * H1x + ny2 * H1y + nz2 * H1z);
          const spec = Math.pow(ndh, isFront ? 20 : 12) * (isFront ? 0.42 : 0.20);

          let br, bg, bb;
          if (collarIdx >= 0) {
            // High-contrast collar ring around punched port (thin dark inner/outer hairline)
            if (collarRim < 0.16 || collarRim > 0.86) {
              br = 30; bg = 41; bb = 59;
            } else {
              const cr = portsMm[collarIdx].rgb;
              br = cr[0]; bg = cr[1]; bb = cr[2];
            }
          } else if (thermalLut) {
            const bin = Math.max(0, Math.min(255, Math.round(((halfL - yMm) / L_mm) * 255)));
            br = thermalLut[bin * 3];
            bg = thermalLut[bin * 3 + 1];
            bb = thermalLut[bin * 3 + 2];
          } else {
            // Distinct stainless steel front vs slightly warmer/darker stamped reverse back face
            const isBorder = Math.abs(xMm) > halfW - w_edge_mm * 1.15 || Math.abs(yMm) > halfL - w_edge_mm * 1.15;
            if (isFront) {
              br = isBorder ? 156 : 194;
              bg = isBorder ? 168 : 206;
              bb = isBorder ? 184 : 220;
            } else {
              br = isBorder ? 132 : 162;
              bg = isBorder ? 138 : 166;
              bb = isBorder ? 148 : 176;
            }
          }

          const lit = (0.44 + 0.64 * diff) * waveAO;
          const specAdd = spec * (thermalLut ? 82 : 115);
          const off = idx * 4;
          data[off] = Math.max(0, Math.min(255, Math.round(br * lit + specAdd)));
          data[off + 1] = Math.max(0, Math.min(255, Math.round(bg * lit + specAdd)));
          data[off + 2] = Math.max(0, Math.min(255, Math.round(bb * lit + specAdd)));
          data[off + 3] = 255;
          zBuf[idx] = sz;
        }
      }
    };

    // Helper: rasterize flat-shaded solid 3D wall triangle (plate outer rim & inner port cylinder bore)
    const rasterWallTri = (v0, v1, v2, nx, ny, nz, baseRgb) => {
      const area = (v1.sx - v0.sx) * (v2.sy - v0.sy) - (v2.sx - v0.sx) * (v1.sy - v0.sy);
      if (Math.abs(area) < 1e-4) return;
      const invArea = 1.0 / area;
      const minPx = Math.max(0, Math.floor(Math.min(v0.sx, v1.sx, v2.sx)));
      const maxPx = Math.min(bufW - 1, Math.ceil(Math.max(v0.sx, v1.sx, v2.sx)));
      const minPy = Math.max(0, Math.floor(Math.min(v0.sy, v1.sy, v2.sy)));
      const maxPy = Math.min(bufH - 1, Math.ceil(Math.max(v0.sy, v1.sy, v2.sy)));
      if (minPx > maxPx || minPy > maxPy) return;

      const nx1 = nx * cyaw + nz * syaw;
      const nz1 = -nx * syaw + nz * cyaw;
      const ny2 = ny * cp - nz1 * sp;
      const nz2 = ny * sp + nz1 * cp;
      const diff = 0.72 * Math.max(0, Math.abs(nx1 * L1x + ny2 * L1y + nz2 * L1z))
                 + 0.28 * Math.max(0, Math.abs(nx1 * L2x + ny2 * L2y + nz2 * L2z));
      const lit = 0.40 + 0.65 * diff;
      const rr = Math.max(0, Math.min(255, Math.round(baseRgb[0] * lit)));
      const gg = Math.max(0, Math.min(255, Math.round(baseRgb[1] * lit)));
      const bb = Math.max(0, Math.min(255, Math.round(baseRgb[2] * lit)));

      for (let py = minPy; py <= maxPy; py++) {
        const yP = py + 0.5;
        const rowOff = py * bufW;
        for (let px = minPx; px <= maxPx; px++) {
          const xP = px + 0.5;
          const w0 = ((v1.sx - xP) * (v2.sy - yP) - (v2.sx - xP) * (v1.sy - yP)) * invArea;
          if (w0 < -1e-4) continue;
          const w1 = ((v2.sx - xP) * (v0.sy - yP) - (v0.sx - xP) * (v2.sy - yP)) * invArea;
          if (w1 < -1e-4) continue;
          const w2 = 1.0 - w0 - w1;
          if (w2 < -1e-4) continue;
          const sz = w0 * v0.sz + w1 * v1.sz + w2 * v2.sz;
          const idx = rowOff + px;
          if (sz <= zBuf[idx]) continue;
          const off = idx * 4;
          data[off] = rr;
          data[off + 1] = gg;
          data[off + 2] = bb;
          data[off + 3] = 255;
          zBuf[idx] = sz;
        }
      }
    };

    // 1. Build physical 3D surface grid (front + back faces; gate coarse vertex wave displacement
    //    by vertex spacing to avoid oblique mesh-aliasing ripple on fine pitches while keeping exact per-pixel normals)
    const nx = 30;
    const ny = 60;
    const gridStepMm = Math.max(W_mm / nx, L_mm / ny);
    const meshNyqT = Math.max(0, Math.min(1, (pitch_mm / Math.max(gridStepMm, 0.1) - 1.5) / 1.5));
    const meshWaveAtten = meshNyqT * meshNyqT * (3 - 2 * meshNyqT);
    const frontVerts = new Array((ny + 1) * (nx + 1));
    const backVerts = new Array((ny + 1) * (nx + 1));
    for (let iy = 0; iy <= ny; iy++) {
      const yMm = -halfL + (iy / ny) * L_mm;
      for (let ix = 0; ix <= nx; ix++) {
        const xMm = -halfW + (ix / nx) * W_mm;
        const zWave = meshWaveAtten > 0.01
          ? this._plateSurfaceHeightMm(xMm, yMm, geom) * zExag * meshWaveAtten
          : 0.0;
        const k = iy * (nx + 1) + ix;
        frontVerts[k] = toScreen(xMm, yMm, zWave + halfThickMm * zExag);
        backVerts[k] = toScreen(xMm, yMm, zWave - halfThickMm * zExag);
      }
    }

    for (let iy = 0; iy < ny; iy++) {
      for (let ix = 0; ix < nx; ix++) {
        const k00 = iy * (nx + 1) + ix;
        const k10 = k00 + 1;
        const k01 = k00 + (nx + 1);
        const k11 = k01 + 1;
        rasterPlateTri(frontVerts[k00], frontVerts[k10], frontVerts[k11], true);
        rasterPlateTri(frontVerts[k00], frontVerts[k11], frontVerts[k01], true);
        rasterPlateTri(backVerts[k00], backVerts[k11], backVerts[k10], false);
        rasterPlateTri(backVerts[k00], backVerts[k01], backVerts[k11], false);
      }
    }

    // 2. Solid 3D outer perimeter thickness rim (eliminates paper-thin edge artifacts)
    const rimRgb = [138, 150, 166];
    for (let ix = 0; ix < nx; ix++) {
      // Bottom edge (iy = 0, normal -Y) & Top edge (iy = ny, normal +Y)
      const b0 = ix, b1 = ix + 1;
      rasterWallTri(frontVerts[b0], frontVerts[b1], backVerts[b1], 0, -1, 0, rimRgb);
      rasterWallTri(frontVerts[b0], backVerts[b1], backVerts[b0], 0, -1, 0, rimRgb);
      const t0 = ny * (nx + 1) + ix, t1 = t0 + 1;
      rasterWallTri(frontVerts[t0], backVerts[t1], frontVerts[t1], 0, 1, 0, rimRgb);
      rasterWallTri(frontVerts[t0], backVerts[t0], backVerts[t1], 0, 1, 0, rimRgb);
    }
    for (let iy = 0; iy < ny; iy++) {
      // Left edge (ix = 0, normal -X) & Right edge (ix = nx, normal +X)
      const l0 = iy * (nx + 1), l1 = (iy + 1) * (nx + 1);
      rasterWallTri(frontVerts[l0], backVerts[l1], frontVerts[l1], -1, 0, 0, rimRgb);
      rasterWallTri(frontVerts[l0], backVerts[l0], backVerts[l1], -1, 0, 0, rimRgb);
      const r0 = l0 + nx, r1 = l1 + nx;
      rasterWallTri(frontVerts[r0], frontVerts[r1], backVerts[r1], 1, 0, 0, rimRgb);
      rasterWallTri(frontVerts[r0], backVerts[r1], backVerts[r0], 1, 0, 0, rimRgb);
    }

    // 3. True 3D cylindrical inner bore walls for all 4 punched-through corner ports
    const boreSegs = 28;
    const zF = halfThickMm * zExag;
    const zB = -halfThickMm * zExag;
    const boreRgb = [108, 122, 140];
    for (let k = 0; k < 4; k++) {
      const pt = portsMm[k];
      for (let i = 0; i < boreSegs; i++) {
        const a0 = (i / boreSegs) * Math.PI * 2;
        const a1 = ((i + 1) / boreSegs) * Math.PI * 2;
        const am = 0.5 * (a0 + a1);
        const x0 = pt.x + Math.cos(a0) * r_port_mm;
        const y0 = pt.y + Math.sin(a0) * r_port_mm;
        const x1 = pt.x + Math.cos(a1) * r_port_mm;
        const y1 = pt.y + Math.sin(a1) * r_port_mm;
        const f0 = toScreen(x0, y0, zF);
        const f1 = toScreen(x1, y1, zF);
        const b0 = toScreen(x0, y0, zB);
        const b1 = toScreen(x1, y1, zB);
        // Inner bore normal points radially inward toward hole axis
        const bnx = -Math.cos(am), bny = -Math.sin(am);
        rasterWallTri(f0, f1, b1, bnx, bny, 0, boreRgb);
        rasterWallTri(f0, b1, b0, bnx, bny, 0, boreRgb);
      }
    }

    this._plateBufCtx.putImageData(img, 0, 0);
    this.ctx.drawImage(this._plateBufCanvas, 0, 0, this.w, this.h);

    if (this.colorMode !== 'structure' && this.result && this.result.segments && this.result.segments.length) {
      this._drawColorbar();
    }

    if (this.hudEl) {
      const portTag = hasMeasuredPorts ? '孔位:图纸实测' : '孔位:估算';
      const facingZ = cyaw * cp;
      const faceTag = facingZ >= 0 ? '正面' : '背面';
      this.hudEl.textContent =
        `单片 3D (${faceTag}, Z浮雕×${zExag.toFixed(1)}) | ${L_mm}×${W_mm} mm | β=${betaFlowDeg}° | h=${b_press_mm} mm | P=${pitch_mm} mm | D_port=${D_port_mm} mm (${portTag})`;
    }
  }

  _renderPlate2D() {
    const ctx = this.ctx;
    const p = this.project.plate;
    const a = this.project.assembly;
    const d = this.derived || {};
    const isBrazed = a.exchanger_type === 'brazed';

    const pad = 68;
    const maxH = this.h - pad * 2;
    const maxW = this.w * 0.48;
    const aspect = Math.max(0.25, Math.min(0.85, p.W_p / Math.max(50, p.L_p)));
    let ph = maxH;
    let pw = ph * aspect;
    if (pw > maxW) { pw = maxW; ph = pw / aspect; }
    const x0 = this.w * 0.34 - pw / 2;
    const y0 = (this.h - ph) / 2;

    // Plate body
    ctx.fillStyle = '#f1f5f9';
    ctx.strokeStyle = isBrazed ? '#b45309' : '#0f172a';
    ctx.lineWidth = isBrazed ? 2.2 : 3.2;
    ctx.beginPath();
    ctx.roundRect(x0, y0, pw, ph, 12);
    ctx.fill();
    ctx.stroke();

    // Inner heat-transfer corrugated zone
    const marginX = pw * Math.min(0.14, (p.w_edge || 4) / Math.max(50, p.W_p) * 1.4 + 0.05);
    const portR = Math.max(8, Math.min(pw * 0.16, (p.D_port / Math.max(50, p.W_p)) * pw * 0.5));
    const zTop = y0 + portR * 2.4;
    const zBot = y0 + ph - portR * 2.4;
    const zH = Math.max(40, zBot - zTop);

    ctx.save();
    ctx.beginPath();
    ctx.rect(x0 + marginX, zTop, pw - marginX * 2, zH);
    ctx.clip();
    ctx.fillStyle = '#e2e8f0';
    ctx.fillRect(x0 + marginX, zTop, pw - marginX * 2, zH);

    // Draw accurate tan(beta) chevron stripes
    const betaRad = ((p.beta || 45) * Math.PI) / 180;
    const step = Math.max(7, Math.min(18, (p.pitch / Math.max(100, p.L_p)) * ph * 2.2));
    const halfW = (pw - marginX * 2) / 2;
    const dy = halfW / Math.tan(Math.max(0.25, Math.min(1.35, betaRad)));
    ctx.strokeStyle = '#0f766e';
    ctx.lineWidth = 1.2;
    for (let y = zTop - Math.abs(dy); y < zBot + Math.abs(dy); y += step) {
      ctx.beginPath();
      ctx.moveTo(x0 + marginX, y + dy);
      ctx.lineTo(x0 + pw / 2, y);
      ctx.lineTo(x0 + pw - marginX, y + dy);
      ctx.stroke();
    }
    ctx.restore();

    ctx.strokeStyle = '#64748b';
    ctx.lineWidth = 1;
    ctx.strokeRect(x0 + marginX, zTop, pw - marginX * 2, zH);

    // 4 Corner Ports
    const portCoords = [
      { x: x0 + pw * 0.27, y: y0 + portR * 1.25, c: '#dc2626', lbl: 'H1' },
      { x: x0 + pw * 0.27, y: y0 + ph - portR * 1.25, c: '#ea580c', lbl: 'H2' },
      { x: x0 + pw * 0.73, y: y0 + ph - portR * 1.25, c: '#2563eb', lbl: 'C1' },
      { x: x0 + pw * 0.73, y: y0 + portR * 1.25, c: '#0284c7', lbl: 'C2' },
    ];
    portCoords.forEach((pt) => {
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, portR, 0, Math.PI * 2);
      ctx.fillStyle = '#fff';
      ctx.fill();
      ctx.lineWidth = 2.5;
      ctx.strokeStyle = pt.c;
      ctx.stroke();
      ctx.fillStyle = pt.c;
      ctx.font = '700 11px "Segoe UI", sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(pt.lbl, pt.x, pt.y);
    });

    // Dimension lines
    const dimLine = (ax, ay, bx, by, text) => {
      ctx.strokeStyle = '#334155';
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke();
      ctx.fillStyle = '#0f172a';
      ctx.font = '600 11.5px "Consolas", monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(text, (ax + bx) / 2, (ay + by) / 2 - 9);
    };
    dimLine(x0, y0 - 22, x0 + pw, y0 - 22, `W_p = ${p.W_p} mm`);
    // Left vertical L_p
    ctx.strokeStyle = '#334155';
    ctx.beginPath(); ctx.moveTo(x0 - 26, y0); ctx.lineTo(x0 - 26, y0 + ph); ctx.stroke();
    ctx.save();
    ctx.translate(x0 - 38, y0 + ph / 2);
    ctx.rotate(-Math.PI / 2);
    ctx.fillStyle = '#0f172a';
    ctx.font = '600 11.5px "Consolas", monospace';
    ctx.textAlign = 'center';
    ctx.fillText(`L_p = ${p.L_p} mm (L_eff = ${d.L_eff_mm || '-'} mm)`, 0, 0);
    ctx.restore();

    // Right side engineering callout card
    const sx = Math.max(x0 + pw + 42, this.w * 0.56);
    const sy = y0 + 10;
    const sw = Math.min(320, this.w - sx - 20);
    ctx.fillStyle = '#ffffff';
    ctx.strokeStyle = '#cbd5e1';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.roundRect(sx, sy, sw, 286, 8);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = '#0f766e';
    ctx.font = '700 13px "Segoe UI", sans-serif';
    ctx.textAlign = 'left';
    ctx.fillText(`工程几何参数表 · ${p.name}`, sx + 14, sy + 24);

    const specs = [
      ['换热器类型', isBrazed ? '钎焊式 BPHE' : '可拆垫片式 GPHE'],
      ['外形 L_p × W_p', `${p.L_p} × ${p.W_p} mm`],
      ['主区 L_eff × W_eff', `${d.L_eff_mm || '-'} × ${d.W_eff_mm || '-'} mm`],
      ['沿程流路 L_flow / 口径', `${d.L_flow_mm || d.L_eff_mm || '-'} mm (${d.area_model === 'bphe_port_net' ? '含角孔带' : '主区'})`],
      ['角孔直径 D_port', `${p.D_port} mm`],
      ['人字波纹角 β', p.asymmetric ? `热 ${p.beta}° / 冷 ${p.beta_cold}°` : `${p.beta}°`],
      ['波高 h / 节距 P / 板厚 δ', `${p.b_press} / ${p.pitch} / ${p.delta} mm`],
      ['净通道间隙 b', p.asymmetric ? `热 ${d.b_hot_mm} / 冷 ${d.b_cold_mm} mm` : `${d.b_hot_mm || '-'} mm`],
      ['当量直径 De', p.asymmetric ? `热 ${d.De_hot_mm} / 冷 ${d.De_cold_mm} mm` : `${d.De_hot_mm || '-'} mm`],
      ['面积扩展系数 Φ', `${d.Phi_hot || '-'}`],
      ['单片 / 整机换热面积', `${d.A_plate_m2 || '-'} / ${d.A_total_m2 || '-'} m²`],
      ['传热板片 / 总流道', `${d.n_thermal_plates || '-'} 片 / ${d.n_channels_total || '-'} 道`],
    ];
    ctx.font = '500 11.5px "Segoe UI", sans-serif';
    specs.forEach(([k, v], i) => {
      const yy = sy + 48 + i * 19;
      ctx.fillStyle = '#64748b';
      ctx.textAlign = 'left';
      ctx.fillText(k, sx + 14, yy);
      ctx.fillStyle = '#0f172a';
      ctx.font = '600 11.5px "Consolas", monospace';
      ctx.textAlign = 'right';
      ctx.fillText(v, sx + sw - 14, yy);
      ctx.font = '500 11.5px "Segoe UI", sans-serif';
    });

    if (this.hudEl) {
      this.hudEl.textContent = `单片 2D 工程图纸 | Φ=${d.Phi_hot || '-'} | De=${d.De_hot_mm || '-'} mm | A_plate=${d.A_plate_m2 || '-'} m²`;
    }
  }

  _renderFlowPass() {
    const ctx = this.ctx;
    const a = this.project.assembly;
    const ps = this.project.passes;
    const d = this.derived || {};
    const nPh = Math.max(1, ps.n_pass_hot || 1);
    const nPc = Math.max(1, ps.n_pass_cold || 1);
    const isCounter = (ps.arrangement || 'counter') === 'counter';

    const padX = 76, padY = 58;
    const W = this.w - padX * 2;
    const H = this.h - padY * 2 - 20;

    // Header
    ctx.fillStyle = '#0f172a';
    ctx.font = '700 14px "Segoe UI", sans-serif';
    ctx.textAlign = 'left';
    ctx.fillText(
      `流路拓扑图 · ${nPh}H / ${nPc}C (${isCounter ? '逆流 Counter-flow' : '并流 Parallel-flow'}) · 接管 ${this.project.passes.nozzle_layout || 'U'}型`,
      padX, 30
    );

    const nGroups = Math.max(nPh, nPc);
    const cols = Math.min(18, Math.max(6, nGroups * 4));
    const dx = W / cols;

    // Draw plate vertical dividers
    for (let i = 0; i <= cols; i++) {
      const x = padX + i * dx;
      ctx.strokeStyle = i === 0 || i === cols ? '#0f172a' : '#94a3b8';
      ctx.lineWidth = i === 0 || i === cols ? 4 : 1.5;
      ctx.beginPath();
      ctx.moveTo(x, padY);
      ctx.lineTo(x, padY + H);
      ctx.stroke();
    }

    // Draw alternating hot & cold channels with pass direction arrows
    for (let c = 0; c < cols; c++) {
      const isHot = c % 2 === 0;
      const xc = padX + (c + 0.5) * dx;
      const passIdx = Math.min((isHot ? nPh : nPc) - 1, Math.floor((c / cols) * (isHot ? nPh : nPc)));
      let downward = isHot ? (passIdx % 2 === 0) : (isCounter ? (passIdx % 2 === 1) : (passIdx % 2 === 0));

      ctx.fillStyle = isHot ? 'rgba(239,68,68,0.11)' : 'rgba(37,99,235,0.11)';
      ctx.fillRect(padX + c * dx + 2, padY + 4, dx - 4, H - 8);

      // Flow arrow
      ctx.strokeStyle = isHot ? '#dc2626' : '#2563eb';
      ctx.fillStyle = isHot ? '#dc2626' : '#2563eb';
      ctx.lineWidth = 2.2;
      const y1 = downward ? padY + 24 : padY + H - 24;
      const y2 = downward ? padY + H - 24 : padY + 24;
      ctx.beginPath(); ctx.moveTo(xc, y1); ctx.lineTo(xc, y2); ctx.stroke();

      const ah = 7;
      const dir = downward ? 1 : -1;
      ctx.beginPath();
      ctx.moveTo(xc, y2);
      ctx.lineTo(xc - 5, y2 - dir * ah);
      ctx.lineTo(xc + 5, y2 - dir * ah);
      ctx.closePath();
      ctx.fill();

      ctx.font = '700 10.5px "Consolas", monospace';
      ctx.textAlign = 'center';
      ctx.fillText(isHot ? `H${passIdx + 1}` : `C${passIdx + 1}`, xc, padY + H / 2);
    }

    // Port summaries
    const thIn = this.project.operating.hot.T_in_C;
    const tcIn = this.project.operating.cold.T_in_C;
    const thOut = this.result ? this.result.T_hot_out_C.toFixed(2) : '?';
    const tcOut = this.result ? this.result.T_cold_out_C.toFixed(2) : '?';
    ctx.font = '600 12px "Segoe UI", sans-serif';
    ctx.fillStyle = '#dc2626';
    ctx.textAlign = 'left';
    ctx.fillText(`● 热侧 (${d.n_channels_hot || '-'} 道, ${nPh} 流程): ${thIn.toFixed(1)}°C → ${thOut}°C`, padX, this.h - 22);
    ctx.fillStyle = '#2563eb';
    ctx.textAlign = 'right';
    ctx.fillText(`● 冷侧 (${d.n_channels_cold || '-'} 道, ${nPc} 流程): ${tcIn.toFixed(1)}°C → ${tcOut}°C`, this.w - padX, this.h - 22);

    if (this.hudEl) {
      this.hudEl.textContent = `多流程拓扑 | 热 ${d.n_channels_hot || '-'} 道 (${nPh}程) / 冷 ${d.n_channels_cold || '-'} 道 (${nPc}程) | ${isCounter ? '逆流' : '并流'}`;
    }
  }
}
