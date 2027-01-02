# OpenPHE 变更记录

## v0.2.0-rc2（BPHE 角孔周边人字纹净面积模型与沿程流路解耦预发布）

- **BPHE 角孔周边人字纹净面积模型（`area_model="bphe_port_net"`）**：
  - 在 `PlateGeometry` / `ChannelGeometry` 中新增显式有效面积口径 `area_model`（`core_rect` / `bphe_port_net`）、角孔周边热力参与系数 `port_zone_eta`（默认 `0.80`，`0~1` 可调）与角孔封边环宽 `port_collar_mm`（默认 `5.0 mm`），支持冷热非对称角孔直径；
  - 有效投影面积显式拆解为“中心主区 + 角孔带净人字纹 × η_port”，同步修复以往 BPHE 填入厂家标称单片面积时 `A_plate / A_proj` 虚高的问题（如阿法拉伐 CB210 由 `1.605` 恢复至合理 `1.352`）。
- **传热面积与沿程摩擦流路长度解耦（`L_flow_mm`）**：
  - 分段求解器与重力凝结模型使用物理孔心距流路长度 `L_flow_mm`，避免因计入角孔周边人字纹面积而重复放大摩擦压降与静压头；单流道有效容积同步对齐 `A_proj_m2`。
- **默认策略与防误用保护**：
  - 所有内置 BPHE 预设模板与内置板片库 BPHE 板型默认启用 `bphe_port_net`，GPHE 可拆垫片模板/板型及历史旧 `.ophe` 工程文件保持 `core_rect` 零漂移；对 GPHE 误开 `bphe_port_net` 给出明确工程提示。
- **跨端全链路同步与回归**：
  - 打通 Qt 桌面端、Web UI / API、2D 工程图参数表、板片库 CSV 与 Excel / 摘要 CSV 导出；新增 `tests/test_bphe_port_area_model.py`，全量 32 个单测模块全部通过。

## v0.2.0-rc1（R1234ze(E) 蒸发核查、数据分级、分侧标定与 Web 3D 重构预发布）

- **蒸发关联式文献核查与显式配置（P0-A / P0-B）**：
  - 核对 Longo 2016 Purdue IRACC (Paper 2166) 公开原文，明确投影面积基准 `S = N·L·W` 与 `d_h = 2b`；将含油修正明确标注为未标定工程趋势启发项；详见 [蒸发关联式核查报告](docs/evaporation-literature-audit-zh.md)。
  - 在 `SolverSettings` 中正式接入 `evap_dryout_blend`、`evap_dryout_onset`、`longo_evap_area_basis`、`longo_h0_mode`（默认兼容旧值），打通 JSON / Qt / Web / API / Excel / CSV 全链路并移除脚本 monkey-patch。
- **R1234ze(E) `570×495 mm` 蒸发器选型研究与实机 NIST REFPROP 10.0 对标（P0-C）**：
  - 新增 `tools/study_r1234ze_evaporator.py`、`tools/check_refprop_ze.py`（拒绝静默回退 CoolProp）及完整对比报告 [docs/ze-evaporation-p0-report-zh.md](docs/ze-evaporation-p0-report-zh.md)。
  - 完成 Windows 11 + 实机 NIST REFPROP 10.0 对标归档（10/10 零回退，全机 `max |dQ%| = 0.0177%`、`max |dΔPc%| = 0.0569%`，选型片数 `ΔN = 0`）。
- **验证数据 A/B/C/D 证据分级与标定/验证严格隔离**：
  - `validation.py`、`audit_benchmarks.py` 与 `/api/validation` 引入 `evidence_group`（`A_open_experimental` / `B_literature_digitized` / `C_vendor_datasheet` / `D_internal_regression`）、`usage_role` 与 `max_abs_err_pct`，禁止跨组/跨角色混算；明确标注 R1234ze(E) 沸腾 Group A/B 已验证样本数为 `0`；详见 [docs/benchmark-evidence-zh.md](docs/benchmark-evidence-zh.md)。
- **冷热分侧标定与可辨识性护栏（P1）**：
  - 支持冷热侧独立 HTC / ΔP 标定因子（`calib_ht_scale_hot/cold`、`calib_dp_scale_hot/cold`）与单值旧项向后兼容；新增流率比覆盖度与 Jacobian 条件数门控，防止弱可辨识工况过拟合。
