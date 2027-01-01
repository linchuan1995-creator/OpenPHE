# OpenPHE — 开源板式换热器热力与水力仿真软件 (MIT)

**OpenPHE** 是一款完全净室独立开发的开源桌面级板式换热器（BPHE 钎焊式 / GPHE 垫片式）热力-水力设计与校核软件，基于 **PySide6** 构建，原生整合 **NIST REFPROP 10** 与 **CoolProp** 双物性引擎。

[板片图纸输入与关联式几何基准](docs/channel-geometry-zh.md)

## 核心特性

1. **双物性引擎协同（NIST REFPROP 10 + CoolProp 8.1）**
   - 自动检测本机合法安装的 **NIST REFPROP 10**（`REFPRP64.DLL` / `RPprefix`，进程单例驱动，支持自定义目录），优先用于水、纯制冷剂（R32 / R134a / R290 / R600a / R1234yf / R1234ze(E) / NH₃ / 跨临界 CO₂ 等）及 `.MIX` 混合制冷剂（R410A / R407C / R404A / R448A / R449A / R452A / R454B / R513A 等）。
   - 未安装 REFPROP 时自动无缝回退至开源 **CoolProp**（含非共沸滑移混合物两相闪蒸支持）；不可压缩载冷剂水溶液与导热油自动路由至 **CoolProp INCOMP**，支持任意自定义浓度与 `wt% ↔ vol%` 物理浓度等值换算（丙二醇 MPG、乙二醇 MEG、氯化钠 MNA、氯化钙 MCA、甲醇 MMA、乙醇 MEA、甘油 MGL、甲酸钾 MKF、碳酸钾 MKC、溴化锂 LiBr、导热油 T66/TVP1/S800 等）。
2. **原生区分钎焊式 (BPHE) 与可拆卸垫片式 (GPHE)，支持非对称流道与热混合**
   - **BPHE 模式**：采用钎料类型（Cu / Ni / SS / Al）、前后端板厚、钎焊封边宽与钎焊层余量，3D 预览呈现全钎焊紧凑整块。
   - **GPHE 模式**：采用垫片材料（EPDM / NBR / FKM / HNBR / PTFE）、压紧垫片厚、垫片槽宽与夹紧压紧板厚，3D 预览呈现框架拉杆结构。
   - 支持**非对称流道**（冷热侧独立波深、节距、波纹角、间隙系数与角孔直径）、**H/M/L 热混合拼装**、**样本压紧板间距直录模式**以及**主流轴 / 水平轴角度基准**自动转换。
3. **高鲁棒性 1D 焓域分段与联立线性 $\varepsilon$-NTU 边值求解器**
   - 覆盖单相液-液、蒸发器（沸腾三区追踪）、冷凝器（冷凝三区追踪）、经济器 / 双侧两相及跨临界 CO₂ 工况。
   - 支持逆流、并流及多流程（`N_h / N_c`），集成 Bassiouny–Martin 偏流分析、端板修正、热阻分解、壁面剪切应力 $\tau_w$ 防结垢、TEMA 角孔冲刷动能 $\rho v^2$、两相流型与干涸 (Dryout) 诊断、分侧壁温防冻裕度与垂直上下流有符号静压头。
   - 针对刚性微流量、多流程夹点与并流焦耳-汤姆逊温降工况，内置**全耦合联立线性 $\varepsilon$-NTU 边值求解器（BVP）**与严格热力学第二定律审计。
4. **全模块多单位流量、开放板片库、选型反算与试验台标定**
   - 支持 `kg/s`、`kg/h`、`t/h`、`m³/h`、`L/min` 实时按进口密度换算。
   - **开放板片模板库**：内置 11 种开源通用参考板型，支持 JSON 原子持久化（损坏自动备份）及完整标定字段 CSV 导入导出。
   - **选型反算寻优**：支持目标换热量或冷/热出口温度反算、安全余量与本体压降双约束、未收敛结果严格拦截，以及一键跨全板片库筛选。
   - **试验台批量标定**：支持多单位 CSV / Excel 导入、双倍率与自定义幂律 $(C, m, K_1, n_1)$ 拟合、45° Parity 图及单板型专属标定固化。
   - **工程交付输出**：支持 2D/3D 板片与整机预览、参数敏感性扫描、四工况部分负荷矩阵与带完整审计信息的 Excel 工程计算书导出。

