# R1234ze(E) 蒸发关联式核查、干涸敏感性与 570×495 mm 选型对照报告（P0-A / P0-B / P0-C）

> **运行环境与物性声明**：本报告全部数值均在 Linux 开发容器内基于 **CoolProp 8.1.0 (HEOS)**、Python 3.12.16、OpenPHE 0.1.9（分支 `work/ze-evaporation`，基线 `8df9b796139a3744ec80d0453b6872048524a05f`）实测生成。**本机未安装 NIST REFPROP 10 DLL（`REFPROP available: False`）**，未进行任何静默回退冒充；Windows 本机 REFPROP 10 复算命令见第 7 节。
>
> **工程适用声明**：大型蒸发器 `570×495 mm` 的板厚（`0.40 mm`）、角孔直径（`110 mm`）、板片数区间、允许压降、目标过热度及 `30% MPG` 热侧工况均为**研究合成边界**，**不得据此签发正式设备选型结论**；实际选型须以图纸、实测单流道容积/板厚与独立 R1234ze(E) 蒸发实验数据复核为准。

---

## 一、核心结论先行：哪些假设翻转了选型片数、影响多少片、哪些缺实测证据

在 `570×495 mm`（研究假设：`b = 2.01 mm, Φ = 1.24, Dh = 3.24194 mm, V_ch = 567.1215 mL`；热侧 `30% MPG`、冷侧 `R1234ze(E)` 蒸发进口 `2 °C, x_in = 0.22`）的四组合成选型边界下（基线：`Longo2015` 展开面积 `A_plate`、`h₀ = 4200`、干涸过渡 `x > 0.88`、`Friedel1979`、`n_segments = 40` 固定网格）：

1. **Longo 蒸发面积口径（`A_plate` vs `hA` 守恒 `A_proj`）——在热力/过热度主导工况下剧烈翻转选型结论，在纯压降受限工况下片数不变**：
   - **S1（热负荷 `152.5 kW` + 脚本过热度 `ΔT_sh ≥ 5.0 K`）**：基线原生最小片数 `N = 58`、叠加 `SH ≥ 5 K` 后 `N = 70`；改用 `projected`（`hA` 守恒换算）后，原生 `N` 激增 **+36 片**（`58 → 94`），且在上限 `N ≤ 96` 内**无法达到 `SH ≥ 5.0 K`**（`N = 94` 时 `ΔT_sh` 仅 `3.62 K`）。
   - **S2（OpenPHE 原生 `T_cold_out ≥ 5.0 °C`）**：基线原生 `N = 64`、组合 `N = 70`；改用 `projected` 后在 `N ≤ 96` 内**无可行解**（`N = 96` 时 `ΔT_sh = 3.73 K`）。
   - **S4（近饱和/干涸边界 `177 kW + SH ≥ 1.5 K`）**：基线 `N = 72`（原生）/ `82`（组合）；改用 `projected` 后在 `N ≤ 96` 内**无可行解**（`N = 96` 出口仍为两相 `x = 0.9821`）。
   - **S3（冷侧压降受限 `ΔP_cold ≤ 45 kPa`）**：`plate` 与 `projected` 均为 **`N = 62`（ΔN = 0 片）**，因为相邻候选 `N = 60` 均因冷侧本体压降超限（`47.00 / 45.81 kPa > 45 kPa`）被拒；但 `projected` 仍使出口过热度下降 `1.38 K`（`12.88 → 11.50 K`）。
