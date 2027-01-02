# OpenPHE `work/ze-evaporation` (`ec91ae1`) Windows 实机验收报告

- **验证时间**：2027-01-02 (UTC+8)
- **目标分支 / 提交 SHA**：`origin/work/ze-evaporation` / `ec91ae1136c3bb52aa2cbef6ddf51ce8f1078689`（全部 143 个文件 SHA-1 校验一致；独立隔离目录验证，未改动原本地项目及本地板片库）
- **操作系统 / Python**：`Windows-11-10.0.26300-SP0` / `Python 3.12.9`
- **OpenPHE / CoolProp**：`0.1.9` / `8.1.0`
- **NIST REFPROP**：**`10.0`**，`C:\Program Files (x86)\REFPROP\REFPRP64.DLL`（`OPENPHE_DISABLE_REFPROP` 未设置，`PropertyEngine("refprop")` 探针 `R1234zeE` 返回 `REFPROP 10.0`，`T_C = 5.0 °C, h = 297111.23 J/kg`，无静默回退）

---

## 1. 全量 Python `unittest` 结果（31 个测试模块，238 项，耗时 741.24 s）

- **命令**：`python -m unittest discover -s tests -v`
- **退出码**：`1`
- **统计**：**通过 233 / 失败 2 / 错误 2 / 跳过 1**

### 原 Linux 跳过的 3 项 REFPROP 专属测试（全部真实执行，REFPROP 跳过 = 0）

| 测试用例 | 状态 | 说明 |
|---|---|---|
| `test_openphe.py::test_p0_refprop_mix_survives_engine_recreation_and_forced_mode` | **PASS** | 真实 REFPROP 10.0 实跑通过 |
| `test_openphe.py::test_refprop_detected_and_phases_accurate` | **PASS** | 真实 REFPROP 10.0 实跑通过 |
| `test_rc1.py::test_refprop_mixture_pcrit_and_condenser_speed` | **FAIL** | 4 种混合工质临界压、R454B `QMASS` 干度闪蒸、冷凝器收敛与速度 `<15 s` 均通过；仅第 99 行历史 RC1 断言 `74.97 ± 0.5 kW` 失败，当前分支在 REFPROP 10.0 下实算 **`74.3417 kW`**（CoolProp 下为 `73.8262 kW`） |

### 重点模块结果

- `test_validation_and_split_calibration`：**4/4 PASS**
- `test_ze_evaporation_p0`：**7/7 PASS**
- `test_volume_geometry`：**8/8 PASS**（`test_basis_coverage` 已通过）
- `test_round7`：**10 PASS / 1 SKIPPED**（仅 `test_r7_12_web_3d_single_plate_true_mm_geometry_and_ridge_angle` 因本机未安装 Node.js 跳过：`'node not installed'`）
- `test_round5`：**9 PASS / 1 FAIL / 1 ERROR**（`test_f06` 后端不一致失败，`test_f07` 缺 `node` 报错）

---

## 2. JS 测试、Qt GUI 冒烟、冻结 EXE 自检与 Web 单片 3D 抽查