- **Web 单片 3D (`plate_3d`) 渲染重构与双端验收闭环**：
  - 重写 `viewer3d.js` 单片 3D 渲染器为 Z-buffer 逐像素解析法向渲染，实现真实穿透角孔与内孔壁、Nyquist 抗锯齿波纹、正反面材质切换、热力云图 3D 浮雕照明及 8 角点视窗自适应；修复 `test_rc1`、`test_round4`、`test_round5` 在 Windows + REFPROP 10 环境下的 4 项验收问题。

## 开发分支 · 两相压力与网格复核

- 打靶法推进两相流时，按当前单元压力和沿程焓重新闪蒸。高压降项目复算可能改变换热量和选型结论。
- 自动网格复核检查相区缺失和单元数。高相对压降且接近约束的候选需连续两次比较通过。采纳时固定已评估网格。
- [复算数据与适用限制](docs/mesh-verification-zh.md)

## 开发分支 · Longo 冷凝流型复核

- 新增单程下行冷凝侧的整体流型对照，保留原正算。Web、Qt、Excel 和摘要 CSV 同步显示。
- 增加独立 Webb 强制对流过热凝结函数与蒸发核沸腾粗糙度敏感性计算。详见 [对照说明](docs/longo-profile-zh.md)。

## 开发分支 · 冷凝换热公式对照

- Web 与 Qt 新增 Han 和 Yan 冷凝对照选项，工程版 ID 和默认值保持兼容。
- 冷凝对照模式单独统计，实际使用时阻断选型。详见 [角度、膜温差与计算边界](docs/condensation-comparison-zh.md)。

## 开发分支 · 两相压降和近临界保护

- 重算 LM 分相摩擦与均相摩擦，恢复 MSH、Friedel 端区公式，移除 Muley 摩擦多项式的人为下限。
- 保留有效表面张力，记录缺失估值。对依赖估值及 Amalfi 低表面张力工况限制选型。旧标定请重新核对。
- [复算条件和保留假设](docs/correlation-audit-II-zh.md)

## 开发分支：关联式原式与面积/相态修订

- Dović 原式重建；Longo 冷凝投影面积换算；Huang 去除非原式角度因子。
- Shah 1979 板换适配保留旧 ID；Amalfi DP 只在沸腾使用，冷凝显式回退 MSH。
- 独立原式回归、面积基准换算、验证统计与 Web/GUI 标签一致性。详见 [核验报告](docs/correlation-audit-zh.md)。


## 未发布 · 单工况网格敏感性复核

- 新增可选自动加密模式（默认关闭，保留既有固定网格结果），连续两次独立网格比较通过后才给出网格复核通过状态。达到 120 段、比较不足或物性/求解失败时明确提示。
- 对 Q、两侧水力/有符号净压降、出口温度、最低壁温、相区及出口干度分别比较，Qt、Web、JSON、Excel 与摘要 CSV 同步记录；批量扫描、选型、标定保持各自固定/自适应策略。
- 修正选型网格达到上限时未通过原阈值却显示已复核的问题。不修改物理关联式及正式版本号。

## 未发布 · 工程项目参考统计

- 纠正 Qt、Web 和计算书引用跨工质全库误差的问题。Web 增加 reference_rows，摘要 CSV 追加分侧统计。两相摩擦按蒸发和冷凝分开计算。
- 标明样本干度覆盖及展开系数差异，拒收物性域外单相参考点。补充 Longo 文献依据、独立复算脚本和回归测试。没有改动默认求解系数。

## 未发布 · 几何输入与沸腾参考值

- Web 增加压紧板节距，与 Qt 同时显示净间隙来源。选型拒收低于模型间隙下限的节距。
- Longo2015 增加参考值核验提示，沿用原有计算系数。增加 VDI N6 水侧算例、摘要导出和 Web 节距往返回归。

## 未发布 · 验证数据完整性 A1–A3

- 导入验证 CSV 采用整批校验，拒绝重复列、无效工况、非有限数及缺少必要物理量的行。缺测请留空，不能用零占位。Qt 在新数据验证成功后才替换旧结果。
- 区分内置参考、用户导入、合成和未知来源。尚未独立核实的结果仅作对照。验证 CSV 追加三个来源及状态字段。
- N=0 时，四项统计量均可为空。Python 与 JSON 分别返回 None 与 null，CSV、Excel 留空，界面不再把无数据当作 0% 误差。Web 切换后端后重新请求验证结果。
- 保持物理关联式、板片几何、模板及实验库原始数据不变。新增 Python 和 Node 回归测试。

