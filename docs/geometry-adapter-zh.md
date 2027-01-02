# 关联式几何口径与回归检查

[转换模块](../src/openphe/correlations/geometry.py) 将文献记录与求解器的执行口径分开。保留 validation 模块的几何查询入口，旧工程文件不增加必填项。本次不改变求解器默认关联式或倍率。

## 使用顺序

1. 先调用 PlateGeometry.side_geometry(side)。b_press 是峰谷高度，理想正弦波半幅为 b_press/2。流道净间隙 b 由单流道净容积、压紧节距减板厚或 b_press × kb 得到。已经是净间隙的输入不得再扣一次板厚。
2. 通过 diameter_mm 取得所选模型使用的流道直径。当前在线模型和桌面模型仍用 2b/Φ，Huang 核沸腾的气泡脱离直径另算。2b 仅用于 Hsieh–Lin 离线敏感性对照。切换直径时，固定质量流速，模型内部 Re 和摩擦梯度的长度分母必须同步改变。验证库按给定 Re 还原 G 时则使用相应模型的直径。
3. side_geometry 已把水平角输入转换成流向角。formula_angle 只处理公式本身的基准。Kumar、Wanniarachchi、Han 蒸发与 Han 冷凝工程版使用余角，Han 冷凝核心版使用流向角。工程限幅仍在各自公式内。Chisholm 的传热和摩擦采用不同角度，原文待核，沿用历史算法。H/M/L 单相计算保留各角度并联分流。
4. 面积按单片两侧共用的 A_plate 计算。对投影基准的 h 与 q 同乘 A_proj/A_plate，保持 hA 与 Q。目录面积和不对称结构下不能直接用任一侧的 1/Φ 代替。Longo 冷凝按此转换，蒸发保留现有口径。

Web 求解响应的 reference_rows.geometry_basis 和摘要 CSV 提供 gap_mm、channel_diameter_mm、applied。Qt 和 Web 通过 basis_label 展示。Excel 摘要将“原文几何”和“计算几何”分行。待核仅表示缺乏来源证据。

## 回归

使用 CoolProp 8.1.0，24 段。基线为提交 52b3abe。下表为换热量 kW，成功算例的 Q 和两侧摩擦压降与改动前逐值一致。

|模板|原始|非对称|混装|
|---|---:|---:|---:|
|glycol_chiller|196.835492|197.986717|194.859781|
|evaporator|45.316129|44.567800|44.922127|
|condenser|73.822479|69.629348|等压降迭代失败|

非对称组启用 asymmetric、冷侧峰谷高 2.6 mm、冷侧角 35°，整板输入约定切换为 horizontal。混装组启用 thermal_mixing 后取单片面积的 1.05 倍作为目录覆盖值。两组均从原始模板独立创建。

混装冷凝器在旧版和本版均出现试算失败。平均 Re=1452.60，30° 流道的末次迭代从 1998.06 到 2008.47。固定总流量时，30° 流道在 2000 两侧的归一化压降 f·w² 约为 0.77639 与 0.82822，同一分流点另一支路约为 0.80983。w 是支路与平均质量流速之比。此次只增强诊断，未插值 Martin 原式、修改阻力或放宽等压降容差。不能据此认定真实板换无法运行。

运行 `uv run python -m unittest discover -s tests -p test_geometry_adapter.py -v` 检查几何转换和混装分界。Zhang 离线对照见[复算说明](zhang2018-zh.md)。