2. **固定干度 `x > 0.88` 过渡处理（`0.80 / 0.88 / 0.95 / off`）——在过热度边界与近饱和边界显著翻转片数（可达 `-26` 至 `+14` 片），且关闭过渡在高压降工况会引发收敛退化**：
   - **整机单工况翻转实证（`large_near_sat`, `N=40, 1.36 kg/s`）**：`d = 0.80 / 0.88` 时出口为**湿两相**（`x = 0.9920 / 0.9995`，不得判为正过热度）；调至 `d = 0.95` 或 `off` 时出口直接翻转为**过热蒸汽**（`ΔT_sh = 1.04 / 2.21 K`）。
   - **整机单工况过热度跨线实证（`large_sh_boundary`, `N=60, 1.05 kg/s`）**：基线 `d = 0.88` 时 `ΔT_sh = 4.69 K`（未过 `5.0 K` 线）；`d = 0.80` 降至 `3.64 K`（`-1.05 K`）；`off` 升至 `5.70 K`（`+1.00 K`，**跨过 `5.0 K` 合格线**）。
   - **选型片数影响**：
     - **S1（`SH ≥ 5 K`）**：`d = 0.80 → 0.88 → 0.95 → off` 组合最小片数为 **`84 (+14) → 70 (0) → 48 (-22) → 44 (-26)`**；
     - **S2（原生 `T_cold_out ≥ 5 °C`）**：原生 `N` 为 **`74 (+10) → 64 (0) → 56 (-8) → 52 (-12)`**，组合 `N` 为 **`84 (+14) → 70 (0) → 56 (-14) → 52 (-18)`**；
     - **S4（近饱和 `SH ≥ 1.5 K`）**：`d = 0.80` 在 `N ≤ 96` 内**无组合可行解**（`N = 82` 仍为两相 `x = 0.9998`），`d = 0.88 → 0.95 → off` 为 **`82 (0) → 72 (-10) → 38 (-44)`**（注：`N = 38` 跳至高压降分支，详见第 5 节非单调机理）；
     - **S3（压降受限）**：`d = 0.80 / 0.88 / 0.95` 均为 **`N = 62 (0)`**；但 **`off` 跳增至 `N = 86 (+24)`**，原因并非传热不足，而是关闭平滑过渡后在 `x = 0.99` 处形成更陡峭的 `h(x)` 阶跃，导致 `N = 62..84` 触发外层迭代残差未闭合（相邻 `N = 84` 拒绝原因为 `[原生]未收敛/夹点`）。
3. **本批次发现的其他主导敏感项（量级不亚于甚至超过网格误差）**：
   - **Longo `h₀`（`4200` vs `HEOS 3884.91 W/(m²·K)`）**：在 570×495 mm 四组选型场景（`G_cold ≈ 22–69 kg/(m²·s)`）下对流沸腾项 `h_cb` 主导（`h_cb > h_nb`），故 `h₀` 变化造成 **`ΔN = 0`、`ΔQ = 0.0000%`**；仅在极低 `G` / 高 `q` 核沸腾主导区（见 `local_scan.csv` 及旧例 `N=46, m_c=0.10`）生效。
   - **几何测量歧义（净间隙 `2.01 mm` vs 峰谷 `b_press = 2.01, kb = 0.92 → b = 1.8492 mm`）**：在压降受限工况 S3 使最小片数增加 **+10 片**（`62 → 72`，冷侧压降抬升约 `+34%`）；在热力/过热度主导工况 S1/S2/S4 因 `G` 升高且出口饱和露点下降，使 `N` 反向减少 `-20` 至 `-38` 片。
   - **蒸发传热关联式（`Longo2015` vs `Amalfi2016`）与两相压降模型（`Friedel1979` vs `MSH1986` vs `Amalfi2016DP`）**：S3 中 `Amalfi2016` 需 `N = 72 (+10)`（且 S1/S2/S4 在 `N ≤ 96` 无法达标）；两相压降模型在 S3 造成 **14 片跨度**（`Amalfi2016DP: 52 (-10)`、`Friedel1979: 62 (0)`、`MSH1986: 66 (+4)`）。
4. **目前仍缺乏实测证据的项目（不得宣称已验证精度）**：
   - OpenPHE 内置基准库对 R1234ze(E) 蒸发换热与沸腾压降的逐点独立实验样本数均为 **N = 0**；
   - Longo et al. (2015) *IJHMT* 91:144–149 原文 PDF（付费墙）逐式核对仍待补齐（本次已从开放获取全文 Longo et al. 2016 *Purdue IRACC* Paper 2166 核实其实验还原采用名义投影面积 `S = N·L·W` 与 `d_h = 2b`）；
   - R1234ze(E) 在大型 `570×495 mm` 板片高干度干涸起始干度 `x_dryout` 与干涸后衰减规律、润滑油影响实测数据以及本机 Windows **NIST REFPROP 10** 实测复核均缺失。

---

## 二、代码与配置改动汇总（P0-A / P0-B）

在不破坏旧项目默认结果的前提下，将原本依赖脚本临时 monkey-patch 的蒸发假设正式纳入配置、求解、诊断、UI 与导出链路：