## v0.1.9（第七轮独立审计全量闭环版）

- **板片库事务安全、严格校验与增量导入（`R7-01`、`R7-02`、`R7-04`、`R7-05`）**：
  - 新增文件锁内原子方法 `PlateLibrary.clear_calibration_only`，清除标定时按 `(plate_name, exchanger_type, geometry_digest)` 定位磁盘最新记录且仅重置标定白名单字段，杜绝旧对话框覆盖并发收紧的 `P_design_MPa`、`n_min`、`n_max`；
  - 重写 `PlateLibrary.import_csv` 的四态解析器与统一额定验证器 `validate_plate_ratings`：不可解析压力（如 `"1.6MPa"`、`"bad"`）、颠倒片数区间（如 `65–30`）或非正压力在事务落盘前直接抛错拒绝（Web `/api/plates/upsert` 返回 `HTTP 400`），磁盘文件逐字节不变；
  - 区分已有板型的 CSV 增量合并与全量替换（`replace_existing=True`）：缺省四列 CSV 仅更新已提供且合法的字段，严格保留未提供列的 `beta`、`D_port`、`b_press` 及额定参数，不再静默回填为默认值。
- **单板/库选型额定一致、无门槛断层网格复核与跨端透传（`R7-03`、`R7-07`、`R7-08`、`R7-09`、`R7-10`）**：
  - `AssemblyConfig` 持久化板片库来源与额定快照（`library_source_plate`、`library_n_min/max`、`library_P_design_MPa`、`library_geom_digest`），Qt `StructurePanel`、Web `app.js`、`size_single_plate` 与 `screen_plate_library` 均按统一区间交集与承压上限执行校验；用户自定义修改板型后自动解除库绑定并恢复自由探索；
  - 移除低压降临界网格复核的 `< 48` 段门槛断层与零余量温度目标全域豁免（仅保留 `<= 1e-6 K` 精确同网格自闭合保护，并新增 `SizingRequest.fixed_mesh` 显式开关），确保 12/48/120 段在换热量与出口温度近边界上判定一致；
  - Qt `SizingPanel` 补全干涸待复核状态（`✅ 满足设计（⚠干涸待复核）`）与全 12 列单元格完整提示，无效温度目标按 `target_valid` 与 `isfinite` 拦截不再显示 `nan kW` / `+nan%`；`export_result_summary_csv` 同步导出 `dryout_risk_*`、`dryout_note_*`、`warning_count` 与 `warnings`；
  - `tests/test_web_api.py` 的快照正确性测试隔离至 2 板片最小临时库（耗时从 349s 降至 55s），避免并行 CI 触发 300s 截止时间。
- **统一三平面入口测点、Amalfi Darcy 换算修正、几何 `p/b/kb` 解耦与 Web 3D 实物比例重构（`R7-06`、`R7-11`、`R7-12`）**：
  - `FluidStreamSpec` 新增 `inlet_state_location`（`nozzle` / `post_distributor` / `first_cell_face`，默认 `nozzle`），Qt 与 Web 同步支持选择；正饱和边界检查严格绑定至所选测点压力，并由单一守恒入口焓 `h_in` 等焓回算三平面状态且完整导出至摘要 CSV；
  - 修正 `Amalfi2016DP` 的 Fanning→Darcy 换算（`2.0 * f_tp` → `4.0 * f_tp`，保留 `D_h = 2b/Φ`），并在两相求解结果告警、验证元数据及界面下拉中显式标注该分支在开放基准库尚待台架复核；
  - 解除压紧节距模式下 `ChannelGeometry.X` 对 `kb` 的反除耦合（直接使用 `b_press` 计算 `Φ` 与 `D_h`），并在摘要 CSV 输出各侧最终 `b`、`Φ`、`D_h` 及取值来源；
  - 重构 `viewer3d.js` 的 `_renderPlate3D()`：改用真实毫米坐标与统一视窗缩放，移除 `0.32–0.82` 宽长比钳制与 `3.2 mm` 波高截断，采用纵轴基准人字相位 `2π(|x|cosβ − y sinβ)/λ`、节距自适应细分与真实 `D_port` 角孔开孔/直径，并在浮层标明 Z 向浮雕倍数与孔位来源；新增 `tests/test_round7.py` 11 项回归测试（全量 118 项单测全部闭环）。

