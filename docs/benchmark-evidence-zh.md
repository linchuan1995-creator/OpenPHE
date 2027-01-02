# 内置基准库的证据与复算

62 行历史记录中，3 行暂时隔离，59 行仅供模型回归对照。逐点核实且可用于独立精度评价的样本为 0。记录中的 Digitized、误差范围和文献著录沿用原始声明。下面的归属依据分组或编号推断，不证明数据造假，也不证明读图真实。

|分组|原始行|可定位程度与待办|
|---|---:|---|
|Muley–Manglik|15|库注[图 4–7](https://doi.org/10.1115/1.2825923)，缺逐点曲线、坐标、摩擦系数换算记录|
|Focke / Dović|11|两篇文献混列，缺逐点来源和溶液配比依据|
|Longo 蒸发|13|多个年份混列，库注 Φ 与几何计算不符，详见[工程计算书说明](project-references-zh.md)|
|Han / Yan 蒸发|9|6 个 HLK 点的 G、温度、热流密度和干度落在 [Han 2003 摘要](https://doi.org/10.1016/S1359-4311%2803%2900061-9) 范围内。尚未核实组合与纵坐标。另 3 个 [Yan–Lin](https://ir.lib.nycu.edu.tw/items/e72154db-b0a7-468a-b617-eb73dacd3159) 候选点需查原图|
|Longo / Han / Yan 冷凝|14|8 个 LGC、3 个 [YLL99](https://doi.org/10.1016/S0017-9310%2898%2900217-8) 缺逐点图号。其余 3 个 HLKC 见下|

## R410A 冷凝的工况冲突

[Han、Lee、Kim，JKPS 43，66–73，2003，全文转录](https://www.readkong.com/page/the-characteristics-of-condensation-in-brazed-plate-heat-8832624) 第 V 节列出冷凝温度 20 和 30 °C，热流密度 4.7–5.3 kW/m²，质量流速 14–34 kg/(m²·s)。图 4、6 对应的干度扫描采用 G=34。HLKC-45-1、HLKC-55-1、HLKC-70-1 记录为 25 °C，热流密度依次为 14、18、20，G 为 20、28、28。温度与热流密度均无法直接匹配。没有原始换算说明，不能擅自改成论文工况。

默认统计跳过带 quarantine 标记的行。保留全部原值供离线审计。下表用 CoolProp 8.1.0，数值为 MAPE / 带符号 Bias，单位 %。保留的两个点均为 LGC 系列，因此同时改变了来源和工况，不能从差值推断公式更准确。

|模型|历史 5 点|保留 2 点|
|---|---:|---:|
|HanLeeKimCond2003|101.03 / +80.56|17.32 / +17.32|
|HanLeeKimCond2003Core|57.45 / −57.45|72.32 / −72.32|
|Friedel1979|19.15 / −2.03|15.53 / +15.53|
|MSH1986|23.40 / −23.40|13.23 / −13.23|

## 复现

在仓库根目录执行 `uv run python tools/audit_benchmarks.py audit.json`。inventory 保存输入、来源声明和隔离原因。focus 按蒸发、冷凝给出 R1234ze(E) 0/0、R134a 7/6、R410A 9/2 行。comparisons 按工质、相态、指标、模型分组，分别输出历史、默认和已核验统计。绝对百分误差 P90 使用排序后第 ceil(0.9N) 项。空组误差为 null。小样本 P90 很可能就是最大误差。

[R1234ze(E) 论文摘要](https://research.unipd.it/handle/11577/3188476) 的 7.2% 是作者的模型评价。不能从汇总值还原单点，不能用 R1234yf 补齐。后续应逐点附原始表格或图号、系列、坐标及读数误差，核对面积、几何、压降分项、局部与平均值口径，排除重复或参与拟合的数据后，再单独建立经审核的评价集。

独立的[Zhang 等冷凝公开数据复算](zhang2018-zh.md)保留原始单元格与反算标记，不混入上述 62 行历史库。

## A / B / C / D 证据分级与校准/验证隔离规则（v0.2.0 规划）

为满足独立精度验证要求，`src/openphe/correlations/validation.py` 与 `tools/audit_benchmarks.py` 已实现强制分组与样本隔离机制：

| 分组 | 含义 | 可否用于独立精度声明 | 说明 |
|---|---|---|---|
| **A** | 原始实验数据 | 经逐点复核且 `usage_role="validation"` 方可评估 | 须来自公开数值表、作者原始表格或台架原始记录，保留图/表号、单位、面积口径、压降测点与不确定度 |
| **B** | 可复核读图数据 | 经逐点复核且 `usage_role="validation"` 方可评估 | 须逐点保留图号、系列、原始横纵坐标（`raw_x`, `raw_y`）、读图误差与几何口径 |
| **C** | 商业软件对标 | **否**（`C组商业对标/非实验验证`） | 如厂家选型计算书，仅作工程横向参考，不混入实验精度统计 |
| **D** | 历史回归算例 | **否**（`内置参考/待核实`） | 当前内置 62 行记录全部归为 D 组 `regression`，仅用于防止回归漂移 |

- **校准/验证严格隔离**：`run_experimental_validation(..., calibration_point_ids=...)` 与 `validate_calibration_validation_split()` 禁止同一测点 ID 同时出现在 `usage_role="calibration"` 与 `usage_role="validation"` 中，违规直接抛出 `ValueError`。
- **最大偏差同步报告**：`CorrelationValidationStats`、`/api/validation` 与验证报表 CSV 新增 `max_abs_err_pct`（最大绝对偏差 %）、`evidence_group`、`usage_role` 字段，无样本时统一显示“无样本/未验证”。
- **R1234ze(E) 蒸发独立数据现状**：当前仓库内 R1234ze(E) 蒸发 A/B 组已核实样本数仍为 **`0`**（Longo 2015/2016 与 Zhang 2017 仅公开发表曲线图而无开放原始表格，Zhang 2018 CC0 公开表仅含冷凝；绝不编造读数或借用冷凝/其他工质充数）。后续一旦获得逐点实验台架记录或经双人复核的 B 组读图 CSV，可直接按上述扩展列导入并独立评估。
