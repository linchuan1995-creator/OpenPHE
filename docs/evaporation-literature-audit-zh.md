# OpenPHE 蒸发沸腾与含油修正文献核查表（P0-A）

本文档记录 `work/ze-evaporation`（基线提交 `8df9b796139a3744ec80d0453b6872048524a05f`）中内置蒸发换热、两相沸腾摩擦与润滑油修正的文献核查结果，逐项区分**已核实原文/公开一手文献内容**、**待逐式核实项**以及**OpenPHE 软件附加项（限幅、过渡、外推）**。所有公式改动均以可复核文献为准，不编造实验数据或拟合系数。

---

## 1. 基线复现与运行环境声明

- **仓库与基线**：`origin/review/v019-vdi` @ `8df9b796139a3744ec80d0453b6872048524a05f`，独立 worktree 分支 `work/ze-evaporation`。
- **实际物性引擎**：Linux 沙箱环境未安装 NIST REFPROP 10 动态库（`REFPROP available: False`），本次全部复算实测使用 **CoolProp 8.1.0**（Python 3.12.16，OpenPHE 0.1.9），未进行任何静默回退冒充。Windows 本机 REFPROP 10 验收命令见总报告。
- **修改前基线核对**（`tools/check_longo_ze.py --mesh-check`，与 `docs/longo-ze-zh.md` 6 位有效数字完全一致）：
  - `HEOS` 流体参数估算 `h₀ = 3884.912182 W/(m²·K)`（旧内置 `4200 W/(m²·K)`）
  - `N=24, T_h_in=8 °C, m_c=0.40 kg/s, 120 段`：`baseline = 39.975814 kW`，`HEOS_h0 = 39.975814 kW (+0.00000%)`，`projected = 37.720056 kW (-5.64281%)`，`no_blend = 39.975814 kW (+0.00000%)`。

---

## 2. 蒸发换热与含油修正逐项文献出处对照表