## v0.1.8（第六轮独立审计全量闭环版）

- **板片库额定限值全路径闭环（`R6-01`、`R6-02`）**：
  - 将 Qt 桌面端「存入板片库」、板片库对话框保存及 CSV 板库导入全部统一到额定值保护逻辑——同名板型默认仅更新几何并标脏标定，缺列严禁回填 `10–200` / `3.0 MPa` 覆盖已有 `P_design_MPa`、`n_min`、`n_max`、`duty_tags`、`notes` 与 `is_builtin`；
  - Web `/api/plates/upsert` 对 `update_ratings` 改为严格 JSON 布尔类型校验，非布尔值（如字符串 `"false"`）直接返回 `HTTP 422` 且不写入库文件。
- **入口相态、浓度扫描、压降可用性、标定解析与风险透传（`R6-03` – `R6-07`）**：
  - 入口 `(T, P)` 解析与 CoolProp `_cp_state_TP` 显式拒收纯质正饱和边界输入（不再静默 `+0.02 K` 偏置为过热蒸汽并通过选型），要求使用干度 `x_in` 或明确过冷/过热温差；
  - 参数扫描 `prepare_sweep_point` 在 `cold_conc`/`hot_conc` 模式下严格拒收非水溶液介质（如纯水、R410A）及超出该溶液有效浓度区间的点，杜绝静默替换为 MPG 或钳位失真；
  - `SimulationResult`、`PartLoadPoint`、Web `/api/sweep`、`/api/partload` 及桌面端扫描表统一增加 `dp_limits_ok` 并纳入 `usable` 判定，区分“工程可用 / 压降超限 / 设计超限 / 未收敛”；
  - 标定 CSV/XLSX 导入改用原始表头唯一性校验，严格拒收同名重复列（如 `q_meas,q_meas`），并将 SI 单位后缀改为区分大小写（明确拒收 `mW`、`mPa` 等不支持前缀，杜绝 $10^9$ 倍量纲误算）；
  - `SizingCandidate` 与 Web `/api/sizing` 完整透传 `warnings`、`dryout_risk`、`dryout_note`、`reject_reason`、`multipass_network_converged`、`multipass_inversion_ok` 与 `target_valid`，前端同步展示干涸风险与告警提示。
- **真实端面状态、低 ΔP 临界网格、出口温度目标与诊断可读性（`R6-08` – `R6-11`）**：
  - 求解器记录真实流道出口端面压力并执行 `(h_out, P_ch_out)` 闪蒸，补齐 `channel_exit` 完整 `(P, T, h, x, phase)` 五元组；存在分液器压降时将“接管入口（分液前）”与“流道入口（分液后）”各自按对应压力独立闪蒸并分列导出至 `export_result_summary_csv`；
  - 低相对压降（ΔP/P < 10%）下热力或压降余量贴近零边界（±1.5%）的粗网格选型自动触发加密复核，消除 12 段与 120 段的临界翻转并输出敏感告警；
  - 分离出口温度目标的入口初估与候选实际出口压力 `P_out` 判定（不再在 `P_in` 处误拒实际出口为过热汽的合法目标）；正饱和拒收时返回 `target_valid=False` 及 `NaN`/`null` 目标值与余量；
  - 选型候选针对并流多流程超单程反演上限输出专用状态与结构化原因；扫描与部分负荷透传完整告警列表不再硬截断为 3 条；全量 107 项单元测试（新增 `tests/test_round6.py` 11 项专项回归）全部闭环。

## v0.1.7（第五轮独立审计全量闭环版）