| 层次 | 改动文件 | 改动内容与兼容性 |
|---|---|---|
| 文献出处与注释 | `docs/evaporation-literature-audit-zh.md`、`src/openphe/correlations/geometry.py`、`src/openphe/correlations/two_phase.py` | 新增逐项文献核查表（Longo 2015/2016、Amalfi 2016、Huang 2012、Han 2003、含油修正）；明确标注 `oil_correction_factors` 为 **OpenPHE 未标定工程趋势假设**（非 Shen & Groll 2005 或 Longo 2012 发表关联式）；记录 Longo 2016 IRACC 全文面积与 `d_h=2b` 证据 |
| 正式求解配置 | `src/openphe/models/project.py` | `SolverSettings` 新增 4 项向后兼容字段及严格类型/范围校验：`evap_dryout_blend: bool = True`、`evap_dryout_onset: float = 0.88`（`[0.50, 0.98]`）、`longo_evap_area_basis: str = "plate"`（`plate` / `projected`）、`longo_h0_mode: str = "legacy"`（`legacy` / `heos_pf`）。旧项目 JSON 缺省加载时严格复现 `8df9b79` 结果 |
| 关联式与求解耦合 | `src/openphe/correlations/two_phase.py`、`src/openphe/solver/diagnostics.py`、`src/openphe/solver/segmented.py` | `eval_evaporation` 与 `_finish_evaporation` 原生支持上述 4 项配置（`projected` 严格按 `q_proj = q_plate·r`、`h_plate = h_proj/r` 保持 `Q` 与 `hA` 守恒）；`TwoPhaseRegimeSummary` 分离记录模型触发（`dryout_model_enabled / onset / triggered_segs`）与工程风险告警（`dryout_risk`）；非默认假设触发显式预警；`tools/check_longo_ze.py` 移除 `unittest.mock.patch`，改用正式配置复算，基线与修改前 **6 位有效数字完全一致** |
| 全端一致性 | `src/openphe/gui/correlation_panel.py`、`src/openphe/web/static/index.html`、`src/openphe/web/static/app.js`、`src/openphe/io/export.py` | Qt 界面、Web 界面、`/api/solve`、`/api/size`、Excel 计算书与摘要 CSV 同步接入全部 4 项配置及模型触发段数 |

---

## 三、局部扫描结果（P0-C，270 个局部工况点）

数据文件：`docs/ze_p0_study/local_scan.csv`；局部曲线见图 `docs/ze-evaporator-local.svg`。

- 扫描条件：`R1234ze(E)`，`T_sat = 2.0 °C`（`P_sat = 232.957 kPa`），`q'' = 10 kW/m²`，`b = 2.01 mm, Φ = 1.24, D_h = 3.24194 mm`；`β ∈ {30°, 45°, 60°}`，`G ∈ {10, 25, 50, 75, 100, 150} kg/(m²·s)`，`x ∈ {0, 0.005, 0.01, 0.25, 0.50, 0.78, 0.80, 0.85, 0.88, 0.90, 0.95, 0.98, 0.99, 0.995, 1.0}`。
- 关键特征：
  - **对流 vs 核沸腾分界**：`G = 10 kg/(m²·s)` 低流速区 Longo 处于核沸腾主导，此时 `h₀: 4200 → 3884.91` 使局部 `h` 下降 `-7.50%`，`plate → projected` 使 `h` 下降 `1.24^(0.467-1) - 1 = -10.86%`；而当 `G ≥ 25–50 kg/(m²·s)` 且 `x ≥ 0.25` 时 `h_cb` 迅速超过 `h_nb`，此时 `h₀` 不再影响 `h`，而 `plate → projected` 使局部 `h` 精确下降 `1/1.24 - 1 = -19.35%`！
  - **高干度过渡行为**：以 `β = 60°, G = 50, x = 0.90` 为例，`d = 0.80 < 0.88 < 0.95 = off` 严格单调；即使 `dryout = off`，在 `x = 0.995` 处仍因 `_endpoint_htc` 向单相汽相线性过渡而下降（证实 `off` 仍为数值假设）。
  - **局部两相摩擦梯度差异**：`β = 60°, G = 100, x = 0.95` 时 `Friedel1979` / `MSH1986` 显著高于 `Amalfi2016DP`（约 1.8–2.3 倍），与 `docs/friction-gradient.svg` 结论一致。

![R1234ze(E) 局部蒸发换热系数与两相摩擦压降梯度](ze-evaporator-local.svg)

---

## 四、整机耦合复算与独立网格验证（P0-C）

