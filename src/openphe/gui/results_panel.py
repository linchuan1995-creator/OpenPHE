"""Simulation results panel: styled KPI summary cards, hot/cold I/O table, 3-zone shaded plots, and segment table."""

from __future__ import annotations

from typing import Optional

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..correlations.validation import get_correlation_stats, project_reference_rows
from ..models.project import PHEProject
from ..properties.catalog import friendly_fluid_label
from ..solver.segmented import SimulationResult


def _kpi_card(title: str, accent: str = "#0f766e") -> tuple[QFrame, QLabel, QLabel]:
    card = QFrame()
    card.setStyleSheet(
        f"QFrame {{ background: #ffffff; border: 1px solid #e2e8f0; "
        f"border-left: 4px solid {accent}; border-radius: 8px; }}"
    )
    lay = QVBoxLayout(card)
    lay.setContentsMargins(10, 8, 10, 8)
    lay.setSpacing(2)
    t = QLabel(title)
    t.setStyleSheet("color: #64748b; font-size: 11px; font-weight: 600; border: none;")
    v = QLabel("--")
    v.setStyleSheet(f"color: {accent}; font-size: 16px; font-weight: 700; border: none;")
    sub = QLabel("")
    sub.setStyleSheet("color: #94a3b8; font-size: 10.5px; border: none;")
    lay.addWidget(t)
    lay.addWidget(v)
    lay.addWidget(sub)
    return card, v, sub


def _style_axis(ax) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#cbd5e1")
    ax.spines["bottom"].set_color("#cbd5e1")
    ax.grid(True, color="#e2e8f0", linewidth=0.8)


def _phase_zh(phase: str, x: float) -> str:
    if phase == "two_phase":
        return f"两相 (x={x:.3f})"
    if phase == "vapor":
        return "过热蒸汽"
    if phase == "supercritical":
        return "超临界"
    return "过冷液相"