- **板片库额定信息保护与标定导入精度（`F01`、`F04`、`F07`、`F09`）**：
  - `PlateLibrary.upsert_from_payload` 与 Web `/api/plates/upsert` 在文件锁内按 `(plate.name, exchanger_type)` 原子合并同名板型，默认仅更新几何参数（若几何变动则标记已有标定过时），严格保留既有 `P_design_MPa`、`n_min`、`n_max`、`duty_tags`、`notes` 与 `is_builtin`，杜绝普通三字段几何保存意外放宽板片数或承压限值（需显式 `update_ratings=True` 才允许额定信息更新）；
  - 标定 CSV/Excel 解析改用严格精确列名匹配与白名单单位后缀解析（`_W`/`_kW`/`_MW`、`_Pa`/`_kPa`/`_bar`/`_MPa`、`_C`/`_K` 自动换算至 SI），屏蔽 `uncertainty`/`error`/`pred`/`std`/`bias` 等非实测列，明确拒收未知单位后缀（如 `_BTU`）及重复歧义列；
  - Web 前端在程序回填表单时加锁保护，用户手动修改标定倍率、关联式或自定义幂律参数（无论是交互事件还是直接表单赋值）均立即清空 `calib_source_plate`、`calib_base_snapshot` 与 `beforePlateCalibration`，切换回通用板片时保留手工设定不再回退；
  - 桌面端 Qt `CalibrationPanel` 使用 `Qt.UserRole` 保留测点原始全精度浮点数值，低值（如 `0.004 kPa`）不再因表格格式化显示被四舍五入清零，手工编辑单元格后自动清除旧缓存并解析新值。
- **选型高压降双向网格复核与纯质饱和目标防护（`F02`、`F03`）**：
  - 高相对压降（ΔP/P ≥ 10%）选型网格复核扩展为双向检查：除初判通过的候选外，对临界失败候选（处于目标/压降阈值 10% 容差带内）同样先执行加密网格复核再下最终判定，并按 `(n_total, n_segments)` 缓存结果，使 `12`/`24`/`120` 段在 `180 kPa` 压降边界上结论一致；
  - 目标温度反算（`resolve_target_Q_kW` 与 `_thermal_duty_ok`）在调用 `state_TP` 前先于实际出口压力执行饱和边界检查（`±0.2 mK` 容差），直接拒收纯质正饱和出口目标（提示歧义并要求指定干度、过冷度或换热量），防止单侧物性微扰将正饱和目标推向过热汽侧。
- **多流程网络解耦、冷热倒置诊断与终端摘要导出（`F05`、`F10`、`F11`）**：
  - `MultiPassNetworkResult` 与 `SimulationResult` 将多流程节点收敛（`network_converged`）与 1-D 等效单程反演可用性（`equiv_inversion_ok`）彻底解耦：高 NTU 并流多流程超出单程并流理论上限时给出专用原因并继续拒绝选型，不再误报为节点不收敛或压力未闭合；
  - 冷热倒置工况按压力外循环残差独立评估 `pressure_converged`，压力残差闭合时不再误报“压力或换热修正未闭合”，同时保留总 `converged=False` 与进口倒置告警；
  - 保留 22 列沿程分段 CSV 格式不变，新增配套工况与接管终端摘要导出 `export_result_summary_csv` 及 Web 接口 `/api/export/summary_csv`，完整记录进口、板内末单元与接管出口闪蒸后 `(P, T, h, x, phase)` 及局部阻力 `local_loss_k`；Excel 计算书同步区分板内出口与接管出口状态。
- **扫描越界校验、设计网格保真与工程可用性透传（`F06`、`F08`）**：
  - Web 与桌面端参数扫描共用 `prepare_sweep_point`，明确拒收越界输入（如 β 超出 `[20°, 72°]`），同时返回 `x`（恒等于实际计算值 `x_actual`）与 `x_requested`；
  - 参数扫描与部分负荷矩阵新增显式 `mesh_mode`（默认 `"design"` 保持工程设定分段数不静默降网格，可选 `"fast"` 上限 24 段），逐点返回 `n_segments`、`converged`、`design_limits_ok`、`property_domain_valid`、`usable` 与关键告警，并在 Web/桌面端表格区分“工程可用 / 收敛但超限 / 未收敛”；全量 96 项单元测试（新增 `tests/test_round5.py` 11 项专项回归）全部通过。

## v0.1.6（第四轮独立审计全量闭环版）