## 两相工况与网格复核

高压降工况的逐段压力处理已修订。旧项目复算时，请检查热负荷、两侧压降及相区分辨率。选型采纳后固定候选的实际网格。详见 [两相压力修正及网格复核](docs/mesh-verification-zh.md)。

## 采用的公开工程文献关联式

混装板片在 Re=2000 附近出现等压降迭代失败时，可在对应侧单相关联式中选择 [Martin 连续过渡](docs/martin-transition-zh.md) 复算。原式仍为默认，连续版的过渡区间未经实验标定。

原式复现与实验预测精度是不同层次；详见 [关联式核验与限制](docs/correlation-audit-zh.md) 和 [两相压降复核与近临界选型保护](docs/correlation-audit-II-zh.md)。[Han 与 Yan 冷凝公式对照](docs/condensation-comparison-zh.md) 仅供诊断。旧工程中的关联式 ID 保持兼容，重新计算的结果可能变化。

- **单相传热与压降**：Martin (1996) / VDI Heat Atlas N6、Dović, Palm & Švaić (2009)、Wanniarachchi et al. (1995)、Muley & Manglik (1999)、Kumar (1984)、Chisholm & Wanniarachchi (1992)、自定义幂律（可选壁面黏度修正）。
- **蒸发沸腾**：Amalfi, Vakili-Farahani & Thome (2016)、Longo, Mancin & Righetti (2015)、Han, Lee & Kim (2003)、Huang, Sheer & Bailey-McEwan (2012)。
- **冷凝相变**：Longo, Righetti & Zilio (2015)、Shah (1979 圆管模型的板换适配，非2016原式)、Yan, Lio & Lin (1999)、Han, Lee & Kim (2003)。
- **两相压降**：Friedel (1979)、Müller-Steinhagen & Heck (1986)、Amalfi et al. (2016，仅沸腾；冷凝回退 MSH 并提示)、Lockhart–Martinelli (Chisholm $C=8$)、均相模型。

## 快速开始

### 从源码运行（桌面端 + 浏览器端双模式，推荐 Python 3.12 + uv）

**1. 浏览器可视化工程工作台（OpenPHE Web Studio，推荐）**：
- 零外部 CDN 依赖离线加载，100% 复用本地 FastAPI + NIST REFPROP / CoolProp 引擎、交互式 3D/2D 板片与整机视图、悬停沿程图表、全库选型反算、文献实验验证 45° Parity 图、参数扫描与 Excel 计算书导出：

```powershell
# 一键启动并在浏览器自动打开 http://127.0.0.1:8765
.\run_openphe_web.bat

# 或通过命令行启动
uv run openphe-web
# .venv\Scripts\python.exe -m openphe.web --port 8765
```

**2. PySide6 本地桌面端**：

```powershell
uv sync
uv run python -m openphe.main
```

或使用现有虚拟环境：

```powershell
.venv\Scripts\python.exe -m openphe.main
```

### 运行全量自动化测试（单元测试、基准对照与回归验证）

支持 **NIST REFPROP + CoolProp** 与 **纯 CoolProp-only（无 REFPROP 环境）** 双模式全量通过：

