# Longo 2015 蒸发模型与 R1234ze(E) 敏感性

## 证据与保留项

[2015 年论文摘要](https://www.sciencedirect.com/science/article/pii/S0017931015007966) 列出的 251 个建模点含 R1234yf，未列 R1234ze(E)。[2016 年 R1234ze(E) 论文](https://doi.org/10.1016/j.ijrefrig.2016.04.002) 报告的 7.2% 是作者在其试验板换上对换热系数的比较，不能用作 OpenPHE 的误差承诺。

[JSRAE 报告表 3.1.3.3-2](https://www.jsrae.or.jp/jsrae/committee/jisedai_R/Final_Report-e.pdf#page=133) 给出选大值法、核态项系数 0.58 和热流密度指数 0.467。此为二次资料。尚未取得 2015 年全文对蒸发热流密度和换热系数面积口径的直接确认。保留当前 A_plate 计算。粗糙度 0.4 µm 为参考假设。

原有 R1234ze(E) 基准 h₀ = 4200 W/(m²·K) 未查到对应的实测出处，保留用于旧项目复算。独立估算采用 [Gorenflo 等的流体参数法](https://mb.uni-paderborn.de/fileadmin-mb/tdy/Publikationen/Veroeffentlichungen/PREDICTION_METHODS_IJR-Version201114.pdf#page=5)，在 p/p_crit = 0.1 的饱和液态计算

```text
Pf/Pf_ref = 10⁻⁶ × (dp_sat/dT [Pa/K]) / (σ [N/m])
h₀ = 3580 × (Pf/Pf_ref)^0.6  W/(m²·K)
```

CoolProp 8.1.0 HEOS 参考压力 363.487 kPa，斜率 11861.87 Pa/K，σ = 0.0103512 N/m，得 3884.91 W/(m²·K)。用相变焓与比容差按 Clapeyron 方程交叉核对。该值是池沸腾估值，不能当成冲压板试验标定。即使项目使用 REFPROP，对照值也明确取自单独的 HEOS 状态，估算失败只标记对照不可用。

## 界面与导出

选 Longo2015 蒸发和 R1234ze(E)，有两相段时查看 Web 或桌面结果表、Excel 设计计算书、摘要 CSV 或 API 的 longo_boiling 字段。先检查收敛、物性域与设计限制。程序用最终各两相段的流量、饱和物性、干度和热流密度重算油修正前的局部 h，按等面积段取算术平均，保留标定和端点处理。每次只改一项，结果不反馈给选型。

- h_reference 使用 HEOS 估算的 h₀。核沸腾主导段数按干涸过渡之前的两项比较统计。
- h_projected_case 假定 q 与 h 同时以投影面积为基准。令 r = A_plate/A_proj，输入热流密度乘 r 后执行下限保护，返回的两相核心 h 除以 r，保持面积换算时 Q 与 hA 一致。
- h_no_dryout_blend 取消 x > 0.88 的线性混合，仍保留最靠近单相的端点插值。高干度段数仅说明过渡算法被触发，不能据此判定实际干涸。

## 整机复算

单独运行命令行工具，禁止在服务进程内调用。脚本在独立 Python 进程内临时替换蒸发计算入口，逐工况重新求解压力与焓，运行后恢复。使用 evaporator 模板，冷侧 R1234ze(E) 入口压力按 2 °C 饱和计算，入口干度 0.22，热侧 30% MPG，10 m³/h。下表为 40 段、CoolProp 8.1.0 的计算对照，百分比为相对各行基线的总换热量变化。

|片数|热侧入口 °C|冷侧 kg/s|基线 Q kW|替换 h₀|假设投影基准|取消干涸混合|基线出口|
|---:|---:|---:|---:|---:|---:|---:|---|
|46|12|0.25|37.8865|−0.0287%|−0.1145%|+0.0108%|汽相|
|24|8|0.40|39.9791|0%|−5.6473%|0%|两相|
|46|12|0.10|15.1641|+0.0001%|+0.0002%|+0.0003%|汽相|
|24|18|0.15|23.5810|−0.0010%|−0.0056%|+0.0052%|汽相|

第二行加密至 120 段，基线 39.9758 kW，投影假设 37.7201 kW，变化 −5.6428%。四组各四次求解与加密的四次求解均收敛，物性域标志均有效。两相出口工况不满足干式蒸发器出口过热要求。第三行冷侧出口 11.9944 °C，已逼近热侧入口，虽固定曲线的平均 h 随 h₀ 下降 5.48%，整机 Q 变化很小。微小变化不宜作方向性判断。这些对照不能代表片数误差或实测精度。

```sh
uv run python tools/check_longo_ze.py
uv run python tools/check_longo_ze.py --mesh-check
uv run python -m unittest discover -s tests -p test_longo_ze.py -v
```

## 2027-01-02 P0-A / P0-B / P0-C 进展补充

- `SolverSettings` 已新增 4 项向后兼容的正式配置：`evap_dryout_blend`（默认 `True`）、`evap_dryout_onset`（默认 `0.88`，可配 `[0.50, 0.98]`）、`longo_evap_area_basis`（默认 `"plate"`，可选 `"projected"` 按 `hA` 守恒换算）及 `longo_h0_mode`（默认 `"legacy"`，可选 `"heos_pf"`）。`tools/check_longo_ze.py` 已移除 `unittest.mock.patch`，改用上述正式配置复算，基线结果保持 6 位有效数字完全一致。
- 完整文献出处核查（含 Longo et al. 2016 Purdue IRACC Paper 2166 投影面积与 `d_h=2b` 核实，以及含油修正未标定说明）见 `docs/evaporation-literature-audit-zh.md`。
- `570×495 mm` 大型 R1234ze(E) 蒸发器局部扫描、整机耦合、独立 40/80/120 段网格验证及四工况 56 组选型敏感性对照见 `docs/ze-evaporation-p0-report-zh.md` 与 `tools/study_r1234ze_evaporator.py`。