| 模型 / 模块 | 文献出处（DOI / 卷期页码） | 原文公式、式号与单位 | 特征长度与换热面积口径 | 原文实验范围与工质 | OpenPHE 附加项（非原文公式） | 核验结论与处理方式 |
|---|---|---|---|---|---|---|
| **Longo2015**（蒸发） | Longo, Mancin, Righetti & Zilio (2015), *Int. J. Heat Mass Transfer* 91, 144–149, DOI `10.1016/j.ijheatmasstransfer.2015.07.078`；配套实验还原见 Longo et al. (2016), *Purdue IRACC* Paper 2166（[Purdue e-Pubs 1635](https://docs.lib.purdue.edu/iracc/1635)）及 *Int. J. Refrigeration*, DOI `10.1016/j.ijrefrig.2016.04.002`；系数复核见 JSRAE NEDO 终期报告 (2023) p. 115 | `h = max(h_cb, h_nb)`；`h_cb = 0.122 · Φ · (k_l / d_h) · Re_eq^0.8 · Pr_l^(1/3)`；`h_nb = 0.58 · Φ · h_0 · C_Ra · F(p*) · (q'' / q_0)^0.467`，`q_0 = 20000 W/m²`，`C_Ra = (Ra / 0.4)^0.1333`（SI 单位，W/(m²·K)、W/m²、m） | **2016 IRACC 全文已核实**：Eqs. (1)–(4)、Table 1 与 Nomenclature 明确定义名义投影面积 `S = N·A = N·L·W`（`278×72 mm → A=0.02 m²`，`Φ=1.24`）、`q = Q/S`、`h = Q/(S·ΔT_ln)`、`d_h = 2b`、`G = m/(n_ch·W·b)`；故 `Φ` 显式出现在 `h_cb` 与 `h_nb` 中。**2015 IJHMT 原文 PDF 受付费墙限制未逐式核对** | 2016 IRACC R1234ze(E) 138 组：`T_sat=9.9–20.2 °C`，`p_sat=0.30–0.43 MPa`，`x_in=0.19–0.30`，`x_out=0.79–1.00`，`ΔT_sup=4.6–10.3 °C`，`G=11.1–31.4 kg/(m²·s)`，`q=3.7–16.7 kW/m²`，`β=65°`、`b=2.0 mm`、`Φ=1.24`。论文报 MAD 7.1%/7.2% | 1) 求解器默认采用展开面积 `A_plate` 与 `D_h = 2b/Φ`；2) `x` 限幅 `[0.01, 0.98]`，`q_eff ≥ 500 W/m²`，`Re_eq ≥ 50`，`p* ∈ [0.01, 0.92]`；3) 假定 `Ra = 0.4 μm`（`C_Ra=1`）；4) R1234ze(E) 历史 `h_0 = 4200 W/(m²·K)` 未见逐点出处，无 `h_0` 工质回退 Cooper；5) 高干度线性过渡（默认 `x > 0.88`）、`h ∈ [300, 65000]` 限幅及 `x < 0.01` / `x > 0.99` 端点插值 | **保留历史默认 `"plate"` + `h_0=4200`** 保证旧项目向后兼容；新增正式可选配置 `longo_evap_area_basis="projected"`（严格按 `q_proj = q_plate·r`、`h_plate = h_proj/r` 保持 `Q` 与 `hA` 守恒）与 `longo_h0_mode="heos_pf"`（3884.91 W/(m²·K) 流体参数估算，标注为估算值） |
| **Amalfi2016**（蒸发换热） | Amalfi, Vakili-Farahani & Thome (2016), *Int. J. Refrigeration* 61, 166–184 (Part 1, DOI `10.1016/j.ijrefrig.2015.07.010`) & 185–203 (Part 2, DOI `10.1016/j.ijrefrig.2015.07.009`) | Part 2 Eqs. (14)–(15)，按 `Bd = (ρ_l - ρ_g) g D_h² / σ` 分支：`Bd < 4` 微尺度 `Nu = 982 · β*^1.101 · We_m^0.315 · Bo^0.320 · ρ*^(-0.224)`；`Bd ≥ 4` 宏尺度 `Nu = 18.495 · β*^0.248 · Re_v^0.135 · Re_lo^0.351 · Bd^0.235 · Bo^0.198 · ρ*^(-0.223)`，其中 `β* = β / 70°`、`ρ* = ρ_l / ρ_g`、`h = Nu·k_l/D_h`（SI） | Part 1 Eq. (18) / Part 2 Eq. (15) 后：`D_h = 2b/Φ`，轴向截面积 `A_ch = b·W`；换热面积口径在汇总 1903 点中受各数据源影响，OpenPHE 按 `A_plate` 求解并在 `geometry.py` 标为待核 | 汇总 1903 点、18 种工质；边际范围已录入 `amalfi.py`（Part 2 Tables 4–5：`Bd` 1.89–3.76 / 4.33–78.9，`β*` 0.429–0.929 / 0.400–1.000，`Bo` 2.97e-5–4.05e-3 / 1.15e-4–3.75e-3） | 1) `x ∈ [0.01, 0.98]`，`q_eff ≥ 500 W/m²`，`Bo ≥ 1e-6`，`Re_lo, Re_v ≥ 10`；2) `Bd=4` 处保留原文双支跳变（未平滑）；3) 高干度过渡（可配）、`[300, 65000]` 限幅及 `x < 0.01 / x > 0.99` 端点插值 | 两支系数与 `β_max = 70°` 核对一致；保留 `amalfi.py` 无量纲域外诊断告警，不截断方程本身 |
| **Amalfi2016DP**（沸腾摩擦压降） | Amalfi, Vakili-Farahani & Thome (2016, Part 2), *Int. J. Refrigeration* 61, 185–203, DOI `10.1016/j.ijrefrig.2015.07.009`, Eqs. (7)–(8), Table 3 | `f_F = 15.698 · C · We_m^(-0.475) · Bd^0.255 · ρ*^(-0.571)`，`C = 2.125 · β*^9.993 + 0.955`，`β* = β / 70°`；`dP/dz = 2·f_F·G²/(ρ_h·D_h) = (4·f_F)·G²/(2·ρ_h·D_h)`（Darcy = 4 × Fanning） | `D_h = 2b/Φ`，`G = m / (n_ch·b·W)`，均相密度 `ρ_h`（仅沸腾，不适用于冷凝） | 1513 点沸腾数据，Table 3 边际范围：`Bd ∈ [2.40, 49.1]`，`β* ∈ [0.429, 0.929]`，`ρ* ∈ [19.1, 1350]`，`We_m ∈ [0.0267, 150]` | `x < 0.02` 与 `x > 0.98` 向单相摩擦梯度线性过渡；冷凝自动改用 `MSH1986` 并告警 | `8df9b79` 已完成 `4·f_F` 与直接 `Pa/m` 梯度计算；压降选型仍建议与 `Friedel1979` / `MSH1986` 对照 |
| **Huang2012**（蒸发） | Huang, Sheer & Bailey-McEwan (2012), *Int. J. Refrigeration* 35(2), 325–335, DOI `10.1016/j.ijrefrig.2011.11.002`；作者学位论文 Huang (2011), Wits Univ., Eq. 7.2 | `h = 1.87×10⁻³ · (k_l / d_b) · (q''·d_b / (k_l·T_sat))^0.56 · (h_fg·d_b² / α_l²)^0.31 · Pr_l^0.33`；`d_b = 0.0146·θ·sqrt(2σ / (g(ρ_l - ρ_g)))`，`θ = 35°`（`T_sat` 为开尔文 K） | 核沸腾项特征长度为气泡脱离直径 `d_b`（无波纹角乘子）；流道压降仍用 `D_h = 2b/Φ`；面积口径标注待核 | 222 点工业板换**过量供液（flooded）**蒸发：R134a、R507A（另 2 点 NH₃/R12），`β=28°–60°`，`q''=1.85–10.75 kW/m²`，`G=5.6–52.25 kg/(m²·s)`，`x=0.21–0.95`，`T_sat=1.9–13.04 °C` | 1) 已修正论文印刷遗漏的 `d_b²` 无量纲幂次（与 Huang 2011 论文一致）；2) `review/v019-vdi` 已移除历史人为角度乘子 `beta_fac`；3) `q_eff ≥ 500 W/m²`、高干度过渡、`[300, 65000]` 限幅与端点插值 | 核沸腾式与作者论文 Eq. 7.2 一致；干式蒸发与高干度工况须复核，告警已保留 |
| **HanLeeKim2003**（蒸发） | Han, Lee & Kim (2003), *Appl. Therm. Eng.* 23(10), 1209–1225, DOI `10.1016/S1359-4311(03)00061-9` | `Nu = Ge_1 · Re_eq^(Ge_2) · Pr_l^0.4 · Bo_eq^0.3`；`Ge_1 = 2.81 · (p / D_h)^(-0.041) · θ_rad^(-2.83)`；`Ge_2 = 0.746 · (p / D_h)^(-0.082) · θ_rad^0.61`，`θ_rad = π/2 - β_flow`（弧度，水平轴夹角） | `D_h = 2b/Φ`（程序口径）；面积与角度基准待原文逐式复核，程序按水平轴角 `θ = 90° - β_flow` 输入 | R410A、R22；三款 BPHE，水平轴角 `20°、35°、45°`（流向角 `70°、55°、45°`）；`G=13–34 kg/(m²·s)`，`q''=2.5–8.5 kW/m²`，`x=0.15–0.95`，`T_evap=5/10/15 °C` | 1) `β_flow` 限幅 `[45°, 70°]`，`β_flow < 45°` 施加未经标定的软板衰减 `(max(20, β_flow)/45)^0.35`；2) `x ∈ [0.01, 0.98]`、`q_eff ≥ 500`、`Bo_eq ≥ 1e-6`、高干度过渡、`[300, 65000]` 限幅与端点插值 | 域外工质/质量流速/热流密度/角度均在求解告警中逐项提示；不建议直接外推至 R1234ze(E) 高 G 选型 |
| **oil_correction_factors**（含油修正） | 原代码注释曾引用 Shen & Groll (2005), *HVAC&R Research* 11(3), 341–369 (DOI `10.1080/10789669.2005.10391142`) 及 Longo (2012) | **核查结果：原代码系数并非上述文献的发表关联式。** Shen & Groll (2005) 为综述论文，明确指出润滑油影响因油种/黏度/溶解度/发泡而异，“无法归纳出普适单一方程”；Longo (2012)（*ASME JHT* 134:101801 / *IJR* 35:952）为无油纯工质实验 | 乘子直接作用于两相段 `h`（蒸发及工程版冷凝）与局部摩擦梯度 `dP/dz`；`oil_free=True` 或 `oil_conc_pct ≤ 0` 时严格返回 `(1.0, 1.0)` | 综述定性规律：低含油低干度可能因发泡略增传热，高干度油膜富集使传热下降、摩擦上升 | OpenPHE 自定义分段经验趋势：`htc_mult = clip(1 + foam - degrad, 0.55, 1.06)`，`dp_mult = min(1.85, 1 + 0.065·w·(0.7 + 1.4·x))`（蒸发），**未经板换含油实验标定** | 已修正代码注释与文档说明，明确标为 **OpenPHE 未标定工程趋势假设**；保持数值公式向后兼容，无油工况严格 1.0 |