```powershell
# 默认自动模式（检测本机 REFPROP 或自动走 CoolProp）
.venv\Scripts\python.exe -m unittest discover -s tests -v

# 强制模拟无 REFPROP 环境的纯 CoolProp-only CI 模式
$env:OPENPHE_DISABLE_REFPROP="1"; $env:QT_QPA_PLATFORM="offscreen"
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### 板片几何与 Longo2015 参考值

- [Han、Huang、Yan 两相换热系数对照](docs/film-comparison-zh.md) 将相同两相段上的公式复算和工程修正分列，附整机复算命令。

- [R1234ze(E) 蒸发敏感性与整机复算](docs/longo-ze-zh.md) 对比核沸腾参考值、面积基准与高干度过渡。
- [Longo 冷凝流型对照、过热入口与蒸发参数敏感性](docs/longo-profile-zh.md) 记录整体判据和局部正算的差异。

- `b_press` 为板片中面峰谷高，不含板厚，半振幅为其一半。图纸若标外包高度，请先核对测量基准。波纹节距 `pitch` 沿板面测量，压紧板节距 `comp_pitch_mm` 沿叠片方向测量。
- 指定单流道有效区净容积时按容积除以有效投影面积反算净间隙。同侧容积和压紧板节距均为零时，净间隙按峰谷高乘 kb 估算。输入有效压紧节距时，净间隙取节距减板厚，不再乘 kb。冷侧另设峰谷高或 kb 且未指定冷侧容积时，该侧采用乘积法。Web 表单和工程选型要求非零节距至少比板厚大 0.2 mm，以免低于模型可表示的间隙下限。
- Longo2015 沸腾分项保留已有数值。使用旧版参考值、来源待核验的输入或 Cooper 回退时，检查结果告警和计算书。详见 [VDI 算例与来源核对](docs/VDI-review-zh.md)。
- Web 回归可执行 `node tests/test_pitch_form.mjs` 和 `node tests/test_validation_view.mjs`。

### 参考数据对照与 CSV 导入

项目结果按侧别、工质、相态及传热或摩擦指标分别对照。R1234ze(E) 暂无内置参考点，显示 N=0。全库 MAPE 仍在参考页和 Excel 第三张表中提供。详见[参考数据范围和 R1234ze(E) 敏感性复算](docs/project-references-zh.md)。

在桌面端选择「文献与关联式库 → 参考数据对照」。内置参考库尚未完成逐点核实。误差只说明与所选数据的差异，不代表特定产品预测精度。导入的 CSV 始终按用户数据处理。无样本时 API 返回 null，CSV 和 Excel 留空，界面标示未验证；真实零误差仍显示 0%。

CSV 使用 UTF-8（可带 BOM）或 GBK。每行给出工况类型、工质、波纹角、波高及节距。下表的温度为 °C、压力为绝对 kPa、长度为 mm。列名忽略大小写和首尾空格，不自动换算单位。id 可省略，提供时须唯一。kb 缺省沿用验证库约定 1.0，仅当波高可代表净间隙时适用。

|regime|工况列|至少一个正观测值|
|---|---|---|
|single_phase|T_C、P_kPa、Re|Nu_exp、f_darcy_exp|
|evaporation 或 condensation|T_sat_C、G（kg/m²/s）、x；验证 h 时须提供 q_kW_m2，验证压降时须提供 L_eff_mm|h_exp（W/m²/K）、dP_fric_kPa_exp（纯摩擦压降）|

最小混合文件示例，仅供测试，不得合入实验库。

~~~csv
id,regime,fluid,beta,b_press,pitch,T_C,P_kPa,Re,Nu_exp,f_darcy_exp,T_sat_C,G,x,q_kW_m2,h_exp,L_eff_mm,dP_fric_kPa_exp
A,single_phase,Water,45,2,8,40,300,2000,50,0.3,,,,,,,
B,evaporation,R134a,65,2,8,,,,,,10,22,0.52,10,3050,278,1.55
~~~

缺测留空。遇到重名列、数量错误、非法数值、未知工况或无观测行时整批拒收；物性计算失败仍保留上一组结果。CSV 导出在原有字段之后增加来源类型、核实状态和精度声明资格。目前尚无已核准的精度声明。混合来源的 Python 数据集按来源拆分统计，因此同一模型可能出现多行。

- GitHub Actions（`.github/workflows/ci.yml`）在每次提交自动执行 **Ubuntu + Windows 纯 CoolProp-only 全量测试** 并自动打包上传 `OpenPHE-win64.zip` 独立可执行构建包。

### 打包 Windows 独立可执行程序

```powershell
.\build_exe.bat
```

## 关于 NIST REFPROP 的许可说明

本项目代码采用 **MIT License** 开源，**不包含也不分发任何 NIST REFPROP 商业库文件（DLL 或流体文件）**。如果您的计算机上已合法安装 NIST REFPROP，OpenPHE 会自动识别并调用；若未安装，软件将自动使用开源 **CoolProp** 后端运行。

## 工程免责说明

本软件基于公开工程文献的通用传热与压降关联式，适用于热力/水力校核、教学研究与方案初筛；用于正式商业报价时建议结合真实板型台架实测数据完成标定，且本工具不替代 ASME / GB 150 等承压设备机械强度设计。

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