- **标定持久化与板片库安全（`P0-1`、`P1-1`、`P1-6`、`P1-7`）**：
  - 拟合结果绑定冻结快照（板型名称、换热器类型、几何 SHA-256 指纹与测点版本号），切板型/改几何/改测点立即清空旧拟合结果并拦截过期后台线程；
  - `PlateLibrary.update_calibration_only` 在文件锁内二次校验板型与几何指纹，**仅更新标定字段**，严禁覆写 `P_design_MPa`、`n_min`、`n_max` 等批准的机械承压限值；
  - 桌面端 `CorrelationPanel` 往返保留 `calib_source_plate` 与 `calib_base_snapshot`，仅在用户手工编辑标定控件时解除板片库来源，切回通用板片时准确恢复全局用户倍率；
  - 标定 CSV/Excel 导入区分空白与显式非法值，严格拒收未知流量单位（如 `kg/min`）和坏数值并返回逐行明细；
  - `run_calibration` 按实测通道分别计数并只优化有观测的参数，要求列归一化雅可比满秩，未测指标误差显式报告为 `N/A`（`NaN`），欠定拟合禁止固化。
- **物理边界状态、多流程拓扑与物性安全（`P1-2`、`P1-3`、`P2-1`、`P2-4`、`P2-5`）**：
  - `resolve_flow_directions` 与 `build_multipass_topology` 共享同一套逐程垂直流向定义（立式逆流约束冷末程与热首程反向，彻底统一 2/2、3/2 等偶数冷流程的热网络与静压方向），并同步 3D 前后盖非重叠接管位（杜绝偶数程进出口坐标重合）；
  - 求解器末段保留精确出口焓并在实际接管出口压力 `P_out` 下重新执行 `(h_out, P_out)` 闪蒸，保证出口 `T_out`/`x_out`/`phase_out`/`P_out` 构成同一热力学状态点，并同步记录通道出口边界诊断值；
  - 等温/零热流工况在满足绝对瓦特守恒（$\le 0.5\text{ W}$）时报告 `energy_balance_err_pct = 0.0` 并独立记录 `energy_balance_err_W`，告警与 `energy_ok` 共用同一状态位；
  - REFPROP 直接调用 `SETFLUIDSdll`/`SETMIXTUREdll` 前先清空 `_active_fluid`，仅在调用与组成解析均成功后提交。
- **选型网格一致性与快照零漂移复算（`P1-4`、`P1-5`、`P2-2`、`P2-3`）**：
  - 高压降（$\Delta P/P \ge 10\%$）自动网格复核改用基于余量与变化率的自适应步进加密，消除 `47` vs `48` 段硬门槛翻转；
  - `SizingCandidate` 返回完整 `adopted_project`、`requested_n_segments`、`actual_n_segments` 与 `mesh_warning`，Web 与桌面端采纳候选自动同步加密后的分段数，实现零漂移复算；
  - 小网格（$\le 32$ 点）非单调补查直接使用终分辨率穷举；出口温度目标的 `0%` 与正余量统一按实际出口边界焓差计算，消除零余量负裕量显示。
- **Web 代理安全与 CI 质量门禁（`P2-6`、`P2-7`）**：
  - `openphe-web` CLI 显式默认 `proxy_headers=False`，启用 `--proxy-headers` 时默认仅信任回环 `127.0.0.1,::1`；
  - `--gui-smoke-coolprop` 强制校验新异步工作线程实例创建、启动与中断退出，CI Windows 打包门禁增加超时上限与输出标记校验；全量 85 项单元测试（新增 `tests/test_round4.py` 15 项专项回归）全部通过。

## v0.1.5（第三轮独立审计全量闭环版）

- **热力与压力求解器闭环（`#01`、`#02`、`#08`、`#09`）**：
  - 取消 `0.05 K` 死区阈值，改为严格温差判据（`dT < -1e-6 K` 判反传拒收敛、`|dT| <= 1e-6 K` 判等温零热流、任意正温差全程执行通用能量平衡验收，不再对小温差跳过误差检查）；
  - 等温工况不再提前跳出压力外循环，分段压力与进出口局部损失全程收敛，并强制 `q_seg = 0`；
  - 轴向分段压力由单元出口改为单元中点（面均值）离散，并在自动选型遇到高压降比（$\Delta P/P \ge 10\%$）且分段较粗时自动以加密网格（$\ge 48$ 段）复核；
  - 新增统一流向解析器 `resolve_flow_directions`，贯通求解器、桌面端、Web 端、3D 接管与导出报表，消除并流/逆流重力压降与接管标高冲突（含偶数流程同侧回程）。