---

## 3. 蒸发局部换热系数作用顺序（`eval_evaporation` → `_finish_evaporation`）

为便于 P0-B 干涸敏感性复算与排查，以下严格记录当前执行顺序（`src/openphe/correlations/two_phase.py`）：

1. **前置限幅**：`xc = clip(x, 0.01, 0.98)`；`q_eff = max(|q_plate|, 500.0)`（W/m²）。
   - 若选 `Longo2015` 且 `longo_evap_area_basis == "projected"`：记 `r = A_plate / A_proj`，按热负荷守恒计算 `q_in = max(|q_plate| · r, 500.0)`，以 `q_in` 进入 `_longo_terms` 求出 `h_proj = max(h_cb, h_nb)`，再按 `hA` 守恒回算 `h_tp = h_proj / r`（等价于 `projected_to_plate(plate, h_proj)`）。
2. **高干度数值过渡（可配置，属数值假设）**：若 `settings.evap_dryout_blend=True` 且 `x > x_onset`（默认 `x_onset = 0.88`，可配 `[0.50, 0.98]`），计算未标定纯汽单相 `h_g`，按线性权重 `w = clip((x - x_onset) / (1.0 - x_onset), 0, 1)` 做 `h_tp = (1 - w)·h_tp + w·h_g`。
   - **重要声明**：即使设 `evap_dryout_blend=False` 关闭该过渡，第 1 步的 `xc ≤ 0.98`、第 4 步的 `[300, 65000]` 限幅与第 5 步的 `x > 0.99` 单相端点过渡**仍然存在**，因此关闭过渡仍属于“无干涸衰减数值假设”，**不是**原文献未修饰纯公式。