| 项目 | 退出码 / 结论 | 关键输出 |
|---|---|---|
| JS 语法检查与 `.mjs` 单测 | 未执行（本机无 Node.js） | 本机 `PATH` 及常见目录均未安装 `node.exe` |
| `python -m openphe.main --gui-smoke` | **`0`** | `GUI_SMOKE_OK REFPROP 10.0 Q=196.781kW 1.0` |
| `pyinstaller --clean --noconfirm OpenPHE.spec` | **`0`** | 构建成功；已复制 `data\plate_library.json`（21,610 bytes）到 `dist\OpenPHE\data\` |
| `.\dist\OpenPHE\OpenPHE.exe --self-test` | **`0`** | `SELF_TEST_OK v0.1.9 | plates=16 | Q=196.78 kW | dP=7.70/12.12 kPa` |
| `.\dist\OpenPHE\OpenPHE.exe --gui-smoke` | **`0`** | `GUI_SMOKE_OK REFPROP 10.0 Q=196.781kW 1.0` |
| Web 单片 3D 抽查 (`3D / 2D 交互视图 -> 单片 3D`) | **通过** | 无控制台报错；顶部显示 `v0.1.9 | NIST REFPROP 10.0 优先 + CoolProp 水溶液`；四只角孔真实穿透可见内壁孔圈；旋转 180° 正/背面标签与端口色环镜像切换清晰、Z-buffer 无穿模；修改 `L_p=650 / W_p=320 / β=60°` 实时重绘且居中无裁切 |

---

## 3. 完整 Traceback（2 FAIL + 2 ERROR）

```text
======================================================================
ERROR: test_p2_4_3d_nozzles_never_overlap_for_even_passes (test_round4.TestRoundFour.test_p2_4_3d_nozzles_never_overlap_for_even_passes)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "C:\Users\Administrator\.gemini\antigravity\scratch\OpenPHE-ze-rp\tests\test_round4.py", line 500, in test_p2_4_3d_nozzles_never_overlap_for_even_passes
    proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, timeout=15)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "C:\Users\Administrator\AppData\Roaming\uv\python\cpython-3.12.9-windows-x86_64-none\Lib\subprocess.py", line 550, in run
    with Popen(*popenargs, **kwargs) as process:
         ^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "C:\Users\Administrator\AppData\Roaming\uv\python\cpython-3.12.9-windows-x86_64-none\Lib\subprocess.py", line 1028, in __init__
    self._execute_child(args, executable, preexec_fn, close_fds,
  File "C:\Users\Administrator\AppData\Roaming\uv\python\cpython-3.12.9-windows-x86_64-none\Lib\subprocess.py", line 1540, in _execute_child
    hp, ht, pid, tid = _winapi.CreateProcess(executable, args,
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
FileNotFoundError: [WinError 2] 系统找不到指定的文件。

======================================================================
ERROR: test_f07_web_manual_calib_edit_clears_source_plate (test_round5.Round5AuditTests.test_f07_web_manual_calib_edit_clears_source_plate)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "C:\Users\Administrator\.gemini\antigravity\scratch\OpenPHE-ze-rp\tests\test_round5.py", line 425, in test_f07_web_manual_calib_edit_clears_source_plate
    proc = subprocess.run(
           ^^^^^^^^^^^^^^^
  File "C:\Users\Administrator\AppData\Roaming\uv\python\cpython-3.12.9-windows-x86_64-none\Lib\subprocess.py", line 550, in run
    with Popen(*popenargs, **kwargs) as process:
         ^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "C:\Users\Administrator\AppData\Roaming\uv\python\cpython-3.12.9-windows-x86_64-none\Lib\subprocess.py", line 1028, in __init__
    self._execute_child(args, executable, preexec_fn, close_fds,
  File "C:\Users\Administrator\AppData\Roaming\uv\python\cpython-3.12.9-windows-x86_64-none\Lib\subprocess.py", line 1540, in _execute_child
    hp, ht, pid, tid = _winapi.CreateProcess(executable, args,
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
FileNotFoundError: [WinError 2] 系统找不到指定的文件。

======================================================================
FAIL: test_refprop_mixture_pcrit_and_condenser_speed (test_rc1.TestRC1.test_refprop_mixture_pcrit_and_condenser_speed)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "C:\Users\Administrator\.gemini\antigravity\scratch\OpenPHE-ze-rp\tests\test_rc1.py", line 99, in test_refprop_mixture_pcrit_and_condenser_speed
    self.assertAlmostEqual(r.Q_total_kW, 74.97, delta=0.5)
AssertionError: 74.34173512440312 != 74.97 within 0.5 delta (0.6282648755968836 difference)

======================================================================
FAIL: test_f06_sweep_rejects_out_of_range_and_preserves_design_mesh (test_round5.Round5AuditTests.test_f06_sweep_rejects_out_of_range_and_preserves_design_mesh)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "C:\Users\Administrator\.gemini\antigravity\scratch\OpenPHE-ze-rp\tests\test_round5.py", line 326, in test_f06_sweep_rejects_out_of_range_and_preserves_design_mesh
    self.assertAlmostEqual(row_des["Q_kW"], round(ref.Q_total_kW, 3), places=3)
AssertionError: 18.505 != 18.497 within 3 places (0.007999999999999119 difference)
```

---

## 4. 根因定位与修复建议

1. **`tests/test_rc1.py:99` (`test_refprop_mixture_pcrit_and_condenser_speed`)**：历史 RC1 冷凝器 REFPROP 基准 `74.97 ± 0.5 kW` 已随冷凝关联式更新漂移至 `74.3417 kW`（CoolProp 为 `73.8262 kW`），建议更新该断言基准。
2. **`tests/test_round5.py:326` (`test_f06_sweep_rejects_out_of_range_and_preserves_design_mesh`)**：`self.eng` 固定为 `CoolProp`，而 `base.solver.property_backend` 保持默认 `"auto"`，在装有 REFPROP 10 的本机上 `/api/sweep` 自动走 REFPROP 10（`18.505 kW`），与 `ref`（CoolProp `18.497 kW`）相差 `0.008 kW`。在 `test_f06` 中显式设置 `base.solver.property_backend = "coolprop"` 即可统一双端后端。
3. **`tests/test_round4.py:500` 与 `tests/test_round5.py:425`**：未做 `shutil.which("node")` 存在性检查，在无 Node.js 的 Windows 机器上直接抛出 `FileNotFoundError`，建议参照 `tests/test_round7.py` 添加 `if not shutil.which("node"): self.skipTest("node not installed")`。