### 4.1 整机耦合对照（`docs/ze_p0_study/full_unit_scan.csv`，共 72 组）

旧四组 Longo 算例（`526×246 mm`）完全复现基线趋势；新增 `570×495 mm` 大型蒸发器关键边界如下表（`30% MPG` 热侧，`n_segments = 40`）：

| 工况 | 模型 / 几何假设 | `Q` (kW) | `ΔQ` (%) | 出口相态 | `x_out` | `ΔT_sh` (K, 实压露点) | `ΔP_c,hyd` (kPa) | 触发段 | 风险告警 | 收敛 |
|---|---|---:|---:|---|---:|---:|---:|---:|---|---|
| `large_wet` (`N=40, 1.60 kg/s`) | Longo plate (0.88) | 212.972 | 0.00 | `two_phase` | 0.9811 | — (湿出口) | 64.07 | 3 | True | True |
| `large_wet` | Longo projected (0.88) | 200.965 | -5.64 | `two_phase` | 0.9400 | — (湿出口) | 62.08 | 1 | True | True |
| `large_wet` | Longo plate (off / 0.80 / 0.95) | 215.68 / 210.43 / 214.96 | +1.27 / -1.19 / +0.93 | `two_phase` | 0.990 / 0.973 / 0.987 | — (湿出口) | 63.37–64.67 | 0 / 5 / 1 | True | True |
| `large_near_sat` (`N=40, 1.36 kg/s`) | Longo plate (0.88) | 187.841 | 0.00 | **`two_phase`** | 0.9995 | — (湿出口) | 49.30 | 4 | True | True |
| `large_near_sat` | Longo projected (0.88) | 178.473 | -4.99 | `two_phase` | 0.9615 | — (湿出口) | 47.25 | 2 | True | True |
| `large_near_sat` | Longo plate (`0.95` / `off`) | 189.248 / 190.727 | +0.75 / +1.54 | **`vapor`** | 1.500 | **1.04 / 2.21** | 48.92 / 48.26 | 2 / 0 | True | True |
| `large_sh_boundary` (`N=60, 1.05 kg/s`) | Longo plate (0.88) | 152.782 | 0.00 | `vapor` | 1.500 | **4.69** | 15.55 | 4 | True | True |
| `large_sh_boundary` | Longo projected (0.88) | 148.746 | -2.64 | `vapor` | 1.500 | **0.34 (-4.35 K)** | 15.36 | 5 | True | True |
| `large_sh_boundary` | Longo plate (`0.80` / `off`) | 151.778 / 153.726 | -0.66 / +0.62 | `vapor` | 1.500 | **3.64 / 5.70** | 15.85 / 15.32 | 9 / 0 | True | True |
| `large_sh_boundary` | `Amalfi2016` (0.88) | 134.919 | -11.69 | **`two_phase`** | 0.9299 | — (湿出口) | 14.90 | 2 | True | True |
| `large_sh_boundary_kb092` | `b = 1.8492 mm` (Longo plate) | 154.548 | +1.16 vs `2.01` | `vapor` | 1.500 | **7.05 (+2.36 K)** | 20.04 (+28.9%) | 4 | True | True |
| `large_dp_boundary` (`N=60, 1.85 kg/s`) | `Friedel1979` / `MSH1986` / `AmalfiDP` | 277.52 / 278.17 / 276.84 | — | `vapor` | 1.500 | 13.19 / 14.32 / 11.59 | **47.00 / 53.51 / 36.80** | 4 / 3 / 4 | True | True |
| `large_dp_boundary_kb092` | `b = 1.8492 mm` (`Friedel1979`) | 279.570 | — | `vapor` | 1.500 | 16.39 | **62.91 (+33.9%)** | 3 | True | True |

> **关键机制**：在 `large_sh_boundary` 上，`Longo plate → projected` 仅使总换热量 `Q` 下降 `2.64%`，但出口过热度骤降 **`4.35 K`**（`4.69 → 0.34 K`），因为绝大部分热量被汽化潜热吸收，进入过热区的微弱余量对 `Q` 极其敏感。

![570x495 mm R1234ze(E) 蒸发器沿程温度、换热系数与累计压降曲线](ze-evaporator-profiles.svg)

### 4.2 独立网格验证（`docs/ze_p0_study/mesh_check.csv`，40 / 80 / 120 段独立运行 + 单独自动加密）