- **选型引擎与标定隔离（`#03`、`#04`、`#05`、`#10`、`#11`）**：
  - 选型与 Web API 全面校核有限实数、目标模式与非负范围，并新增 `NaN`/`Inf` 友好 `422` 校验异常处理；
  - 板片库标定系数通过 `calib_source_plate` 与 `calib_base_snapshot` 隔离，筛选/采纳未标定板片时不再继承先前载入的标定倍率，同时保留用户手工全局修正；
  - 出口温度目标（`T_hot_out`/`T_cold_out`）在 `0%` 余量下直接按实际出口温度闭环，正余量按实际出口压力重算目标焓差；
  - 快速选型在上界失效时自动探针补查内部非单调可行解，库筛选超时/取消透传 `HTTP 504` 并正确返回匹配总数与截断标记（先按 `type_filter` 过滤再应用 60 条上限，`#06`）。
- **物性加速表与 REFPROP 状态安全（`#07`、`#12`）**：
  - PCHIP 内部等压表（混合两相与过冷液相）同时校核压力分桶两端点饱和界并取严格内部交集，杜绝分桶边界跨相误判；
  - REFPROP 调用返回 `ierr > 0` 或抛异常时立即清空 `_active_fluid`，防止后续同工质调用沿用空文件名。
- **Web 部署与 CI 质量门禁（`#13`）**：
  - `openphe-web` CLI 新增可选 `--proxy-headers` / `--forwarded-allow-ips` 参数适配反向代理；
  - 桌面端新增 `--gui-smoke-coolprop` 离线真求解+中断冒烟模式，并在 GitHub Actions Windows EXE 打包门禁与全量 70 项单元测试（新增 `tests/test_round3.py` 13 项专项回归）中闭环验证。

## v0.1.4（正式发布版）

- **第二轮独立审计与物性底座闭环**：合入 v0.1.3 第二轮审计修复，消除物性缓存错相、近临界 CO₂ 比热失真、压力/物性域验收遗漏、板片库事务、标定失效标记及 Web 快照导出一致性问题。
- **NIST REFPROP 10 混合物精度与性能跃升**：
  - 混合物保持摩尔组成输入并以 `QMASS` 反解质量干度，取消小温滑混合物纯工质捷径（R454B 质量干度误差降至 $< 10^{-6}$）；
  - 修复混合工质临界压力 `p_crit_kPa` 改用 `CRIT` 真临界点（解决此前 `PCRIT` 返回单组分 R32 5782 kPa 导致 10%–34% 偏差的问题）；
  - 新增同工质 `_active_fluid` 复用与 PCHIP 内部等压表加速（保留近饱和 $\pm 2.5\text{ K}$ 与近临界全直接闪蒸），R410A 冷凝器 $N=40$ 求解从 80 s 提速至 ~3 s（**>25× 提速**）；
  - 新增 R515B 组分估算支持（缺专用 MIX 时阻止自动选型，覆盖 `R515B.MIX` 别名）及 CoolProp-only 模式友好中文提示。
- **多流程非均匀 UA、充注量与局部阻力**：
  - 按实际相邻板拓扑与轴向重叠面积独立积分各换热块 UA，联立检查压力、热修正、壁温、流体温度与段焓残差，无法反演的并流多流程保持未收敛标记；
  - 充注量按各流程真实截面与长度积分，新增均相 / Zivi 滑移估算选项，以及五项实测局部阻力系数（进口角孔、分配、转弯、汇流、出口角孔），桌面端/Web/Excel 同步展示。
- **自动选型与前后端工程体验完善**：
  - 选型取消热负荷/压降/出口温度隐含放宽，增加材料温度、冰点、承压与收敛硬约束，并修复跨类型全库筛选（GPHE→BPHE）承压误限幅问题；
  - 补齐 Excel Sheet 2（沿程分段分布）22 列对齐、零换热量收敛与局部阻力结算、旧版 `braze_filler` 兼容、盐水 `vol%` 拦截、Web 中文校核错误透传及前端表单异常捕获。
- **测试与 Windows 打包**：全量 57 项单元测试在 REFPROP+CoolProp 与 CoolProp-only 双后端下 100% 通过；Windows 独立版 `OpenPHE.exe` 仅含出厂板型，零 REFPROP 授权文件，并通过 `--self-test` 与 `--gui-smoke` 双重验证。