class ResultsPanel(QWidget):
    """Comprehensive thermal-hydraulic results dashboard."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        # KPI Cards Row
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(8)
        self._cards: dict[str, QFrame] = {}
        self._kpis: dict[str, QLabel] = {}
        self._subs: dict[str, QLabel] = {}
        kpi_defs = [
            ("Q", "总换热量 Q", "#0f766e"),
            ("U", "平均总传热系数 U", "#0d9488"),
            ("LMTD", "对数平均温差 LMTD", "#1d4ed8"),
            ("eff", "传热效能 ε / NTU", "#4f46e5"),
            ("dP_h", "热侧压降 (本体/含分液总)", "#dc2626"),
            ("dP_c", "冷侧压降 (本体/含分液总)", "#2563eb"),
        ]
        for idx, (key, label, accent) in enumerate(kpi_defs):
            card, val_lbl, sub_lbl = _kpi_card(label, accent)
            self._cards[key] = card
            self._kpis[key] = val_lbl
            self._subs[key] = sub_lbl
            kpi_grid.addWidget(card, 0, idx)
        root.addLayout(kpi_grid)

        # Warnings banner
        self.lbl_warn = QLabel("")
        self.lbl_warn.setWordWrap(True)
        self.lbl_warn.setStyleSheet(
            "background: #fffbeb; color: #92400e; border: 1px solid #f59e0b; "
            "border-left: 4px solid #d97706; border-radius: 6px; padding: 7px 10px; font-size: 12px;"
        )
        self.lbl_warn.setVisible(False)
        root.addWidget(self.lbl_warn)

        # Sub-tabs: Summary Table, Temperature/Quality Chart, HTC/Flux Chart, dP Chart, Segments Table
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self.tbl_summary = QTableWidget(0, 4)
        self.tbl_summary.setHorizontalHeaderLabels(["工程指标", "热侧 (Hot)", "冷侧 (Cold)", "单位 / 备注"])
        self.tbl_summary.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_summary.verticalHeader().setVisible(False)
        self.tbl_summary.setAlternatingRowColors(True)
        self.tabs.addTab(self.tbl_summary, "汇总数据表")

        self.fig_diag = Figure(figsize=(7.6, 4.4), dpi=100, facecolor="#ffffff")
        self.can_diag = FigureCanvasQTAgg(self.fig_diag)
        self.tabs.addTab(self.can_diag, "热阻分解与工程诊断")

        self.fig_temp = Figure(figsize=(7.5, 4.4), dpi=100, facecolor="#ffffff")
        self.can_temp = FigureCanvasQTAgg(self.fig_temp)
        self.tabs.addTab(self.can_temp, "沿程温度与干度")

        self.fig_htc = Figure(figsize=(7.5, 4.4), dpi=100, facecolor="#ffffff")
        self.can_htc = FigureCanvasQTAgg(self.fig_htc)
        self.tabs.addTab(self.can_htc, "传热系数与热流密度")

        self.fig_dp = Figure(figsize=(7.5, 4.4), dpi=100, facecolor="#ffffff")
        self.can_dp = FigureCanvasQTAgg(self.fig_dp)
        self.tabs.addTab(self.can_dp, "沿程累计压降")

        self.tbl_segs = QTableWidget(0, 12)
        self.tbl_segs.setHorizontalHeaderLabels([
            "段", "z (mm)", "T_h (°C)", "T_c (°C)", "T_w (°C)",
            "热侧相态", "冷侧相态", "h_h", "h_c", "U", "q (kW/m²)", "ΔP_h / ΔP_c (kPa)",
        ])
        self.tbl_segs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_segs.verticalHeader().setVisible(False)
        self.tbl_segs.setAlternatingRowColors(True)
        self.tabs.addTab(self.tbl_segs, "分段明细表")

    def show_result(self, project: PHEProject, res: SimulationResult) -> None:
        self._kpis["Q"].setText(f"{res.Q_total_kW:.2f} kW")
        self._subs["Q"].setText(f"热流密度 {res.heat_flux_avg_kW_m2:.1f} kW/m²")

        self._kpis["U"].setText(f"{res.U_avg:.0f} W/(m²·K)")
        self._subs["U"].setText(f"面积 {res.A_total_m2:.3f} m²")

        self._kpis["LMTD"].setText(f"{res.LMTD_K:.2f} K")
        if not res.converged:
            if res.solver_method == "bvp":
                self._subs["LMTD"].setText(f"⚠ 未收敛 | BVP残差 {res.cell_residual_pct:.2f}%")
            elif res.energy_balance_err_pct >= 0.5:
                self._subs["LMTD"].setText(f"⚠ 未收敛 | 能量误差 {res.energy_balance_err_pct:.2f}%")
            else:
                min_dt_v = min((s.T_hot_C - s.T_cold_C for s in res.segments), default=0.0)
                self._subs["LMTD"].setText(f"⚠ 未收敛 | 夹点/第二定律 minΔT={min_dt_v:.3f}K")
        elif res.correlation_domain_note:
            self._subs["LMTD"].setText("⚠ 关联式限用，仅供诊断")
        elif res.solver_method == "bvp":
            self._subs["LMTD"].setText(f"BVP 单元残差 {res.cell_residual_pct:.3f}%")
        else:
            self._subs["LMTD"].setText(f"能量误差 {res.energy_balance_err_pct:.3f}%")

        mesh = res.mesh_verification
        mesh_label = ("固定网格（未复核）" if mesh.status == "fixed" else
                      "网格复核通过" if mesh.status == "stable" else "网格待复核")
        self._subs["LMTD"].setText(self._subs["LMTD"].text() + f" | {mesh_label} N={len(res.segments)}")
        if res.is_two_phase_case:
            self._kpis["eff"].setText(f"{res.effectiveness*100:.1f}% (参考)")
            self._subs["eff"].setText(f"相变工况 NTU 不适用 | F={res.F_multipass:.3f}")
        else:
            self._kpis["eff"].setText(f"{res.effectiveness*100:.1f}% / {res.NTU:.2f}")
            self._subs["eff"].setText(f"多流程修正 F={res.F_multipass:.3f}")

        dp_h_over = res.dp_hot.hydraulic_kPa > project.operating.hot.dP_allow_kPa
        dp_c_over = res.dp_cold.hydraulic_kPa > project.operating.cold.dP_allow_kPa
        self._kpis["dP_h"].setText(f"{res.dp_hot.hydraulic_kPa:.2f} / {res.dp_hot.total_kPa:.2f} kPa")
        sub_h = f"本体≤{project.operating.hot.dP_allow_kPa:.0f}" + (" ⚠超限" if dp_h_over else " ✓达标")
        if res.dp_hot.distributor_kPa > 0:
            sub_h += f" | 含分液 {res.dp_hot.with_distributor_kPa:.1f}"
        self._subs["dP_h"].setText(sub_h)

        self._kpis["dP_c"].setText(f"{res.dp_cold.hydraulic_kPa:.2f} / {res.dp_cold.total_kPa:.2f} kPa")
        sub_c = f"本体≤{project.operating.cold.dP_allow_kPa:.0f}" + (" ⚠超限" if dp_c_over else " ✓达标")
        if res.dp_cold.distributor_kPa > 0:
            sub_c += f" | 含分液 {res.dp_cold.with_distributor_kPa:.1f}"
        self._subs["dP_c"].setText(sub_c)

        warn_list = list(res.warnings)
        if not res.converged and not any("未收敛" in w for w in warn_list):
            warn_list.insert(0, "求解未完全收敛，结果仅供参考，请增大分段数 N 或核对边界条件")
        if warn_list:
            self.lbl_warn.setText("⚠ 工程校核提醒：" + "  |  ".join(warn_list))
            self.lbl_warn.setVisible(True)
        else:
            self.lbl_warn.setVisible(False)

        op = project.operating
        zh = res.zones_hot
        zc = res.zones_cold
        frz_h = (
            f"冰点 {res.T_freeze_hot_C:.1f}°C | 壁温min {res.T_wall_hot_min_C:.2f}°C (裕度 {res.freeze_margin_hot_K:+.1f} K)"
            if res.T_freeze_hot_C is not None and res.freeze_margin_hot_K is not None
            else f"壁温min {res.T_wall_hot_min_C:.2f}°C (无结冰风险)"
        )
        frz_c = (
            f"冰点 {res.T_freeze_cold_C:.1f}°C | 壁温min {res.T_wall_cold_min_C:.2f}°C (裕度 {res.freeze_margin_cold_K:+.1f} K)"
            if res.T_freeze_cold_C is not None and res.freeze_margin_cold_K is not None
            else f"壁温min {res.T_wall_cold_min_C:.2f}°C (无结冰风险)"
        )
        oil_h = "无油系统 (0%)" if op.hot.oil_free or op.hot.oil_conc_pct <= 0 else f"含油 {op.hot.oil_conc_pct:.1f}%"
        oil_c = "无油系统 (0%)" if op.cold.oil_free or op.cold.oil_conc_pct <= 0 else f"含油 {op.cold.oil_conc_pct:.1f}%"
        rb = res.resistance
        mh = res.mech_hydraulics
        rgh = res.regime_hot
        rgc = res.regime_cold
        reg_h_txt = f"{rgh.dominant_regime} ({rgh.secondary_metric_label})" if rgh.active else "单相流"
        reg_c_txt = f"{rgc.dominant_regime} ({rgc.secondary_metric_label})" if rgc.active else "单相流"
        pass_note = (
            f"F_mp={res.F_multipass:.3f} (逆流区 {res.counterflow_area_pct:.0f}%) | 端板因子 {res.end_plate_factor:.3f} | 偏流衰减 {res.maldist_penalty_pct:.1f}%"
        )
        if rgh.active and rgc.active:
            dry_summary = f"热侧: {rgh.dryout_note} | 冷侧: {rgc.dryout_note}"
        elif rgc.active:
            dry_summary = rgc.dryout_note
        elif rgh.active:
            dry_summary = rgh.dryout_note
        else:
            dry_summary = "单相工况"
        refs = project_reference_rows(project, res, lookup=get_correlation_stats)

        def side_notes(side):
            return " / ".join(f"{r['label']} {r['corr']} {r['summary']}" for r in refs if r["side"] == side) or "—"

        def side_basis(side):
            return " / ".join(r["basis_label"] for r in refs if r["side"] == side)

        geo_notes = sorted({note for r in refs for note in r["geometry_notes"]})
        val_note_txt = " | ".join(["同工质及相态，未匹配工况，数据待核实", *geo_notes])

        rows = [
            ("介质", friendly_fluid_label(op.hot.fluid_id), friendly_fluid_label(op.cold.fluid_id), "-"),
            ("物性来源引擎", res.backend_hot, res.backend_cold, "NIST REFPROP / CoolProp"),
            ("原文几何口径", side_basis("hot"), side_basis("cold"), "流道 Dh=2b/Φ，Huang 核沸腾用 d_b，换热用 A_plate"),
            ("关联式参考数据对照 (MAPE/Bias)", side_notes("hot"), side_notes("cold"), val_note_txt),
            ("压缩机润滑 / 油膜", oil_h, oil_c, "无油系统=0%无油衰减"),
            ("质量流量", f"{res.m_dot_hot_kgs:.4f} kg/s ({res.m_dot_hot_kgs*3600:.1f} kg/h)", f"{res.m_dot_cold_kgs:.4f} kg/s ({res.m_dot_cold_kgs*3600:.1f} kg/h)", "进口换算"),
            ("体积流量", f"{res.vol_hot_m3h:.3f} m³/h ({res.vol_hot_Lmin:.1f} L/min)", f"{res.vol_cold_m3h:.3f} m³/h ({res.vol_cold_Lmin:.1f} L/min)", f"ρ={res.rho_hot_in:.1f}/{res.rho_cold_in:.1f} kg/m³"),
            ("进出口温度", f"{res.T_hot_in_C:.2f} → {res.T_hot_out_C:.2f}", f"{res.T_cold_in_C:.2f} → {res.T_cold_out_C:.2f}", "°C"),
            ("分侧最低壁温与防冻裕度", frz_h, frz_c, "按各侧壁面局部温度独立校核"),
            ("进出口相态", f"{_phase_zh(res.phase_hot_in, res.x_hot_in)} → {_phase_zh(res.phase_hot_out, res.x_hot_out)}", f"{_phase_zh(res.phase_cold_in, res.x_cold_in)} → {_phase_zh(res.phase_cold_out, res.x_cold_out)}", "-"),
            ("三区面积占比 (过冷/两相/过热)", f"{zh.subcooled_area_pct:.0f}% / {zh.two_phase_area_pct:.0f}% / {zh.superheated_area_pct:.0f}%", f"{zc.subcooled_area_pct:.0f}% / {zc.two_phase_area_pct:.0f}% / {zc.superheated_area_pct:.0f}%", f"总面积 {res.A_total_m2:.3f} m²"),
            ("两相流型与干涸 (Dryout) 诊断", reg_h_txt, reg_c_txt, dry_summary),
            ("整机总传热系数 (污垢 / 洁净)", f"整机污垢 U = {res.U_avg:.0f} W/(m²·K)", f"整机洁净 U_clean = {res.U_clean:.0f} W/(m²·K)", f"洁净需求 {res.A_clean_required_m2:.3f} m² | 过余 {res.overdesign_clean_pct:+.1f}% | 污垢裕度 {res.fouling_margin_pct:.1f}%"),
            ("分项热阻占比 (对流 / 污垢 / 板壁)", f"对流 {rb.R_hot_pct:.1f}% | 污垢 {rb.R_foul_hot_pct:.1f}%", f"对流 {rb.R_cold_pct:.1f}% | 污垢 {rb.R_foul_cold_pct:.1f}%", f"板壁 {rb.R_wall_pct:.1f}% | {rb.controlling_mechanism}"),
            ("多流程网络 / 端板 / 偏流修正", f"热程节点 {' → '.join(f'{t:.1f}' for t in res.pass_temps_hot_C)}°C", f"冷程节点 {' → '.join(f'{t:.1f}' for t in res.pass_temps_cold_C)}°C", pass_note),
            ("平均对流传热系数 h", f"{res.h_hot_avg:.1f}", f"{res.h_cold_avg:.1f}", "W/(m²·K)"),
            ("平均雷诺数 Re", f"{res.Re_hot_avg:.0f}", f"{res.Re_cold_avg:.0f}", f"F_mp={res.F_multipass:.3f}"),
            ("流道流速 / 质量流速 G", f"{res.v_ch_hot:.2f} m/s ({res.G_hot:.1f} kg/m²s)", f"{res.v_ch_cold:.2f} m/s ({res.G_cold:.1f} kg/m²s)", "-"),
            ("壁面剪切应力 τ_w (防结垢)", mh.fouling_shear_status_hot, mh.fouling_shear_status_cold, "液相建议 ≥20 Pa 抑制结垢"),
            ("角孔流速 / 动能 ρv² (TEMA 防冲刷)", f"{res.v_port_hot:.2f} m/s | {mh.erosion_status_hot}", f"{res.v_port_cold:.2f} m/s | {mh.erosion_status_cold}", f"偏流 m²={res.maldist_m2_hot:.3f}/{res.maldist_m2_cold:.3f} ({res.flow_ratio_hot:.2f}x/{res.flow_ratio_cold:.2f}x)"),
            ("本体水力压降 (摩擦+角孔)", f"{res.dp_hot.hydraulic_kPa:.2f} ({res.dp_hot.friction_kPa:.2f} + {res.dp_hot.port_kPa:.2f})", f"{res.dp_cold.hydraulic_kPa:.2f} ({res.dp_cold.friction_kPa:.2f} + {res.dp_cold.port_kPa:.2f})", "kPa（不含分液器，用于考核允许压降）"),
            ("含分液器 / 有符号净总压降", f"{res.dp_hot.with_distributor_kPa:.2f} / {res.dp_hot.total_kPa:+.2f}", f"{res.dp_cold.with_distributor_kPa:.2f} / {res.dp_cold.total_kPa:+.2f}", f"kPa（分液器 {res.dp_hot.distributor_kPa:.1f}/{res.dp_cold.distributor_kPa:.1f} + 加速 {res.dp_hot.accel_kPa:+.2f}/{res.dp_cold.accel_kPa:+.2f} + 静压 {res.dp_hot.gravity_kPa:+.2f}/{res.dp_cold.gravity_kPa:+.2f}）"),
            *(
                [(
                    "实测局部压降分解 (kPa)",
                    ", ".join(f"{k}:{v:.2f}" for k, v in res.dp_hot.local_losses_kPa.items()) or "默认角孔关联式",
                    ", ".join(f"{k}:{v:.2f}" for k, v in res.dp_cold.local_losses_kPa.items()) or "默认角孔关联式",
                    "按实测五项局部 K 系数核算",
                )]
                if (res.dp_hot.local_losses_kPa or res.dp_cold.local_losses_kPa)
                else []
            ),
            ("内部容积 / 充注量", f"{res.vol_internal_hot_L:.2f} L / {res.charge_hot_kg:.3f} kg", f"{res.vol_internal_cold_L:.2f} L / {res.charge_cold_kg:.3f} kg", f"干重 {res.weight_dry_kg:.1f} / 湿重 {res.weight_wet_kg:.1f} kg"),
            ("进出口绝压", f"{res.P_hot_in_kPa:.1f} → {res.P_hot_out_kPa:.1f}", f"{res.P_cold_in_kPa:.1f} → {res.P_cold_out_kPa:.1f}", f"独立焓差平衡误差 {res.energy_balance_err_pct:.4f}%"),
        ]
        if res.film_comparison:
            rows.append(("两相换热系数对照",
                         *(res.film_comparison[k].summary if k in res.film_comparison else "—"
                           for k in ("hot", "cold")), "同一两相段，未加油修正与标定，差值不代表实测误差"))
        if res.longo_boiling:
            rows.append(("Longo 蒸发敏感性",
                         *(res.longo_boiling[k].summary if k in res.longo_boiling else "—"
                           for k in ("hot", "cold")), "固定两相段，油修正前，单项变化，不参与选型"))
        if res.longo_comparison:
            rows.append(("Longo 整体判据对照",
                         *(res.longo_comparison[k].summary if k in res.longo_comparison else "—"
                           for k in ("hot", "cold")), "固定温压曲线，不参与选型"))
        self.tbl_summary.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, txt in enumerate(row):
                it = QTableWidgetItem(txt)
                it.setToolTip(txt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl_summary.setItem(r, c, it)

        self.tbl_segs.setRowCount(len(res.segments))
        for r, s in enumerate(res.segments):
            vals = [
                str(s.index + 1), f"{s.z_mm:.1f}", f"{s.T_hot_C:.2f}", f"{s.T_cold_C:.2f}", f"{s.T_wall_C:.2f}",
                _phase_zh(s.phase_hot, s.x_hot), _phase_zh(s.phase_cold, s.x_cold),
                f"{s.h_hot:.0f}", f"{s.h_cold:.0f}", f"{s.U:.0f}", f"{s.q_flux_kW_m2:.2f}",
                f"{s.dP_hot_cum_kPa:.2f} / {s.dP_cold_cum_kPa:.2f}",
            ]
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl_segs.setItem(r, c, it)

        self._plot_diagnostics(res)
        self._plot_profiles(res)

    def _plot_diagnostics(self, res: SimulationResult) -> None:
        """Render HTRI-style Thermal Resistance Breakdown + Mechanical Shear/Erosion & Two-Phase Regime chart."""
        self.fig_diag.clear()
        gs = self.fig_diag.add_gridspec(1, 2, width_ratios=[1.15, 1.0], wspace=0.30)

        # Left: Horizontal bar chart of Thermal Resistance Breakdown (%)
        ax_r = self.fig_diag.add_subplot(gs[0, 0])
        _style_axis(ax_r)
        rb = res.resistance
        labels = ["热侧对流 R_h", "冷侧对流 R_c", "板片导热 R_w", "热侧污垢 R_fh", "冷侧污垢 R_fc"]
        vals = [rb.R_hot_pct, rb.R_cold_pct, rb.R_wall_pct, rb.R_foul_hot_pct, rb.R_foul_cold_pct]
        cols = ["#dc2626", "#2563eb", "#64748b", "#f59e0b", "#0d9488"]
        y_pos = list(range(len(labels)))
        bars = ax_r.barh(y_pos, vals, color=cols, height=0.58, alpha=0.88)
        ax_r.set_yticks(y_pos)
        ax_r.set_yticklabels(labels, fontsize=9)
        ax_r.invert_yaxis()
        ax_r.set_xlim(0, max(max(vals) * 1.25, 20.0))
        ax_r.set_xlabel("占总传热热阻 1/U 的比例 (%)")
        for bar, v in zip(bars, vals):
            ax_r.text(v + 1.0, bar.get_y() + bar.get_height() * 0.5, f"{v:.1f}%", va="center", fontsize=8.5, fontweight="bold", color="#0f172a")
        ax_r.set_title(f"分项传热热阻分解\n({rb.controlling_mechanism})", fontsize=9.5, fontweight="bold", color="#0f172a")

        # Right: Wall Shear Stress tau_w & Engineering Scorecard
        ax_m = self.fig_diag.add_subplot(gs[0, 1])
        _style_axis(ax_m)
        mh = res.mech_hydraulics
        shear_x = [0, 1]
        shear_y = [mh.wall_shear_hot_Pa, mh.wall_shear_cold_Pa]
        b_s = ax_m.bar(shear_x, shear_y, width=0.45, color=["#dc2626", "#2563eb"], alpha=0.85)
        ax_m.axhline(20.0, color="#0f766e", linestyle="--", linewidth=1.2, label="推荐防结垢剪切 ≥20 Pa")
        ax_m.set_xticks(shear_x)
        ax_m.set_xticklabels(["热侧壁面 τ_w", "冷侧壁面 τ_w"], fontsize=9)
        ax_m.set_ylabel("壁面剪切应力 τ_w (Pa)")
        ax_m.set_ylim(0, max(max(shear_y) * 1.35, 35.0))
        for bar, v in zip(b_s, shear_y):
            ax_m.text(bar.get_x() + bar.get_width() * 0.5, v + 0.8, f"{v:.1f} Pa", ha="center", va="bottom", fontsize=8.5, fontweight="bold")
        ax_m.legend(loc="upper right", fontsize=8, framealpha=0.9)

        # Compact diagnostic summary callout at bottom-left inside right panel
        diag_lines = [
            f"角孔 ρv²: 热 {mh.port_rho_v2_hot_Pa/1000.0:.1f} / 冷 {mh.port_rho_v2_cold_Pa/1000.0:.1f} kPa",
            f"多流程 F={res.F_multipass:.3f} | 端板={res.end_plate_factor:.3f} | 偏流衰减={res.maldist_penalty_pct:.1f}%",
        ]
        if res.regime_cold.active:
            diag_lines.append(f"冷侧两相: {res.regime_cold.dominant_regime}")
        if res.regime_hot.active:
            diag_lines.append(f"热侧两相: {res.regime_hot.dominant_regime}")
        ax_m.set_title("壁面防垢剪切应力与关键诊断", fontsize=9.5, fontweight="bold", color="#0f172a")
        ax_m.text(
            0.02, 0.96, "\n".join(diag_lines), transform=ax_m.transAxes,
            va="top", ha="left", fontsize=7.8, color="#334155",
            bbox=dict(boxstyle="round,pad=0.3", fc="#f8fafc", ec="#cbd5e1", alpha=0.92),
        )
        self.fig_diag.subplots_adjust(left=0.17, right=0.97, top=0.84, bottom=0.15, wspace=0.34)
        self.can_diag.draw_idle()

    def _shade_phase_zones(
        self,
        ax,
        segs,
        side: str,
        ymin: float = 0.0,
        ymax: float = 1.0,
        prefix: str = "",
    ) -> None:
        """Draw soft vertical background bands for two-phase / superheated / subcooled zones."""
        if not segs:
            return
        phases = [s.phase_hot if side == "hot" else s.phase_cold for s in segs]
        if "two_phase" not in phases:
            return
        colors = {"liquid": ("#dbeafe", "过冷区"), "two_phase": ("#ccfbf1", "两相区"), "vapor": ("#ffedd5", "过热区")}
        used_labels: set[str] = set()
        dz = segs[1].z_mm - segs[0].z_mm if len(segs) > 1 else 10.0
        start = 0
        while start < len(segs):
            ph = phases[start]
            end = start
            while end + 1 < len(segs) and phases[end + 1] == ph:
                end += 1
            col, base_lbl = colors.get(ph, ("#f1f5f9", ""))
            lbl = f"{prefix}{base_lbl}" if base_lbl else ""
            z0 = max(0.0, segs[start].z_mm - 0.5 * dz)
            z1 = segs[end].z_mm + 0.5 * dz
            ax.axvspan(
                z0, z1, ymin=ymin, ymax=ymax, color=col, alpha=0.38,
                label=(lbl if lbl and lbl not in used_labels else None),
            )
            if lbl:
                used_labels.add(lbl)
            start = end + 1

    def _plot_profiles(self, res: SimulationResult) -> None:
        segs = res.segments
        if not segs:
            return
        z = [s.z_mm for s in segs]

        # 1. Temperature & Quality Profile with 3-zone background shading (supports dual-side two-phase)
        self.fig_temp.clear()
        ax1 = self.fig_temp.add_subplot(111)
        _style_axis(ax1)
        has_x_h = any(s.phase_hot == "two_phase" for s in segs)
        has_x_c = any(s.phase_cold == "two_phase" for s in segs)
        if has_x_h and has_x_c:
            self._shade_phase_zones(ax1, segs, "hot", ymin=0.52, ymax=1.0, prefix="热侧")
            self._shade_phase_zones(ax1, segs, "cold", ymin=0.0, ymax=0.48, prefix="冷侧")
        elif has_x_h:
            self._shade_phase_zones(ax1, segs, "hot")
        elif has_x_c:
            self._shade_phase_zones(ax1, segs, "cold")

        ax1.plot(z, [s.T_hot_C for s in segs], color="#dc2626", linewidth=2.4, label="热侧温度 T_hot")
        ax1.plot(z, [s.T_wall_C for s in segs], color="#64748b", linewidth=1.4, linestyle="--", label="壁面温度 T_wall")
        ax1.plot(z, [s.T_cold_C for s in segs], color="#2563eb", linewidth=2.4, label="冷侧温度 T_cold")
        ax1.set_xlabel("沿程位置 z (mm)（0 = 热侧入口）")
        ax1.set_ylabel("温度 (°C)")

        if has_x_h or has_x_c:
            ax2 = ax1.twinx()
            ax2.spines["top"].set_visible(False)
            if has_x_h:
                xh = [max(0.0, min(1.0, s.x_hot)) if s.phase_hot == "two_phase" else (1.0 if s.x_hot > 1 else 0.0) for s in segs]
                ax2.plot(z, xh, color="#ea580c", linestyle=":", linewidth=2.0, label="热侧干度 x_hot")
            if has_x_c:
                xc = [max(0.0, min(1.0, s.x_cold)) if s.phase_cold == "two_phase" else (1.0 if s.x_cold > 1 else 0.0) for s in segs]
                ax2.plot(z, xc, color="#0891b2", linestyle=":", linewidth=2.0, label="冷侧干度 x_cold")
            ax2.set_ylabel("汽相干度 x (-)")
            ax2.set_ylim(-0.05, 1.08)
            h1, l1 = ax1.get_legend_handles_labels()
            h2, l2 = ax2.get_legend_handles_labels()
            ax1.legend(h1 + h2, l1 + l2, loc="best", fontsize=8, framealpha=0.9)
        else:
            ax1.legend(loc="best", fontsize=9, framealpha=0.9)
        ax1.set_title("沿程温度与三区相变干度分布", fontsize=11, fontweight="bold", color="#0f172a")
        self.fig_temp.tight_layout()
        self.can_temp.draw_idle()

        # 2. Local HTC & Heat Flux
        self.fig_htc.clear()
        ax = self.fig_htc.add_subplot(111)
        _style_axis(ax)
        ax.plot(z, [s.h_hot for s in segs], color="#dc2626", linewidth=2.0, label="h_hot (W/m²K)")
        ax.plot(z, [s.h_cold for s in segs], color="#2563eb", linewidth=2.0, label="h_cold (W/m²K)")
        ax.plot(z, [s.U for s in segs], color="#0f766e", linewidth=2.4, label="总传热系数 U (W/m²K)")
        ax.set_xlabel("沿程位置 z (mm)")
        ax.set_ylabel("传热系数 (W/(m²·K))")

        axq = ax.twinx()
        axq.spines["top"].set_visible(False)
        axq.fill_between(z, [s.q_flux_kW_m2 for s in segs], color="#14b8a6", alpha=0.16, label="热流密度 q (kW/m²)")
        axq.set_ylabel("局部热流密度 (kW/m²)")
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = axq.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, loc="best", fontsize=8, framealpha=0.9)
        ax.set_title("局部对流传热系数与热流密度分布", fontsize=11, fontweight="bold", color="#0f172a")
        self.fig_htc.tight_layout()
        self.can_htc.draw_idle()

        # 3. Cumulative Frictional Pressure Drop
        self.fig_dp.clear()
        axp = self.fig_dp.add_subplot(111)
        _style_axis(axp)
        dp_h = [s.dP_hot_cum_kPa for s in segs]
        dp_c = [s.dP_cold_cum_kPa for s in segs]
        axp.plot(z, dp_h, color="#dc2626", linewidth=2.3, label="热侧沿程累计摩擦ΔP (kPa)")
        axp.fill_between(z, dp_h, color="#dc2626", alpha=0.07)
        axp.plot(z, dp_c, color="#2563eb", linewidth=2.3, label="冷侧沿程累计摩擦ΔP (kPa)")
        axp.fill_between(z, dp_c, color="#2563eb", alpha=0.07)
        axp.set_xlabel("沿程位置 z (mm)")
        axp.set_ylabel("累计摩擦压降 (kPa)")
        axp.legend(loc="best", fontsize=9, framealpha=0.9)
        axp.set_title("板片通道沿程摩擦压降曲线", fontsize=11, fontweight="bold", color="#0f172a")
        self.fig_dp.tight_layout()
        self.can_dp.draw_idle()