| 工况 | 模式 | 请求段数 | 实际段数 | 网格序列 | 网格状态 | `Q` (kW) | 相对 120 段 `ΔQ` (%) | `ΔT_sh` (K) | `ΔP_c,hyd` (kPa) |
|---|---|---:|---:|---|---|---:|---:|---:|---:|
| `large_wet` | `fixed_40 / 80 / 120` | 40 / 80 / 120 | 40 / 80 / 120 | 各自独立 | `fixed` | 212.972 / 212.930 / 212.945 | +0.013 / -0.007 / 0.000 | — (湿) | 64.07 / 64.07 / 64.07 |
| `large_wet` | `auto_from_40` | 40 | 90 | `40→60→90` | `stable` | 212.943 | -0.001 | — (湿) | 64.07 |
| `large_near_sat` | `fixed_40 / 80 / 120` | 40 / 80 / 120 | 40 / 80 / 120 | 各自独立 | `fixed` | 187.841 / 187.967 / 187.976 | -0.072 / -0.005 / 0.000 | 湿 / 湿 / 0.005 | 49.30 / 49.27 / 49.27 |
| `large_near_sat` | `auto_from_40` | 40 | 120 | `40→60→90→120` | `limit` | 187.976 | 0.000 | 0.005 | 49.27 |
| `large_sh_boundary` | `fixed_40 / 80 / 120` | 40 / 80 / 120 | 40 / 80 / 120 | 各自独立 | `fixed` | 152.782 / 152.789 / 152.796 | -0.009 / -0.005 / 0.000 | 4.695 / 4.696 / 4.721 | 15.55 / 15.60 / 15.59 |
| `large_sh_boundary` | `auto_from_40` | 40 | 90 | `40→60→90` | `stable` | 152.792 | -0.003 | 4.709 | 15.59 |
| `large_sh_projected` | `fixed_40 / 80 / 120` | 40 / 80 / 120 | 40 / 80 / 120 | 各自独立 | `fixed` | 148.746 / 148.798 / 148.839 | -0.062 / -0.027 / 0.000 | 0.340 / 0.389 / 0.437 | 15.36 / 15.34 / 15.31 |
| `large_sh_projected` | `auto_from_40` | 40 | 120 | `40→60→90→120` | `limit`（汽相区仅 1 单元） | 148.839 | 0.000 | 0.437 | 15.31 |

**结论**：`40 → 120` 段引起的 `Q` 变化均 `≤ 0.072%`（过热度变化 `0.026–0.097 K`），比面积口径影响（`-2.64% Q / -4.35 K`）和干涸过渡影响（`±1.0 K`）**低 1–2 个数量级**；但在极薄过热区（`large_near_sat`、`large_sh_projected`）自动加密诚实报出 `limit` 与薄相区告警，不把 120 段当作网格无关证明。

---

## 五、选型敏感性对照与相邻拒绝原因（P0-B / P0-C，56 组选型）

完整 56 行明细（含原生约束最小片数、叠加脚本过热度约束最小片数、相邻 `N_min - 2` 拒绝逐项原因）见 `docs/ze_p0_study/sizing_sensitivity.csv`，汇总见下图：

![570x495 mm R1234ze(E) 蒸发器四工况选型敏感性对比](ze-sizing-sensitivity.svg)

### 5.1 选型摘要表（组合合格片数 `N_comb` 与相对基线差 `ΔN`）

| 模型 / 几何假设 | S1 (`Q≥152.5kW, SH≥5K`) | S2 (`T_c,out≥5°C, SH≥5K`) | S3 (`ΔP_c≤45kPa, SH≥3K`) | S4 (`Q≥177kW, SH≥1.5K`) |
|---|---|---|---|---|
| `Longo plate h0=4200 (d=0.88)`（基线） | **70** (原生 58) | **70** (原生 64) | **62** (原生 62) | **82** (原生 72) |
| `Longo plate HEOS h0=3884.9 (d=0.88)` | **70 (0)** | **70 (0)** | **62 (0)** | **82 (0)** |
| `Longo projected h0=4200 (d=0.88)` | **无解** (原生 94, +36) | **无解** (≤96) | **62 (0)** | **无解** (≤96) |
| `Longo plate (dryout=off)` | **44 (-26)** | **52 (-18)** | **86 (+24, 收敛受阻)** | **38 (-44, 高压降支)** |
| `Longo plate (d=0.80)` | **84 (+14)** | **84 (+14)** | **62 (0)** | **无解** (原生 84, +12) |
| `Longo plate (d=0.95)` | **48 (-22)** | **56 (-14)** | **62 (0)** | **72 (-10)** |
| `Amalfi2016 (d=0.88)` | **无解** (≤96) | **无解** (≤96) | **72 (+10)** | **无解** (≤96) |
| `Longo plate + kb=0.92 (b=1.8492)` | **44 (-26)** | **44 (-26)** | **72 (+10)** | **44 (-38, 高压降支)** |
| `Longo plate + MSH1986` | **70 (0)** | **70 (0)** | **66 (+4)** | **84 (+2)** |
| `Longo plate + Amalfi2016DP` | **56 (-14)** | **58 (-12)** | **52 (-10)** | **70 (-12)** |

