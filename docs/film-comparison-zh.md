# Han、Huang、Yan 两相换热系数对照

## 工程版与公式对照怎么读

选择表中工程版求解。若对应侧进入两相区，Web、Qt、Excel 和摘要 CSV 会显示两组 h。API 字段为 film_comparison.hot 或 film_comparison.cold。未触发的侧别没有该记录。原有项目不需要修改。

在工程版的最终等面积网格上，逐段按对应流程 G、物性、干度以及最终热流密度绝对值或膜温差，重算两组局部换热系数。两组都不加油修正，传热标定倍率设为 1。工程版保留原有的限幅和过渡。报告用算术平均值，差异 = 100 × (工程均值 / 公式均值 − 1)。公式均值为零时百分比留空。混装板沿用求解器等效角。

这组数字用于识别模型修正的影响，不参与选型，不代表实测误差。它没有重算壁温、相区边界与热量。分段求解过程中使用的迭代热流或壁温可能与最终重算值略有不同。仅在正算收敛且物性可用时解读。

## 依据与局限

- Han 蒸发 [原论文摘要](https://doi.org/10.1016/S1359-4311(03)00061-9) 覆盖 R410A/R22、角度 20°、35°、45°，质量流速 13–34 kg/(m²·s)，干度 0.15–0.90，蒸发温度 5、10、15 °C，热流密度 2.5、5.5、8.5 kW/m²。程序提示工质、G、x、q 和角度外推，未逐段检查蒸发温度。对照采用 [KU Leuven 式 11–16](https://www.mech.kuleuven.be/en/tme/research/energy_environment/pdf/wpen2013-09.pdf#page=5) 和 [Newcastle 式 C-54 至 C-58](https://theses.ncl.ac.uk/jspui/bitstream/10443/5870/1/NgCW2022.pdf#page=256) 的正 0.61 指数。角项沿用程序的水平轴角，等于主流轴角的余角，以弧度代入。尚未取得蒸发原文逐式核实，不根据冷凝论文直接变更角度或指数。转录式移除角度限幅、软板衰减、Re 与 Bo 等下限、干涸过渡、单相端点混合及末端限幅。
- Huang 蒸发 [作者学位论文](https://wiredspace.wits.ac.za/items/69edda8d-125c-4d1a-841d-d8aa32fcdfa4) 式 7.2、附录 G 和 [Amalfi 学位论文](https://infoscience.epfl.ch/bitstreams/6c490c93-855d-4d36-88cb-3bafd5caefa9/download) 的相关评述。核沸腾特征长度是气泡脱离直径 d_b。保留 35° 接触角假设，不能误用波纹角。流道压降仍按 Dh。移除数值下限、端点与干涸过渡后，在附录 G 的舍入物性下复算为 2161.52 W/(m²·K)，报告值 2181。单个过量供液试验点不能验证整个干式蒸发器。
- Han 与 Yan 冷凝复用[已有对照公式和证据说明](condensation-comparison-zh.md)。Han 工程版保留旧角度解释、软板衰减和换热下限。Yan 对照去除经验角因子和换热下限。Yan 原文未逐页核实。示例冷凝工质 R410A 超出 Yan 的 R134a 参考条件。

## 数值复核

CoolProp 8.1.0，40 段。蒸发用 evaporator 模板，Huang 改用 R134a、2 °C 饱和入口压力。冷凝用 condenser 模板。每行固定该行工程版工况，均值单位 W/(m²·K)。

|工程版|两相段数|公式或转录式|工程版|相对差异|
|---|---:|---:|---:|---:|
|HanLeeKim2003|29|2831.0|2558.9|−9.61%|
|Huang2012|22|3352.4|3109.7|−7.24%|
|HanLeeKimCond2003|19|958.4|2266.8|+136.52%|
|YanLioLin1999|16|2971.8|2971.8|0.00%|

再用冷凝 Core ID 独立求解整机，单位 kW。Core 仍然只供诊断，design_limits_ok=False。两次独立求解的迭代路径与相区可以不同，即使固定工况重算 h 一致也不能保证 Q 完全一致。

|网格|Han 工程版|Han 对照|Yan 工程版|Yan 对照|
|---|---:|---:|---:|---:|
|40|75.17482|62.60823|75.57142|75.62855|
|120|75.10494|62.71340|75.53327|75.55720|

Han 的整机差异在两种网格下都超过 12 kW。选型前优先核对实际板片角度基准、膜状冷凝下限和试验台数据。该差异不能简单归因于某一个系数。120 段时 Yan 的固定工况 h 差异为 −0.47%，说明 40 段时的零差异不能推广到其他网格。

```sh
uv run python tools/check_film_comparison.py
uv run python tools/check_film_comparison.py --segments 120
uv run python -m unittest discover -s tests -p test_film_comparison.py -v
```
