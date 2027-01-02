"""Export OpenPHE engineering datasheet & segmented axial profiles to Excel / CSV."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from ..correlations.validation import get_cached_validation_map, get_correlation_stats, project_reference_rows, reference_engine
from ..models.project import PHEProject
from ..properties.catalog import friendly_fluid_label
from ..solver.segmented import SimulationResult


def export_result_excel(project: PHEProject, result: SimulationResult, filepath: str | Path) -> Path:
    """Write a multi-sheet engineering calculation report (.xlsx)."""
    out = Path(filepath)
    wb = Workbook()

    # Sheet 1: Engineering Datasheet Summary
    ws = wb.active
    ws.title = "设计计算书"
    title_font = Font(name="Microsoft YaHei", size=14, bold=True, color="FFFFFF")
    sec_font = Font(name="Microsoft YaHei", size=11, bold=True, color="1E3A5F")
    hdr_font = Font(name="Microsoft YaHei", size=10, bold=True)
    body_font = Font(name="Microsoft YaHei", size=10)
    title_fill = PatternFill("solid", fgColor="0F766E")
    sec_fill = PatternFill("solid", fgColor="E2F1EF")

    ws.merge_cells("A1:E1")
    ws["A1"] = f"OpenPHE 板式换热器热力与水力计算书 — {project.name}"
    ws["A1"].font = title_font
    ws["A1"].fill = title_fill
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 28

    p = project.plate
    a = project.assembly
    ps = project.passes
    op = project.operating

    ch_h = p.hot_channel
    ch_c = p.cold_channel
    geom_mode = f"非对称通道 (A_h/A_c = {p.channel_area_ratio:.2f})" if p.asymmetric else "对称通道"
    if p.thermal_mixing:
        fh, fm, fl = p.normalized_mixing_fractions()
        geom_mode += f" | H/M/L 混装 ({fh*100:.0f}%/{fm*100:.0f}%/{fl*100:.0f}%)"
    from ..models.assembly import resolve_flow_directions

    orient_str = "立式" if a.orientation == "vertical" else "卧式"
    fdir = resolve_flow_directions(a, ps)
    flow_dir_str = f"热{'向下' if fdir['hot_flow_dir'] == 'down' else '向上'} / 冷{'向上' if fdir['cold_flow_dir'] == 'up' else '向下'}"
    frz_h_txt = (
        f"冰点 {result.T_freeze_hot_C:.1f}°C | 壁温min {result.T_wall_hot_min_C:.2f}°C (裕度 {result.freeze_margin_hot_K:+.1f} K)"
        if result.T_freeze_hot_C is not None and result.freeze_margin_hot_K is not None
        else f"壁温min {result.T_wall_hot_min_C:.2f}°C (不适用)"
    )
    frz_c_txt = (
        f"冰点 {result.T_freeze_cold_C:.1f}°C | 壁温min {result.T_wall_cold_min_C:.2f}°C (裕度 {result.freeze_margin_cold_K:+.1f} K)"
        if result.T_freeze_cold_C is not None and result.freeze_margin_cold_K is not None
        else f"壁温min {result.T_wall_cold_min_C:.2f}°C (不适用)"
    )
    eff_ntu_txt = (
        f"{result.effectiveness:.4f} (相变工况 NTU 不适用)"
        if result.is_two_phase_case
        else f"{result.effectiveness:.4f} / {result.NTU:.3f}"
    )
    rb = result.resistance
    mh = result.mech_hydraulics
    rgh = result.regime_hot
    rgc = result.regime_cold
    reg_h_txt = f"{rgh.dominant_regime} ({rgh.secondary_metric_label})" if rgh.active else "单相流"
    reg_c_txt = f"{rgc.dominant_regime} ({rgc.secondary_metric_label})" if rgc.active else "单相流"
    sv = project.solver
    oil_h_txt = "无油系统 (0%)" if op.hot.oil_free or op.hot.oil_conc_pct <= 0 else f"含油 {op.hot.oil_conc_pct:.1f}%"
    oil_c_txt = "无油系统 (0%)" if op.cold.oil_free or op.cold.oil_conc_pct <= 0 else f"含油 {op.cold.oil_conc_pct:.1f}%"

    refs = project_reference_rows(project, result, lookup=get_correlation_stats)

    rows: list[tuple[str, ...]] = [
        ("一、结构与几何参数",),
        ("结构类型", "钎焊式 (BPHE)" if a.is_brazed else "可拆卸垫片式 (GPHE)", "板片型号", p.name, geom_mode),
        ("板长 L_p (mm)", f"{p.L_p:.1f}", "板宽 W_p (mm)", f"{p.W_p:.1f}", f"孔距 Lv/Lh: {p.L_v_port:.0f}/{p.L_h_port:.0f} mm" if p.L_v_port > 0 else "角孔距: 自动"),
        ("波纹全深 b_press (mm)", f"热 {ch_h.b_press:.2f} / 冷 {ch_c.b_press:.2f}" if p.asymmetric else f"{ch_h.b_press:.2f}", "波纹节距 pitch (mm)", f"热 {ch_h.pitch:.2f} / 冷 {ch_c.pitch:.2f}" if p.asymmetric else f"{ch_h.pitch:.2f}", ""),
        ("波纹角 β (°)", f"热 {ch_h.beta:.1f} / 冷 {ch_c.beta:.1f}" if p.asymmetric else f"{ch_h.beta:.1f}", "板厚 δ (mm)", f"{p.delta:.2f}", ""),
        ("角孔直径 D_port (mm)", f"热 {ch_h.D_port:.1f} / 冷 {ch_c.D_port:.1f}" if p.asymmetric else f"{ch_h.D_port:.1f}", "间隙系数 kb", f"热 {ch_h.kb:.3f} / 冷 {ch_c.kb:.3f}" if p.asymmetric else f"{ch_h.kb:.3f}", ""),
        ("平均流道间隙 b (mm)", f"热 {ch_h.b_mm:.2f} / 冷 {ch_c.b_mm:.2f}" if p.asymmetric else f"{ch_h.b_mm:.2f}", "波纹展开系数 Φ", f"热 {ch_h.Phi:.4f} / 冷 {ch_c.Phi:.4f}", ""),
        ("净间隙来源 (热/冷)", f"{ch_h.b_source} / {ch_c.b_source}", "Φ 来源 (热/冷)", f"{ch_h.phi_source} / {ch_c.phi_source}", "Dh = 2b/Φ"),
        ("单流道有效区 (热/冷 mL)", f"{ch_h.active_volume_ml:.6f} / {ch_c.active_volume_ml:.6f}", "主区有效长×宽 (mm)", f"{p.L_eff_mm:g} × {p.W_eff_mm:g}", f"沿程流路 L_flow={p.L_flow_mm:g} mm"),
        ("面积口径与拆解", p.area_source, "投影面积 (主区+角孔带 m²)", f"{p.A_core_proj_m2:.4f} + {p.A_port_band_eff_m2:.4f} = {p.A_proj_m2:.4f}", f"角孔带净面积 {p.A_port_band_net_m2:.4f} m² (环宽 {p.port_collar_mm:.1f} mm)"),
        ("当量直径 De (mm)", f"热 {ch_h.De_mm:.2f} / 冷 {ch_c.De_mm:.2f}" if p.asymmetric else f"{ch_h.De_mm:.2f}", "单片有效面积 A_plate (m²)", f"{p.A_plate_m2:.4f}", f"面积等效长 {p.L_th_equiv_mm:.1f} mm"),
        ("总板片数 N_total", f"{a.n_total}", "有效传热板数 N_e", f"{a.n_thermal_plates}", f"总面积 {result.A_total_m2:.3f} m²"),
        ("流道配置 / 安装姿态", f"{ps.label} ({orient_str})", "流型 / 流向", f"{'逆流' if ps.arrangement != 'parallel' else '并流'} ({flow_dir_str})", f"整机厚度 {a.bundle_length_mm(ch_h.b_mm, p.delta, ch_c.b_mm if p.asymmetric else None):.1f} mm"),
        ("整机估算干重 (kg)", f"{result.weight_dry_kg:.2f}", "运行满液湿重 (kg)", f"{result.weight_wet_kg:.2f}", f"内部容积 热{result.vol_internal_hot_L:.2f}L / 冷{result.vol_internal_cold_L:.2f}L"),
        (
            "钎料 / 端板" if a.is_brazed else "垫片材料 / 厚度",
            f"{a.braze_filler} / 端板 {a.t_cover_mm:.1f} mm" if a.is_brazed else f"{a.gasket_material} / {a.t_gasket_mm:.2f} mm",
            "板片材料",
            p.material,
            f"设计压力 {a.P_design_MPa:.2f} MPa",
        ),
        ("",),
        ("二、热力、洁净污垢与防冻安全汇总",),
        ("总换热量 Q (kW)", f"{result.Q_total_kW:.3f}", "污垢/洁净 U (W/(m²·K))", f"{result.U_avg:.1f} / {result.U_clean:.1f}", f"洁净需求 {result.A_clean_required_m2:.3f} m² | 过余 {result.overdesign_clean_pct:+.1f}% | 污垢裕度 {result.fouling_margin_pct:.1f}%"),
        ("分项热阻占比 (%)", f"热膜 {rb.R_hot_pct:.1f}% / 冷膜 {rb.R_cold_pct:.1f}% / 板壁 {rb.R_wall_pct:.1f}%", "污垢热阻占比 (热/冷)", f"{rb.R_foul_hot_pct:.1f}% / {rb.R_foul_cold_pct:.1f}%", rb.controlling_mechanism),
        ("多流程与端板/偏流修正", f"F_mp={result.F_multipass:.3f} (逆流区 {result.counterflow_area_pct:.0f}%)", "端板因子 / 偏流衰减", f"{result.end_plate_factor:.3f} / {result.maldist_penalty_pct:.1f}%", f"热程 {'→'.join(f'{t:.1f}' for t in result.pass_temps_hot_C)}°C"),
        ("对数平均温差 LMTD (K)", f"{result.LMTD_K:.2f}", "平均热流密度 q (kW/m²)", f"{result.heat_flux_avg_kW_m2:.2f}", f"壁温黏度修正: {'启用' if project.solver.enable_wall_viscosity else '关闭'}"),
        (
            "传热效能 ε / NTU",
            eff_ntu_txt,
            "分侧最低壁温 热/冷 (°C)",
            f"{result.T_wall_hot_min_C:.2f} / {result.T_wall_cold_min_C:.2f}",
            (
                f"联立 BVP 单元残差 {result.cell_residual_pct:.3f}%"
                if result.solver_method == "bvp"
                else (
                    f"未收敛(第二定律/夹点 minΔT={min((s.T_hot_C - s.T_cold_C for s in result.segments), default=0.0):.3f}K)"
                    if (not result.converged and result.energy_balance_err_pct < 0.5)
                    else f"独立焓差平衡误差 {result.energy_balance_err_pct:.4f}%"
                )
            ),
        ),
        ("",),
        ("三、冷热两侧详细工况对比",),
        ("参数项目", "热侧 (Hot)", "冷侧 (Cold)", "单位", "备注"),
        ("介质名称", friendly_fluid_label(op.hot.fluid_id), friendly_fluid_label(op.cold.fluid_id), "-", f"后端: {result.backend_hot} / {result.backend_cold}"),
        ("润滑油 / 无油系统", oil_h_txt, oil_c_txt, "-", "无油压缩机=0%无油衰减"),
        ("质量流量", f"{result.m_dot_hot_kgs:.5f}", f"{result.m_dot_cold_kgs:.5f}", "kg/s", ""),
        ("小时质量流量", f"{result.m_dot_hot_kgs * 3600.0:.1f}", f"{result.m_dot_cold_kgs * 3600.0:.1f}", "kg/h", ""),
        ("体积流量", f"{result.vol_hot_m3h:.3f}", f"{result.vol_cold_m3h:.3f}", "m³/h", f"{result.vol_hot_Lmin:.1f} / {result.vol_cold_Lmin:.1f} L/min"),
        ("进口温度", f"{result.T_hot_in_C:.2f}", f"{result.T_cold_in_C:.2f}", "°C", ""),
        ("出口温度（接管）", f"{result.T_hot_out_C:.2f}", f"{result.T_cold_out_C:.2f}", "°C", f"板内末单元出口: {result.T_hot_channel_out_C:.2f} / {result.T_cold_channel_out_C:.2f} °C"),
        ("进口压力", f"{result.P_hot_in_kPa:.2f}", f"{result.P_cold_in_kPa:.2f}", "kPa", f"分液器ΔP {result.dp_hot.distributor_kPa:.1f}/{result.dp_cold.distributor_kPa:.1f} kPa"),
        ("出口压力（接管 / 板内）", f"{result.P_hot_out_kPa:.2f} / {result.P_hot_channel_out_kPa:.2f}", f"{result.P_cold_out_kPa:.2f} / {result.P_cold_channel_out_kPa:.2f}", "kPa", f"接管出口干度 x: {result.x_hot_out:.4f} / {result.x_cold_out:.4f}"),
        ("进出口相态", f"{result.phase_hot_in} → {result.phase_hot_out}", f"{result.phase_cold_in} → {result.phase_cold_out}", "-", ""),
        ("冰点与最低壁温防冻裕度", frz_h_txt, frz_c_txt, "°C / K", "壁温 < 冰点+2K 自动预警"),
        ("内部容积 / 介质充注量", f"{result.vol_internal_hot_L:.2f} L / {result.charge_hot_kg:.3f} kg", f"{result.vol_internal_cold_L:.2f} L / {result.charge_cold_kg:.3f} kg", "L / kg", "按沿程密度积分估算"),
        ("平均对流传热系数 h", f"{result.h_hot_avg:.1f}", f"{result.h_cold_avg:.1f}", "W/(m²·K)", ""),
        ("平均雷诺数 Re", f"{result.Re_hot_avg:.0f}", f"{result.Re_cold_avg:.0f}", "-", ""),
        ("流道流速 / 角孔流速", f"{result.v_ch_hot:.2f} / {result.v_port_hot:.2f}", f"{result.v_ch_cold:.2f} / {result.v_port_cold:.2f}", "m/s", ""),
        ("壁面剪切应力 τ_w (防结垢)", mh.fouling_shear_status_hot, mh.fouling_shear_status_cold, "Pa", "液相建议 ≥20 Pa 抑制结垢"),
        ("角孔动能 ρv² (TEMA 防冲刷)", mh.erosion_status_hot, mh.erosion_status_cold, "kPa", "液相≤50 kPa / 两相≤15 kPa"),
        ("两相流型与干涸 (Dryout) 诊断", reg_h_txt, reg_c_txt, "-", (f"热侧: {rgh.dryout_note} | 冷侧: {rgc.dryout_note}" if (rgh.active and rgc.active) else (rgc.dryout_note if rgc.active else (rgh.dryout_note if rgh.active else "单相工况")))),
        ("流道偏流度 m² (最大/最小流速比)", f"{result.maldist_m2_hot:.3f} ({result.flow_ratio_hot:.2f}x)", f"{result.maldist_m2_cold:.3f} ({result.flow_ratio_cold:.2f}x)", "-", "m² < 0.35 分布良好"),
        ("本体水力压降 (摩擦+角孔)", f"{result.dp_hot.hydraulic_kPa:.2f} ({result.dp_hot.friction_kPa:.2f}+{result.dp_hot.port_kPa:.2f})", f"{result.dp_cold.hydraulic_kPa:.2f} ({result.dp_cold.friction_kPa:.2f}+{result.dp_cold.port_kPa:.2f})", "kPa", f"考核上限 {op.hot.dP_allow_kPa:.1f} / {op.cold.dP_allow_kPa:.1f} kPa（不含分液器）"),
        ("局部阻力分项", str(result.dp_hot.local_losses_kPa or "默认总体系数"), str(result.dp_cold.local_losses_kPa or "默认总体系数"), "kPa", "已包含在角孔压降中"),
        ("含分液器 / 有符号净总压降", f"{result.dp_hot.with_distributor_kPa:.2f} / {result.dp_hot.total_kPa:+.2f}", f"{result.dp_cold.with_distributor_kPa:.2f} / {result.dp_cold.total_kPa:+.2f}", "kPa", f"分液器 {result.dp_hot.distributor_kPa:.1f}/{result.dp_cold.distributor_kPa:.1f} + 加速 {result.dp_hot.accel_kPa:+.2f}/{result.dp_cold.accel_kPa:+.2f} + 静压 {result.dp_hot.gravity_kPa:+.2f}/{result.dp_cold.gravity_kPa:+.2f} kPa"),
        ("",),
        ("四、采用文献关联式、物性引擎与工程校核审计信息",),
        ("单相关联式 (热/冷)", f"{sv.sp_corr_hot} / {sv.sp_corr_cold}", "蒸发 / 冷凝关联式", f"{sv.evap_corr} / {sv.cond_corr}", f"两相压降: {sv.tp_dp_corr}"),
        (
            "蒸发数值假设与 Longo 口径",
            f"高干度过渡: {'开启 (x>' + f'{sv.evap_dryout_onset:.2f})' if sv.evap_dryout_blend else '关闭（仅数值假设）'}",
            "模型触发段数 (热/冷)",
            f"{rgh.dryout_model_triggered_segs} / {rgc.dryout_model_triggered_segs}",
            f"Longo 面积口径={sv.longo_evap_area_basis} | h₀={sv.longo_h0_mode}",
        ),
        ("同工质参考（待核实）", "按相态及指标分组", "未匹配工况", "全库统计见表三", "不可作为精度承诺"),
        *[("热侧" if r["side"] == "hot" else "冷侧", r["fluid"], r["label"], r["corr"], r["summary"]) for r in refs],
        ("流道基准", "Dh=2b/Φ", "换热面积", "A_plate", "Huang 核沸腾用气泡直径 d_b"),
        *[("计算几何", r["corr"], "热侧" if r["side"] == "hot" else "冷侧", r["label"],
           r["geometry_basis"]["applied"]) for r in refs],
        *[("原文几何", r["corr"], r["geometry_basis"]["original_diameter"],
           r["geometry_basis"]["original_area"], r["geometry_basis"]["note"]) for r in refs],
        *[("参考几何待核实", note, "", "", "") for note in sorted({n for r in refs for n in r["geometry_notes"]})],
        (
            "物性模式 / 实际后端",
            f"{sv.property_backend} ({result.backend_hot} + {result.backend_cold})",
            "分段数 / 收敛与物性域",
            f"N_req={sv.n_segments}, N_act={len(result.segments)}, {'已收敛' if result.converged else '未收敛'} [{result.solver_method}] ({result.iterations} iter)",
            f"物性域: {'正常' if result.property_domain_valid else '⚠超限/回退'} | 标定倍率 ht(热/冷)={sv.effective_ht_scale('hot'):.4f}/{sv.effective_ht_scale('cold'):.4f}, dp(热/冷)={sv.effective_dp_scale('hot'):.4f}/{sv.effective_dp_scale('cold'):.4f}",
        ),
        ("关联式适用性", result.correlation_domain_note or "未触发关联式限用条件", "设计限值",
         "通过" if result.design_limits_ok else "未通过", "详见告警"),
        ("网格加密复核", result.mesh_verification.status, "实际网格序列",
         " → ".join(map(str, result.mesh_verification.grids)), result.mesh_verification.message),
        *[("网格比较", f"{step.coarse_n}→{step.fine_n}",
           f"ΔQ={step.q_change_pct:.3g}%, ΔP本体={step.hydraulic_dp_change_pct:.3g}%, ΔP净={step.net_dp_change_pct:.3g}%",
           f"ΔTout={step.outlet_temperature_change_K:.3g} K, ΔTwall={step.min_wall_temperature_change_K:.3g} K",
           f"Δ相区={step.zone_change_pp:.3g} pp, Δx={step.outlet_quality_change:.3g}; {'通过' if step.stable else '未通过'}")
          for step in result.mesh_verification.steps],
        *[("相区分辨率", f"{step.coarse_n}→{step.fine_n}", step.phase_note, "", "")
          for step in result.mesh_verification.steps if step.phase_note],
        ("耦合验收", f"压力残差 {result.pressure_residual_kPa:.4g} kPa", "多流程网络", "通过" if result.multipass_converged else "未通过", "综合设计检查通过" if result.design_limits_ok else "综合设计检查未通过"),
        ("承压与设计限值", f"P_des={a.P_design_MPa:.2f} MPa, T_des={a.T_design_C:.1f}°C", "接管布置", f"{ps.nozzle_layout} 型 ({ps.label})", f"壁面黏度修正: {'启用' if sv.enable_wall_viscosity else '关闭'}"),
        ("工程适用边界说明", "本计算书基于公开文献通用关联式，用于热力/水力校核与方案初筛；正式报价建议结合实测板型标定，且不替代 ASME / GB 150 承压强度机械设计。", "", "", ""),
    ]
    for side, check in result.film_comparison.items():
        rows.append(("两相换热系数对照", check.summary, "热侧" if side == "hot" else "冷侧",
                     "相同两相段，未加油修正与标定", "差值不代表实测误差，不参与选型"))
    for side, check in result.longo_boiling.items():
        rows.append(("Longo 蒸发敏感性", check.summary, "热侧" if side == "hot" else "冷侧",
                     "固定两相段，油修正前", "单项变化，不参与选型"))
    for side, check in result.longo_comparison.items():
        rows.append(("Longo 整体判据对照", check.summary, "热侧" if side == "hot" else "冷侧",
                     "固定温压曲线", "不参与选型"))
    if result.warnings:
        for idx_w, w_txt in enumerate(result.warnings, start=1):
            rows.append((f"校核预警 #{idx_w}", w_txt, "", "", ""))
    else:
        rows.append(("工程校核结论", "无预警：热力收敛、设计压力/温度、防冻裕度及本体水力压降均在设定限值内。", "", "", ""))

    r_idx = 3
    for row in rows:
        if len(row) == 1 and row[0]:
            ws.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=5)
            cell = ws.cell(row=r_idx, column=1, value=row[0])
            cell.font = sec_font
            cell.fill = sec_fill
        elif len(row) > 1:
            for c_idx, val in enumerate(row, start=1):
                cell = ws.cell(row=r_idx, column=c_idx, value=val)
                cell.font = hdr_font if row[0] == "参数项目" else body_font
        if row[0] in ("Longo 蒸发敏感性", "两相换热系数对照"):
            ws.row_dimensions[r_idx].height = 190
            for cell in ws[r_idx]:
                cell.alignment = Alignment(wrap_text=True, vertical="center")
        if len(row) == 5 and row[0] in ("热侧", "冷侧", "净间隙来源 (热/冷)", "单流道有效区 (热/冷 mL)", "原文几何", "平均流道间隙 b (mm)", "参考几何待核实", "关联式适用性", "Longo 整体判据对照"):
            ws.row_dimensions[r_idx].height = 58
            for cell in ws[r_idx]:
                cell.alignment = Alignment(wrap_text=True, vertical="center")
        r_idx += 1

    for col_letter, width in (("A", 26), ("B", 24), ("C", 24), ("D", 18), ("E", 34)):
        ws.column_dimensions[col_letter].width = width

    # Sheet 2: Axial Segment Profile
    ws2 = wb.create_sheet("沿程分段分布")
    headers = [
        "段号", "位置 z (mm)", "T_hot (°C)", "T_cold (°C)", "T_wall (°C)",
        "热侧相态", "冷侧相态", "热侧干度 x", "冷侧干度 x",
        "h_hot (W/m²K)", "h_cold (W/m²K)", "U (W/m²K)", "热流密度 (kW/m²)",
        "段换热量 (W)", "热侧累计ΔP (kPa)", "冷侧累计ΔP (kPa)", "Re_hot", "Re_cold", "converged", "domain_valid", "pressure_residual_kPa", "design_limits_ok",
    ]
    ws2.append(headers)
    for c in ws2[1]:
        c.font = hdr_font
        c.fill = sec_fill
    for s in result.segments:
        ws2.append([
            s.index + 1, round(s.z_mm, 1), round(s.T_hot_C, 3), round(s.T_cold_C, 3), round(s.T_wall_C, 3),
            s.phase_hot, s.phase_cold,
            round(s.x_hot, 4) if 0.0 <= s.x_hot <= 1.0 else "-",
            round(s.x_cold, 4) if 0.0 <= s.x_cold <= 1.0 else "-",
            round(s.h_hot, 1), round(s.h_cold, 1), round(s.U, 1), round(s.q_flux_kW_m2, 2),
            round(s.Q_seg_W, 1), round(s.dP_hot_cum_kPa, 4), round(s.dP_cold_cum_kPa, 4),
            round(s.Re_hot, 1), round(s.Re_cold, 1),
            result.converged, result.property_domain_valid,
            round(result.pressure_residual_kPa, 4), result.design_limits_ok,
        ])

    # Sheet 3: Open-Literature Experimental Validation Benchmark (MAPE / Bias / Scope)
    ws3 = wb.create_sheet("实验验证基准 (MAPE_Bias)")
    ws3.append([
        "验证维度", "关联式 ID", "关联式名称", "验证状态", "全库参考点 N",
        "MAPE (%)", "Bias (%)", "±20% 命中率 (%)", "±30% 命中率 (%)",
        "适用范围", "参考工质", "参考数据源", "原文献全库说明",
    ])
    for c in ws3[1]:
        c.font = hdr_font
        c.fill = sec_fill
    for st_v in get_cached_validation_map(reference_engine(sv.property_backend)).values():
        ws3.append([
            st_v.category_cn, st_v.corr_id, st_v.display_name, st_v.status_badge, st_v.n_points,
            *st_v.rounded_metrics(),
            st_v.applicability_range, st_v.validated_fluids, st_v.dataset_sources,
            st_v.published_benchmark_note,
        ])
    for col_l, w_col in (
        ("A", 18), ("B", 22), ("C", 30), ("D", 18), ("E", 13),
        ("F", 11), ("G", 11), ("H", 14), ("I", 14), ("J", 36), ("K", 26), ("L", 34), ("M", 34),
    ):
        ws3.column_dimensions[col_l].width = w_col

    wb.save(out)
    return out


def export_result_csv(result: SimulationResult, filepath: str | Path) -> Path:
    """Export axial segment profile to UTF-8 BOM CSV (Excel-friendly, fixed 22-column schema)."""
    out = Path(filepath)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([
            "seg", "z_mm", "T_hot_C", "T_cold_C", "T_wall_C",
            "phase_hot", "phase_cold", "x_hot", "x_cold",
            "h_hot_Wm2K", "h_cold_Wm2K", "U_Wm2K", "q_flux_kWm2",
            "Q_seg_W", "dP_hot_cum_kPa", "dP_cold_cum_kPa", "Re_hot", "Re_cold", "converged", "domain_valid", "pressure_residual_kPa", "design_limits_ok",
        ])
        for s in result.segments:
            w.writerow([
                s.index + 1, f"{s.z_mm:.2f}", f"{s.T_hot_C:.3f}", f"{s.T_cold_C:.3f}", f"{s.T_wall_C:.3f}",
                s.phase_hot, s.phase_cold, f"{s.x_hot:.4f}", f"{s.x_cold:.4f}",
                f"{s.h_hot:.1f}", f"{s.h_cold:.1f}", f"{s.U:.1f}", f"{s.q_flux_kW_m2:.3f}",
                f"{s.Q_seg_W:.2f}", f"{s.dP_hot_cum_kPa:.4f}", f"{s.dP_cold_cum_kPa:.4f}",
                f"{s.Re_hot:.1f}", f"{s.Re_cold:.1f}", result.converged, result.property_domain_valid, result.pressure_residual_kPa, result.design_limits_ok,
            ])
    return out


def export_result_summary_csv(project: PHEProject, result: SimulationResult, filepath: str | Path) -> Path:
    """Export companion operating-point & terminal nozzle/channel state summary CSV (F11).

    Preserves the 22-column axial segment CSV untouched while providing independent
    traceability of inlet, last-channel-cell, and post-nozzle-flash outlet states
    (P, T, h, x, phase, local_loss_k, and pressure-drop breakdown).
    """
    out = Path(filepath)
    op = project.operating
    k_hot_json = json.dumps(op.hot.local_loss_k, ensure_ascii=False, sort_keys=True) if op.hot.local_loss_k is not None else ""
    k_cold_json = json.dumps(op.cold.local_loss_k, ensure_ascii=False, sort_keys=True) if op.cold.local_loss_k is not None else ""
    dp_loc_hot_json = json.dumps(result.dp_hot.local_losses_kPa, ensure_ascii=False, sort_keys=True) if result.dp_hot.local_losses_kPa else ""
    dp_loc_cold_json = json.dumps(result.dp_cold.local_losses_kPa, ensure_ascii=False, sort_keys=True) if result.dp_cold.local_losses_kPa else ""

    summary_rows: list[tuple[str, str, str, str]] = [
        ("meta", "project_name", project.name, ""),
        ("meta", "plate_name", project.plate.name, ""),
        ("meta", "n_total", str(project.assembly.n_total), "plates"),
        ("meta", "n_segments_req", str(project.solver.n_segments), "segments"),
        ("meta", "n_segments_act", str(len(result.segments)), "segments"),
        ("meta", "evap_dryout_blend", str(bool(project.solver.evap_dryout_blend)), ""),
        ("meta", "evap_dryout_onset", f"{float(project.solver.evap_dryout_onset):.4f}", "-"),
        ("meta", "longo_evap_area_basis", str(project.solver.longo_evap_area_basis), ""),
        ("meta", "longo_h0_mode", str(project.solver.longo_h0_mode), ""),
        ("meta", "calib_ht_scale_hot_eff", f"{project.solver.effective_ht_scale('hot'):.4f}", "-"),
        ("meta", "calib_ht_scale_cold_eff", f"{project.solver.effective_ht_scale('cold'):.4f}", "-"),
        ("meta", "calib_dp_scale_hot_eff", f"{project.solver.effective_dp_scale('hot'):.4f}", "-"),
        ("meta", "calib_dp_scale_cold_eff", f"{project.solver.effective_dp_scale('cold'):.4f}", "-"),
        ("mesh", "status", result.mesh_verification.status, ""),
        ("mesh", "grids", " -> ".join(map(str, result.mesh_verification.grids)), "segments"),
        ("mesh", "message", result.mesh_verification.message, ""),
        *[("mesh", f"{step.coarse_n}_{step.fine_n}_{key}", str(value), "")
          for step in result.mesh_verification.steps
          for key, value in vars(step).items() if key not in ("coarse_n", "fine_n")],
        ("status", "converged", str(result.converged), ""),
        ("status", "pressure_converged", str(result.pressure_converged), ""),
        ("status", "multipass_converged", str(result.multipass_converged), ""),
        ("status", "design_limits_ok", str(result.design_limits_ok), ""),
        ("status", "dp_limits_ok", str(result.dp_limits_ok), ""),
        ("status", "correlation_domain_note", result.correlation_domain_note, ""),
        ("status", "property_domain_valid", str(result.property_domain_valid), ""),
        ("status", "dryout_model_triggered_segs_hot", str(int(result.regime_hot.dryout_model_triggered_segs)), "segments"),
        ("status", "dryout_model_triggered_segs_cold", str(int(result.regime_cold.dryout_model_triggered_segs)), "segments"),
        ("status", "dryout_risk_hot", str(bool(result.regime_hot.dryout_risk)), ""),
        ("status", "dryout_risk_cold", str(bool(result.regime_cold.dryout_risk)), ""),
        ("status", "dryout_risk", str(bool(result.regime_hot.dryout_risk or result.regime_cold.dryout_risk)), ""),
        ("status", "dryout_note_hot", result.regime_hot.dryout_note if result.regime_hot.active else "", ""),
        ("status", "dryout_note_cold", result.regime_cold.dryout_note if result.regime_cold.active else "", ""),
        ("status", "warning_count", str(len(result.warnings)), ""),
        ("status", "warnings", " | ".join(result.warnings), ""),
        ("status", "pressure_residual_kPa", f"{result.pressure_residual_kPa:.6g}", "kPa"),
        ("thermal", "Q_total_kW", f"{result.Q_total_kW:.6f}", "kW"),
        ("thermal", "U_avg_Wm2K", f"{result.U_avg:.4f}", "W/(m2*K)"),
        ("thermal", "LMTD_K", f"{result.LMTD_K:.4f}", "K"),
        ("thermal", "energy_balance_err_pct", f"{result.energy_balance_err_pct:.6f}", "%"),
        # Per-side channel geometry & derivation path (R7 geometry audit)
        ("geometry", "area_model", project.plate.normalized_area_model, ""),
        ("geometry", "area_source", project.plate.area_source, ""),
        ("geometry", "port_zone_eta", f"{project.plate.port_zone_eta:.4f}", "-"),
        ("geometry", "port_collar_mm", f"{project.plate.port_collar_mm:.3f}", "mm"),
        ("geometry", "L_eff_mm", str(project.plate.L_eff_mm), "mm"),
        ("geometry", "L_flow_mm", str(project.plate.L_flow_mm), "mm"),
        ("geometry", "L_th_equiv_mm", f"{project.plate.L_th_equiv_mm:.4f}", "mm"),
        ("geometry", "W_eff_mm", str(project.plate.W_eff_mm), "mm"),
        ("geometry", "A_core_proj_m2", f"{project.plate.A_core_proj_m2:.6f}", "m2"),
        ("geometry", "A_port_band_net_m2", f"{project.plate.A_port_band_net_m2:.6f}", "m2"),
        ("geometry", "A_port_band_eff_m2", f"{project.plate.A_port_band_eff_m2:.6f}", "m2"),
        ("geometry", "A_proj_m2", f"{project.plate.A_proj_m2:.6f}", "m2"),
        ("geometry", "A_plate_m2", f"{project.plate.A_plate_m2:.6f}", "m2"),
        ("geometry", "comp_pitch_mm", str(project.plate.comp_pitch_mm), "mm"),
        ("geometry", "delta_mm", str(project.plate.delta), "mm"),
        ("geometry", "b_hot_mm", f"{project.plate.hot_channel.b_mm:.4f}", "mm"),
        ("geometry", "Phi_hot", f"{project.plate.hot_channel.Phi:.5f}", "-"),
        ("geometry", "active_volume_hot_ml", f"{project.plate.hot_channel.active_volume_ml:.6f}", "mL"),
        ("geometry", "active_volume_cold_ml", f"{project.plate.cold_channel.active_volume_ml:.6f}", "mL"),
        ("geometry", "De_hot_mm", f"{project.plate.hot_channel.De_mm:.4f}", "mm"),
        ("geometry", "b_source_hot", project.plate.hot_channel.b_source, ""),
        ("geometry", "phi_source_hot", project.plate.hot_channel.phi_source, ""),
        ("geometry", "b_cold_mm", f"{project.plate.cold_channel.b_mm:.4f}", "mm"),
        ("geometry", "Phi_cold", f"{project.plate.cold_channel.Phi:.5f}", "-"),
        ("geometry", "De_cold_mm", f"{project.plate.cold_channel.De_mm:.4f}", "mm"),
        ("geometry", "b_source_cold", project.plate.cold_channel.b_source, ""),
        ("geometry", "phi_source_cold", project.plate.cold_channel.phi_source, ""),
        # Hot side nozzle-inlet / post-distributor channel-inlet / first-cell-face / channel-exit-face / nozzle-outlet (F11, R6-08, R7-06)
        ("hot_inlet", "fluid_id", op.hot.fluid_id, ""),
        ("hot_inlet", "inlet_state_location", result.inlet_state_location_hot, ""),
        ("hot_inlet", "m_dot_kgs", f"{result.m_dot_hot_kgs:.8f}", "kg/s"),
        ("hot_inlet", "P_in_kPa", f"{result.P_hot_in_kPa:.6f}", "kPa"),
        ("hot_inlet", "T_in_C", f"{result.T_hot_in_C:.6f}", "C"),
        ("hot_inlet", "h_in_J_kg", f"{result.h_hot_in_J_kg:.3f}", "J/kg"),
        ("hot_inlet", "x_in", f"{result.x_hot_in:.6f}", "-"),
        ("hot_inlet", "phase_in", result.phase_hot_in, ""),
        ("hot_channel_inlet", "P_channel_in_kPa", f"{result.P_hot_channel_in_kPa:.6f}", "kPa"),
        ("hot_channel_inlet", "T_channel_in_C", f"{result.T_hot_channel_in_C:.6f}", "C"),
        ("hot_channel_inlet", "h_channel_in_J_kg", f"{result.h_hot_channel_in_J_kg:.3f}", "J/kg"),
        ("hot_channel_inlet", "x_channel_in", f"{result.x_hot_channel_in:.6f}", "-"),
        ("hot_channel_inlet", "phase_channel_in", result.phase_hot_channel_in, ""),
        ("hot_first_cell_inlet", "P_first_cell_in_kPa", f"{result.P_hot_first_cell_in_kPa:.6f}", "kPa"),
        ("hot_first_cell_inlet", "T_first_cell_in_C", f"{result.T_hot_first_cell_in_C:.6f}", "C"),
        ("hot_first_cell_inlet", "h_first_cell_in_J_kg", f"{result.h_hot_first_cell_in_J_kg:.3f}", "J/kg"),
        ("hot_first_cell_inlet", "x_first_cell_in", f"{result.x_hot_first_cell_in:.6f}", "-"),
        ("hot_first_cell_inlet", "phase_first_cell_in", result.phase_hot_first_cell_in, ""),
        ("hot_channel_exit", "P_channel_out_kPa", f"{result.P_hot_channel_out_kPa:.6f}", "kPa"),
        ("hot_channel_exit", "T_channel_out_C", f"{result.T_hot_channel_out_C:.6f}", "C"),
        ("hot_channel_exit", "h_channel_out_J_kg", f"{result.h_hot_channel_out_J_kg:.3f}", "J/kg"),
        ("hot_channel_exit", "x_channel_out", f"{result.x_hot_channel_out:.6f}", "-"),
        ("hot_channel_exit", "phase_channel_out", result.phase_hot_channel_out, ""),
        ("hot_nozzle_outlet", "P_out_kPa", f"{result.P_hot_out_kPa:.6f}", "kPa"),
        ("hot_nozzle_outlet", "T_out_C", f"{result.T_hot_out_C:.6f}", "C"),
        ("hot_nozzle_outlet", "h_out_J_kg", f"{result.h_hot_out_J_kg:.3f}", "J/kg"),
        ("hot_nozzle_outlet", "x_out", f"{result.x_hot_out:.6f}", "-"),
        ("hot_nozzle_outlet", "phase_out", result.phase_hot_out, ""),
        ("hot_hydraulics", "dP_hydraulic_kPa", f"{result.dp_hot.hydraulic_kPa:.6f}", "kPa"),
        ("hot_hydraulics", "dP_friction_kPa", f"{result.dp_hot.friction_kPa:.6f}", "kPa"),
        ("hot_hydraulics", "dP_port_kPa", f"{result.dp_hot.port_kPa:.6f}", "kPa"),
        ("hot_hydraulics", "dP_distributor_kPa", f"{result.dp_hot.distributor_kPa:.6f}", "kPa"),
        ("hot_hydraulics", "dP_total_kPa", f"{result.dp_hot.total_kPa:.6f}", "kPa"),
        ("hot_hydraulics", "local_loss_k", k_hot_json, "json"),
        ("hot_hydraulics", "local_losses_kPa", dp_loc_hot_json, "json"),
        # Cold side nozzle-inlet / post-distributor channel-inlet / first-cell-face / channel-exit-face / nozzle-outlet (F11, R6-08, R7-06)
        ("cold_inlet", "fluid_id", op.cold.fluid_id, ""),
        ("cold_inlet", "inlet_state_location", result.inlet_state_location_cold, ""),
        ("cold_inlet", "m_dot_kgs", f"{result.m_dot_cold_kgs:.8f}", "kg/s"),
        ("cold_inlet", "P_in_kPa", f"{result.P_cold_in_kPa:.6f}", "kPa"),
        ("cold_inlet", "T_in_C", f"{result.T_cold_in_C:.6f}", "C"),
        ("cold_inlet", "h_in_J_kg", f"{result.h_cold_in_J_kg:.3f}", "J/kg"),
        ("cold_inlet", "x_in", f"{result.x_cold_in:.6f}", "-"),
        ("cold_inlet", "phase_in", result.phase_cold_in, ""),
        ("cold_channel_inlet", "P_channel_in_kPa", f"{result.P_cold_channel_in_kPa:.6f}", "kPa"),
        ("cold_channel_inlet", "T_channel_in_C", f"{result.T_cold_channel_in_C:.6f}", "C"),
        ("cold_channel_inlet", "h_channel_in_J_kg", f"{result.h_cold_channel_in_J_kg:.3f}", "J/kg"),
        ("cold_channel_inlet", "x_channel_in", f"{result.x_cold_channel_in:.6f}", "-"),
        ("cold_channel_inlet", "phase_channel_in", result.phase_cold_channel_in, ""),
        ("cold_first_cell_inlet", "P_first_cell_in_kPa", f"{result.P_cold_first_cell_in_kPa:.6f}", "kPa"),
        ("cold_first_cell_inlet", "T_first_cell_in_C", f"{result.T_cold_first_cell_in_C:.6f}", "C"),
        ("cold_first_cell_inlet", "h_first_cell_in_J_kg", f"{result.h_cold_first_cell_in_J_kg:.3f}", "J/kg"),
        ("cold_first_cell_inlet", "x_first_cell_in", f"{result.x_cold_first_cell_in:.6f}", "-"),
        ("cold_first_cell_inlet", "phase_first_cell_in", result.phase_cold_first_cell_in, ""),
        ("cold_channel_exit", "P_channel_out_kPa", f"{result.P_cold_channel_out_kPa:.6f}", "kPa"),
        ("cold_channel_exit", "T_channel_out_C", f"{result.T_cold_channel_out_C:.6f}", "C"),
        ("cold_channel_exit", "h_channel_out_J_kg", f"{result.h_cold_channel_out_J_kg:.3f}", "J/kg"),
        ("cold_channel_exit", "x_channel_out", f"{result.x_cold_channel_out:.6f}", "-"),
        ("cold_channel_exit", "phase_channel_out", result.phase_cold_channel_out, ""),
        ("cold_nozzle_outlet", "P_out_kPa", f"{result.P_cold_out_kPa:.6f}", "kPa"),
        ("cold_nozzle_outlet", "T_out_C", f"{result.T_cold_out_C:.6f}", "C"),
        ("cold_nozzle_outlet", "h_out_J_kg", f"{result.h_cold_out_J_kg:.3f}", "J/kg"),
        ("cold_nozzle_outlet", "x_out", f"{result.x_cold_out:.6f}", "-"),
        ("cold_nozzle_outlet", "phase_out", result.phase_cold_out, ""),
        ("cold_hydraulics", "dP_hydraulic_kPa", f"{result.dp_cold.hydraulic_kPa:.6f}", "kPa"),
        ("cold_hydraulics", "dP_friction_kPa", f"{result.dp_cold.friction_kPa:.6f}", "kPa"),
        ("cold_hydraulics", "dP_port_kPa", f"{result.dp_cold.port_kPa:.6f}", "kPa"),
        ("cold_hydraulics", "dP_distributor_kPa", f"{result.dp_cold.distributor_kPa:.6f}", "kPa"),
        ("cold_hydraulics", "dP_total_kPa", f"{result.dp_cold.total_kPa:.6f}", "kPa"),
        ("cold_hydraulics", "local_loss_k", k_cold_json, "json"),
        ("cold_hydraulics", "local_losses_kPa", dp_loc_cold_json, "json"),
    ]

    for side, check in result.film_comparison.items():
        section = "film_comparison_" + side
        summary_rows.append((section, "basis", "相同两相段，未加油修正与标定，差值不代表实测误差", ""))
        for key, val in vars(check).items():
            unit = "W/(m²·K)" if key.startswith("h_") else "%" if key == "delta_pct" else ""
            summary_rows.append((section, key, "" if val is None else str(val), unit))
    for side, check in result.longo_boiling.items():
        section = "longo_boiling_" + side
        summary_rows.append((section, "basis", "固定两相段，油修正前，单项变化，不参与选型", ""))
        for key, val in vars(check).items():
            summary_rows.append((section, key, "" if val is None else str(val),
                                 "W/(m²·K)" if key.startswith(("h_", "h0_")) else ""))
    for side, check in result.longo_comparison.items():
        for key, val in vars(check).items():
            summary_rows.append(("longo_comparison_" + side, key, "" if val is None else str(val),
                                 "W/(m²·K)" if key.startswith("h_") else ""))
    for ref in project_reference_rows(project, result, lookup=get_correlation_stats):
        section = f"reference_{ref['side']}_{ref['category']}"
        for key, value in ref["geometry_basis"].items():
            summary_rows.append((section, key, value, ""))
        for key in ("fluid", "regime", "corr", "status_badge", "n", "mape", "bias", "quality_range", "geometry_notes"):
            value = ref[key]
            if key == "quality_range" and value is not None:
                value = json.dumps(value)
            if key == "geometry_notes":
                value = " | ".join(value)
            summary_rows.append((section, key, "" if value is None else str(value),
                                 "%" if key in ("mape", "bias") else ""))

    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["section", "key", "value", "unit"])
        for row in summary_rows:
            w.writerow(row)
    return out