### 5.2 关键工程发现：低压 R1234ze(E) 蒸发器的“双支非单调”效应

在 S1 与 S4 中（例如 S4 `Longo_plate_4200_off` 落在 `N = 38`、`ΔP_c = 46.81 kPa`，而基线落在 `N = 82`、`ΔP_c = 12.08 kPa`），发现了低压工质特有的耦合现象：
- 固定总质量流量时，减少片数 `N` 会同时抬高通道质量流速 `G` 与冷侧压降 `ΔP_c`；由于 R1234ze(E) 在 `2 °C`（`233 kPa`）处饱和温度对压力敏感（`dT_sat/dP ≈ 0.13 K/kPa`），压降增加 `32 kPa` 会使出口露点下降约 `4.4 K`，从而**人为拉大传热温差并抬高出口过热度**；
- 因此，在允许压降较宽（如 `50 kPa`）时，`Q(N)` 与 `SH(N)` 呈 U 型非单调分布，自动最小片数寻优可能落在“高 `ΔP` / 低吸气压力 / 压缩机 COP 劣化”的小片数分支。工程选型时应将冷侧允许压降按饱和温降（通常 `≤ 1–2 K`，即 R1234ze(E) 约 `8–15 kPa`）收紧，而不能仅靠 `50 kPa` 宽松上限自动选最小片数。

---

## 六、复现命令与交付物清单

```bash
# 1. 基线对照（无 monkey-patch）
PYTHONPATH=src OPENPHE_DISABLE_REFPROP=1 python tools/check_longo_ze.py --mesh-check

# 2. P0-B / P0-C 全流程复算（可按 --stages 拆分）
PYTHONPATH=src OPENPHE_DISABLE_REFPROP=1 python tools/study_r1234ze_evaporator.py --stages all --workers 4

# 3. 回归测试
PYTHONPATH=src:tests QT_QPA_PLATFORM=offscreen OPENPHE_DISABLE_REFPROP=1 python -m unittest tests/test_ze_evaporation_p0.py tests/test_longo_ze.py -v
```

- 文献核查表：`docs/evaporation-literature-audit-zh.md`
- 研究脚本：`tools/study_r1234ze_evaporator.py`
- 输入快照与逐工况 CSV：`docs/ze_p0_study/input_snapshot.json`、`local_scan.csv`、`full_unit_scan.csv`、`mesh_check.csv`、`sizing_sensitivity.csv`
- 图表：`docs/ze-evaporator-local.svg`、`docs/ze-evaporator-profiles.svg`、`docs/ze-sizing-sensitivity.svg`
- 回归测试：`tests/test_ze_evaporation_p0.py`

---

## 七、Windows 本机 REFPROP 10 实测验收指引

因本 Linux 容器无 NIST REFPROP 10 DLL，请在本机 Windows 环境（已装 REFPROP 10）中拉取分支 `work/ze-evaporation` 后执行以下命令确认真实后端加载与复算一致性：

```powershell
# 1. 确认 REFPROP 10 DLL 实际加载（不得静默回退 CoolProp）
uv run python -c "from openphe.properties.backend import PropertyEngine; e = PropertyEngine('refprop'); print('REFPROP:', e.refprop_available, e.refprop_dir, e.refprop_error); s = e.saturation_P('R1234ze(E)', 233.0); print(s.backend_used, s.T_bub_C, s.sigma)"

# 2. 全量回归（含 3 项 REFPROP 专属测试）
uv run python -m unittest discover -s tests -v

# 3. 对比 REFPROP vs CoolProp 的 R1234ze(E) 关键边界（可将 property_backend 改为 'refprop' 复跑）
```