3. **传热标定倍率**：`h_tp *= clip(settings.calib_ht_scale, 0.2, 5.0)`。
4. **数值安全上下限**：`h_tp = clip(h_tp, 300.0, 65000.0)`。
5. **单相端点连续过渡（`_endpoint_htc`）**：当 `x < 0.01` 或 `x > 0.99` 时，线性过渡至对应侧单相液/汽关联式 `h_sp`（保证相边界连续）。
6. **含油修正（在 `segmented.py` 中施加）**：`h_val *= oil_h`（无油系统严格 `1.0`）。

---

## 4. `segmented.py` 耦合求解中的更新与冻结机制核查

核查 `src/openphe/solver/segmented.py` 的两套逆流求解路径：
- **打靶法（`march_profile`）**：每段内最多 `n_sub` 次子迭代（默认 `n_sub=1`，开启壁温黏度且外层 `outer ≥ 1` 精修时 `n_sub=2`）；每段更新 `T_w_est`、`h_h/h_c/U_i`、`q_seg` 和 `q_flux_prev = max(500, q_seg / dA)`，若出口面出现温度交叉则对 `[0, q_seg]` 二分截断以保证第二定律非交叉；外层 `outer` 循环（最多 24 步）联立更新轴向压力分布 `P_h_prof`、`P_c_prof`（`0.75` 松弛）、多流程因子 `F_eff_active` 并检查 `max_dp_change < 0.25 kPa`、`dF_eff < 1e-3`、`profile_residual < 1`、`inlet_dh < 5 J/kg`。
- **联立边值法（`solve_bvp_counterflow`）**：打靶法触碰夹点、能量残差 > 0.10% 或第二定律越界时自动启用；组装 `2(N+1)×2(N+1)` 线性系统同步求解节点焓值；**冻结规则**：`recompute_htc = (it < 3) or (it < 24 and it % 3 == 0)`（第 24 次内迭代后冻结 `U_arr` 以抑制相变/干涸单元极限环振荡），第 9 步后 `U_arr` 采用 `0.45` 松弛；收敛后以最终中点状态和 `q_arr[i]` 独立重算一遍所有分段 `h_h, h_c, U, dP` 生成最终沿程分布。
- **三类干涸信息分离**：
  1. **数值过渡触发（Model Trigger）**：记录 `evap_dryout_blend` 开关、`evap_dryout_onset` 阈值以及最终两相段中 `x > onset` 的实际触发段数（`regime.dryout_model_triggered_segs`）。
  2. **工程风险告警（Engineering Warning）**：`diagnostics.py` 中基于 `x > 0.78` 且 `(q > 28 kW/m² 或 Bo > 1.4e-3)` 的经验预警（`regime.dryout_risk`），独立于是否开启数值衰减过渡。
  3. **实测干涸（Experimental Dryout）**：当前代码库**无**板换干涸起始干度实验关联式或 R1234ze(E) 干涸实测样本，所有干涸相关结果均标为数值假设/未实测验证。
