"""Left-side Structure panel: Plate Geometry, BPHE/GPHE Assembly, and Pass Topology."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..models.assembly import BRAZE_FILLERS, GASKET_MATERIALS, AssemblyConfig, PassConfig
from ..models.plate import PLATE_MATERIALS, PlateGeometry
from ..models.plate_library import PlateLibrary, PlateLibraryEntry
from ..models.project import PHEProject
from .plate_library_dialog import PlateLibraryDialog


def _dspin(lo: float, hi: float, dec: int, step: float, val: float) -> QDoubleSpinBox:
    sb = QDoubleSpinBox()
    sb.setRange(lo, hi)
    sb.setDecimals(dec)
    sb.setSingleStep(step)
    sb.setValue(val)
    return sb


class StructurePanel(QWidget):
    """Geometry, native BPHE/GPHE assembly, and multi-pass configuration panel."""

    structureChanged = Signal()
    quickViewRequested = Signal(str)    # "plate_3d" | "plate_2d" | "assembly_3d" | "flow_pass"
    plateCalibrationLoaded = Signal(object)  # emits PlateLibraryEntry when calibrated plate adopted

    def __init__(self, library: Optional[PlateLibrary] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._loading = False
        self._library = library or PlateLibrary()

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(6)

        # Quick-view studio jump bar at top of Structure panel
        qbar = QHBoxLayout()
        qbar.setSpacing(6)
        for lbl, mode in (("单片 3D", "plate_3d"), ("2D 剖面", "plate_2d"), ("整机 3D", "assembly_3d")):
            btn_q = QPushButton(lbl)
            btn_q.setObjectName("QuickViewBtn")
            btn_q.clicked.connect(lambda _=False, m=mode: self.quickViewRequested.emit(m))
            qbar.addWidget(btn_q, 1)
        root.addLayout(qbar)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs)

        # --- Tab 1: Plate Geometry (Scrollable, with Native Asymmetric Channel support) ---
        t_plate_scroll = QScrollArea()
        t_plate_scroll.setWidgetResizable(True)
        t_plate = QWidget()
        pl = QVBoxLayout(t_plate)
        grp_p = QGroupBox("板片几何参数（波纹全深定义）")
        pf = QFormLayout(grp_p)

        self.ed_plate_name = QLineEdit("BPHE-526x246")
        self.sp_Lp = _dspin(80.0, 3500.0, 1, 10.0, 526.0)
        self.sp_Wp = _dspin(40.0, 1500.0, 1, 10.0, 246.0)
        self.chk_asym = QCheckBox("启用非对称通道（冷热侧独立几何）")
        self.chk_asym.setToolTip("启用后可分别为冷侧和热侧设置不同的波纹全深、节距、波纹角、间隙系数和角孔直径")
        self.chk_asym.setStyleSheet("color: #0f766e; font-weight: bold;")
        self.lbl_bpress = QLabel("中面峰谷高 b_press (mm):")
        self.sp_bpress = _dspin(0.6, 10.0, 2, 0.1, 2.0)
        self.sp_bpress.setToolTip("板片中面峰谷高 = 2 × 半振幅，不含板厚。无压紧节距和净容积时净间隙 b = b_press × kb。")
        self.lbl_pitch = QLabel("波纹节距 pitch (mm):")
        self.sp_pitch = _dspin(2.5, 40.0, 2, 0.5, 7.0)
        self.lbl_beta = QLabel("波纹角 β (°):")
        self.sp_beta = _dspin(15.0, 75.0, 1, 5.0, 45.0)
        self.cmb_angle_conv = QComboBox()
        self.cmb_angle_conv.addItem("主流轴 (VDI/Martin: 60°硬 / 30°软)", "flow_axis")
        self.cmb_angle_conv.addItem("水平轴 (UniSim: 30°硬, 自动 90°−β)", "horizontal")
        self.cmb_angle_conv.setToolTip("相对主流轴：60°=硬板, 30°=软板 (VDI/Martin)；相对水平轴：30°=硬板, 60°=软板，求解时自动换算为 90°−β")
        self.sp_comp_pitch = _dspin(0.0, 20.0, 2, 0.1, 0.0)
        self.sp_comp_pitch.setSpecialValueText("未指定")
        self.sp_vol = _dspin(0, 1e6, 6, 1, 0)
        self.sp_vol_c = _dspin(0, 1e6, 6, 1, 0)
        for box in (self.sp_vol, self.sp_vol_c):
            box.setSpecialValueText("未指定")
            box.setToolTip("每条流道有效区净容积，排除角孔、集管与分配区。b = V / 投影面积，同侧与压紧节距互斥。")
        self.sp_comp_pitch.setToolTip("厂商样本压紧板间距 p = b + δ（>0 时直接取 b = p − δ，配合单片面积自动反推 Φ，无需猜节距与 kb）")
        self.sp_delta = _dspin(0.20, 2.00, 2, 0.05, 0.45)
        self.lbl_Dport = QLabel("角孔直径 D_port (mm):")
        self.sp_Dport = _dspin(10.0, 500.0, 1, 2.0, 54.0)
        self.lbl_edge_title = QLabel("钎焊封边宽 (mm):")
        self.sp_wedge = _dspin(0.0, 25.0, 2, 0.5, 3.5)
        self.lbl_kb = QLabel("间隙系数 kb:")
        self.sp_kb = _dspin(0.55, 1.15, 3, 0.02, 0.90)
        self.cmb_mat = QComboBox()
        self.cmb_mat.addItems(list(PLATE_MATERIALS.keys()))
        self.sp_A_ovr = _dspin(0.0, 5.0, 4, 0.01, 0.0)
        self.sp_A_ovr.setSpecialValueText("自动计算")
        self.sp_L_ovr = _dspin(0.0, 3500.0, 1, 10.0, 0.0)
        self.sp_L_ovr.setSpecialValueText("自动计算")
        self.sp_W_ovr = _dspin(0.0, 2000.0, 1, 5.0, 0.0)
        self.sp_W_ovr.setSpecialValueText("自动计算")
        self.sp_Lv = _dspin(0.0, 3400.0, 1, 10.0, 0.0)
        self.sp_Lv.setSpecialValueText("自动估算")
        self.sp_Lh = _dspin(0.0, 1400.0, 1, 5.0, 0.0)
        self.sp_Lh.setSpecialValueText("自动估算")

        self.cmb_area_model = QComboBox()
        self.cmb_area_model.addItem("仅中心主区 (L_eff×W_eff, 保守/GPHE)", "core_rect")
        self.cmb_area_model.addItem("BPHE 含角孔周边人字纹净面积", "bphe_port_net")
        self.cmb_area_model.setToolTip(
            "BPHE 钎焊板无垫片槽，左右角孔之间及角孔外围同样铺满人字波纹。\n"
            "开启后按净板面扣除 4 角孔及封边环计算角孔周边净人字纹面积，并乘以参与系数 η_port；\n"
            "沿程摩擦压降仍按孔心距 L_flow 解耦计算，避免重复放大压降。"
        )
        self.lbl_port_eta = QLabel("角孔周边参与系数 η_port:")
        self.sp_port_eta = _dspin(0.0, 1.0, 2, 0.05, 0.80)
        self.sp_port_eta.setToolTip("角孔周边人字纹的热力有效参与系数（0=仅主区，0.75~0.85 工程常用，1.0=全几何净面积）")
        self.lbl_port_collar = QLabel("角孔封边环宽 (mm):")
        self.sp_port_collar = _dspin(0.0, 30.0, 1, 0.5, 5.0)
        self.sp_port_collar.setToolTip("角孔周边的平环/钎焊密封环径向宽度（常规 BPHE 约 4~6 mm）")

        pf.addRow("型号标注:", self.ed_plate_name)
        lib_row = QHBoxLayout()
        self.btn_open_lib = QPushButton("打开开放板片库...")
        self.btn_open_lib.setObjectName("AccentOutlineBtn")
        self.btn_open_lib.clicked.connect(self._open_plate_library)
        self.btn_save_lib = QPushButton("存入板片库")
        self.btn_save_lib.clicked.connect(self._quick_save_to_library)
        lib_row.addWidget(self.btn_open_lib, 2)
        lib_row.addWidget(self.btn_save_lib, 1)
        pf.addRow("板片模板库:", lib_row)
        pf.addRow("板长 L_p (mm):", self.sp_Lp)
        pf.addRow("板宽 W_p (mm):", self.sp_Wp)
        pf.addRow("", self.chk_asym)
        pf.addRow(self.lbl_bpress, self.sp_bpress)
        pf.addRow(self.lbl_pitch, self.sp_pitch)
        pf.addRow(self.lbl_beta, self.sp_beta)
        pf.addRow("波纹角基准轴:", self.cmb_angle_conv)
        pf.addRow("单流道有效区净容积 (mL):", self.sp_vol)
        pf.addRow("压紧板间距 p_comp (mm):", self.sp_comp_pitch)
        pf.addRow("板片厚度 δ (mm):", self.sp_delta)
        pf.addRow(self.lbl_Dport, self.sp_Dport)
        pf.addRow(self.lbl_edge_title, self.sp_wedge)
        pf.addRow(self.lbl_kb, self.sp_kb)
        pf.addRow("板片材料:", self.cmb_mat)
        pf.addRow("垂直角孔中心距 L_v (mm):", self.sp_Lv)
        pf.addRow("水平角孔中心距 L_h (mm):", self.sp_Lh)
        pf.addRow("有效面积口径:", self.cmb_area_model)
        pf.addRow(self.lbl_port_eta, self.sp_port_eta)
        pf.addRow(self.lbl_port_collar, self.sp_port_collar)
        pf.addRow("单片面积覆盖 (m²):", self.sp_A_ovr)
        pf.addRow("有效长度指定 L_eff (mm):", self.sp_L_ovr)
        pf.addRow("有效宽度指定 W_eff (mm):", self.sp_W_ovr)
        pl.addWidget(grp_p)

        # Thermal Mixing H/M/L Group
        self.chk_mix = QCheckBox("启用热混合板片 (H / M / L 通道比例混装)")
        self.chk_mix.setStyleSheet("color: #1d4ed8; font-weight: bold;")
        pl.addWidget(self.chk_mix)
        self.grp_mix = QGroupBox("热混合 H / M / L 通道配比")
        mf = QFormLayout(self.grp_mix)
        self.sp_betaH = _dspin(45.0, 75.0, 1, 2.0, 60.0)
        self.sp_betaL = _dspin(20.0, 45.0, 1, 2.0, 30.0)
        self.sp_fH = _dspin(0.0, 100.0, 0, 10.0, 50.0)
        self.sp_fM = _dspin(0.0, 100.0, 0, 10.0, 0.0)
        self.sp_fL = _dspin(0.0, 100.0, 0, 10.0, 50.0)
        mf.addRow("高角板 β_H (°):", self.sp_betaH)
        mf.addRow("低角板 β_L (°):", self.sp_betaL)
        mf.addRow("H 通道占比 (%):", self.sp_fH)
        mf.addRow("M 混合通道占比 (%):", self.sp_fM)
        mf.addRow("L 通道占比 (%):", self.sp_fL)
        pl.addWidget(self.grp_mix)

        # Asymmetric Cold-Side Channel Group (shown only when chk_asym is checked)
        self.grp_asym = QGroupBox("冷侧独立通道几何（非对称模式）")
        af_c = QFormLayout(self.grp_asym)
        self.sp_bpress_c = _dspin(0.6, 10.0, 2, 0.1, 1.50)
        self.sp_bpress_c.setToolTip(self.sp_bpress.toolTip() + " 冷侧单设全深或 kb 时不继承热侧节距或净容积。")
        self.sp_bpress_c.setMinimum(0.0)
        self.sp_bpress_c.setSpecialValueText("继承")
        self.sp_bpress_c.setValue(0.0)
        self.sp_pitch_c = _dspin(2.5, 40.0, 2, 0.5, 6.50)
        self.sp_beta_c = _dspin(20.0, 75.0, 1, 5.0, 60.0)
        self.sp_kb_c = _dspin(0.55, 1.15, 3, 0.02, 0.88)
        self.sp_kb_c.setMinimum(0.0)
        self.sp_kb_c.setSpecialValueText("继承")
        self.sp_kb_c.setValue(0.0)
        self.sp_Dport_c = _dspin(10.0, 500.0, 1, 2.0, 36.0)
        for box in (self.sp_pitch_c, self.sp_beta_c, self.sp_Dport_c):
            box.setMinimum(0.0)
            box.setSpecialValueText("继承")
            box.setValue(0.0)
        af_c.addRow("冷侧单流道净容积 (mL):", self.sp_vol_c)
        af_c.addRow("冷侧峰谷高 b_press,c (mm):", self.sp_bpress_c)
        af_c.addRow("冷侧波纹节距 pitch_c (mm):", self.sp_pitch_c)
        af_c.addRow("冷侧波纹角 β_c (°):", self.sp_beta_c)
        af_c.addRow("冷侧间隙系数 kb_c:", self.sp_kb_c)
        af_c.addRow("冷侧角孔直径 D_p,c (mm):", self.sp_Dport_c)
        pl.addWidget(self.grp_asym)

        self.lbl_plate_derived = QLabel("")
        self.lbl_plate_derived.setStyleSheet(
            "background: #f1f5f9; border: 1px solid #cbd5e1; border-radius: 4px; "
            "padding: 6px; font-family: Consolas, 'Microsoft YaHei'; font-size: 11px; color: #0f172a;"
        )
        self.lbl_plate_derived.setWordWrap(True)
        pl.addWidget(self.lbl_plate_derived)
        pl.addStretch(1)
        t_plate_scroll.setWidget(t_plate)
        self.tabs.addTab(t_plate_scroll, "板片几何")

        # --- Tab 2: Assembly (Native BPHE vs GPHE) ---
        t_asm = QWidget()
        al = QVBoxLayout(t_asm)
        grp_a = QGroupBox("整机结构配置")
        af = QFormLayout(grp_a)

        self.cmb_type = QComboBox()
        self.cmb_type.addItem("钎焊式 (BPHE — 无橡胶垫片)", "brazed")
        self.cmb_type.addItem("可拆卸垫片式 (GPHE — 框架拉杆)", "gasketed")
        self.sp_ntotal = QSpinBox()
        self.sp_ntotal.setRange(4, 1000)
        self.sp_ntotal.setValue(50)

        # BPHE widgets
        self.lbl_braze_filler = QLabel("钎料类型:")
        self.cmb_braze = QComboBox()
        for disp, code in BRAZE_FILLERS:
            self.cmb_braze.addItem(disp, code)
        self.lbl_tcover = QLabel("前后端板厚 (mm):")
        self.sp_tcover = _dspin(1.0, 30.0, 1, 0.5, 4.0)
        self.lbl_tbraze = QLabel("钎焊层余量 (mm):")
        self.sp_tbraze = _dspin(0.0, 0.5, 3, 0.01, 0.05)

        # GPHE widgets
        self.lbl_gmat = QLabel("垫片材料:")
        self.cmb_gmat = QComboBox()
        self.cmb_gmat.addItems(list(GASKET_MATERIALS))
        self.lbl_tgasket = QLabel("压紧垫片厚 (mm):")
        self.sp_tgasket = _dspin(1.0, 12.0, 2, 0.2, 3.0)
        self.lbl_tfixed = QLabel("固定压紧板厚 (mm):")
        self.sp_tfixed = _dspin(10.0, 120.0, 1, 5.0, 30.0)
        self.lbl_tmov = QLabel("活动压紧板厚 (mm):")
        self.sp_tmov = _dspin(10.0, 120.0, 1, 5.0, 25.0)

        self.sp_Pdes = _dspin(0.2, 16.0, 2, 0.2, 3.0)
        self.sp_Tdes = _dspin(-60.0, 450.0, 1, 10.0, 200.0)
        self.cmb_orient = QComboBox()
        self.cmb_orient.addItem("立式安装 (Vertical，标准)", "vertical")
        self.cmb_orient.addItem("卧式安装 (Horizontal，无静压头)", "horizontal")
        self.cmb_hdir = QComboBox()
        self.cmb_hdir.addItem("自上而下 (顺重力，冷凝推荐)", "down")
        self.cmb_hdir.addItem("自下而上 (逆重力)", "up")
        self.cmb_cdir = QComboBox()
        self.cmb_cdir.addItem("自下而上 (逆重力，蒸发推荐)", "up")
        self.cmb_cdir.addItem("自上而下 (顺重力)", "down")

        af.addRow("换热器类型:", self.cmb_type)
        af.addRow("总板片数 N_total:", self.sp_ntotal)
        af.addRow(self.lbl_braze_filler, self.cmb_braze)
        af.addRow(self.lbl_tcover, self.sp_tcover)
        af.addRow(self.lbl_tbraze, self.sp_tbraze)
        af.addRow(self.lbl_gmat, self.cmb_gmat)
        af.addRow(self.lbl_tgasket, self.sp_tgasket)
        af.addRow(self.lbl_tfixed, self.sp_tfixed)
        af.addRow(self.lbl_tmov, self.sp_tmov)
        af.addRow("设计压力 (MPa):", self.sp_Pdes)
        af.addRow("设计温度 (°C):", self.sp_Tdes)
        af.addRow("安装姿态:", self.cmb_orient)
        af.addRow("热侧重力流向:", self.cmb_hdir)
        af.addRow("冷侧重力流向:", self.cmb_cdir)

        self.lbl_asm_derived = QLabel("")
        self.lbl_asm_derived.setStyleSheet(self.lbl_plate_derived.styleSheet())
        self.lbl_asm_derived.setWordWrap(True)
        af.addRow("整机统计:", self.lbl_asm_derived)
        al.addWidget(grp_a)
        al.addStretch(1)
        self.tabs.addTab(t_asm, "整机结构")

        # --- Tab 3: Pass Topology ---
        t_pass = QWidget()
        psl = QVBoxLayout(t_pass)
        grp_ps = QGroupBox("流程与接管布置")
        psf = QFormLayout(grp_ps)

        self.sp_nph = QSpinBox()
        self.sp_nph.setRange(1, 6)
        self.sp_nph.setValue(1)
        self.sp_npc = QSpinBox()
        self.sp_npc.setRange(1, 6)
        self.sp_npc.setValue(1)
        self.cmb_arr = QComboBox()
        self.cmb_arr.addItem("逆流 (Counter-flow，推荐)", "counter")
        self.cmb_arr.addItem("并流 (Parallel-flow)", "parallel")
        self.cmb_noz = QComboBox()
        self.cmb_noz.addItem("U 型接管（同侧 4 口）", "U")
        self.cmb_noz.addItem("Z 型接管（对角异侧）", "Z")

        psf.addRow("热侧流程数 N_pass_h:", self.sp_nph)
        psf.addRow("冷侧流程数 N_pass_c:", self.sp_npc)
        psf.addRow("流动型式:", self.cmb_arr)
        psf.addRow("接管布置:", self.cmb_noz)

        self.lbl_pass_derived = QLabel("")
        self.lbl_pass_derived.setStyleSheet(self.lbl_plate_derived.styleSheet())
        self.lbl_pass_derived.setWordWrap(True)
        psf.addRow("流道分配:", self.lbl_pass_derived)
        psl.addWidget(grp_ps)
        psl.addStretch(1)
        self.tabs.addTab(t_pass, "流道布置")

        # Connect signals
        for w in (
            self.sp_Lp, self.sp_Wp, self.sp_bpress, self.sp_pitch, self.sp_beta, self.sp_comp_pitch, self.sp_vol, self.sp_vol_c,
            self.sp_delta, self.sp_Dport, self.sp_wedge, self.sp_kb, self.sp_A_ovr, self.sp_L_ovr, self.sp_W_ovr,
            self.sp_Lv, self.sp_Lh, self.sp_betaH, self.sp_betaL, self.sp_fH, self.sp_fM, self.sp_fL,
            self.sp_bpress_c, self.sp_pitch_c, self.sp_beta_c, self.sp_kb_c, self.sp_Dport_c,
            self.sp_ntotal, self.sp_tcover, self.sp_tbraze, self.sp_tgasket,
            self.sp_tfixed, self.sp_tmov, self.sp_Pdes, self.sp_Tdes, self.sp_nph, self.sp_npc,
        ):
            w.valueChanged.connect(self._on_changed)
        for w in (
            self.cmb_mat, self.cmb_angle_conv, self.cmb_type, self.cmb_braze, self.cmb_gmat,
            self.cmb_arr, self.cmb_noz, self.cmb_orient, self.cmb_hdir, self.cmb_cdir,
        ):
            w.currentIndexChanged.connect(self._on_changed)
        self.ed_plate_name.textChanged.connect(self._on_changed)
        self.cmb_type.currentIndexChanged.connect(self._sync_exchanger_type_visibility)
        self.cmb_arr.currentIndexChanged.connect(self._sync_vertical_flow_dirs)
        self.cmb_hdir.currentIndexChanged.connect(self._sync_vertical_flow_dirs)
        self.cmb_orient.currentIndexChanged.connect(self._sync_vertical_flow_dirs)
        self.sp_npc.valueChanged.connect(self._sync_vertical_flow_dirs)
        self.chk_asym.toggled.connect(self._on_asym_toggled)
        self.chk_mix.toggled.connect(self._on_mix_toggled)
        self.cmb_area_model.currentIndexChanged.connect(self._on_area_model_changed)
        self.sp_port_eta.valueChanged.connect(self._on_changed)
        self.sp_port_collar.valueChanged.connect(self._on_changed)

        self._sync_exchanger_type_visibility()
        self._sync_asym_visibility()
        self._sync_mix_visibility()
        self._sync_area_model_visibility()
        self._refresh_derived()

    def _on_area_model_changed(self) -> None:
        self._sync_area_model_visibility()
        if not self._loading:
            self._refresh_derived()
            self.structureChanged.emit()

    def _sync_area_model_visibility(self) -> None:
        is_port_net = str(self.cmb_area_model.currentData() or "core_rect") == "bphe_port_net"
        for w in (self.lbl_port_eta, self.sp_port_eta, self.lbl_port_collar, self.sp_port_collar):
            w.setVisible(is_port_net)

    def _sync_vertical_flow_dirs(self) -> None:
        if self._loading:
            return
        if str(self.cmb_orient.currentData() or "vertical") != "vertical":
            return
        arr = str(self.cmb_arr.currentData() or "counter")
        hdir = str(self.cmb_hdir.currentData() or "down")
        nc = max(1, int(self.sp_npc.value()))
        s_h0 = 1 if hdir == "up" else -1
        s_c0 = s_h0 if arr == "parallel" else (-s_h0 * (1 if (nc - 1) % 2 == 0 else -1))
        expected_c = "up" if s_c0 > 0 else "down"
        idx = self.cmb_cdir.findData(expected_c)
        if idx >= 0 and self.cmb_cdir.currentIndex() != idx:
            self._loading = True
            try:
                self.cmb_cdir.setCurrentIndex(idx)
            finally:
                self._loading = False
            self._refresh_derived()
            self.structureChanged.emit()

    def _on_mix_toggled(self) -> None:
        self._sync_mix_visibility()
        if not self._loading:
            self._refresh_derived()
            self.structureChanged.emit()

    def _sync_mix_visibility(self) -> None:
        self.grp_mix.setVisible(self.chk_mix.isChecked())

    def _on_asym_toggled(self) -> None:
        self._sync_asym_visibility()
        if not self._loading:
            self._refresh_derived()
            self.structureChanged.emit()

    def _sync_asym_visibility(self) -> None:
        asym = self.chk_asym.isChecked()
        self.grp_asym.setVisible(asym)
        self.lbl_bpress.setText("热侧峰谷高 b_press,h (mm):" if asym else "中面峰谷高 b_press (mm):")
        self.lbl_pitch.setText("热侧波纹节距 pitch_h (mm):" if asym else "波纹节距 pitch (mm):")
        self.lbl_beta.setText("热侧波纹角 β_h (°):" if asym else "波纹角 β (°):")
        self.lbl_Dport.setText("热侧角孔直径 D_p,h (mm):" if asym else "角孔直径 D_port (mm):")
        self.lbl_kb.setText("热侧间隙系数 kb_h:" if asym else "间隙系数 kb:")

    def _sync_exchanger_type_visibility(self) -> None:
        is_brazed = self.cmb_type.currentData() == "brazed"
        self.lbl_edge_title.setText("钎焊封边宽 (mm):" if is_brazed else "垫片槽宽 (mm):")
        for w in (self.lbl_braze_filler, self.cmb_braze, self.lbl_tcover, self.sp_tcover, self.lbl_tbraze, self.sp_tbraze):
            w.setVisible(is_brazed)
        for w in (self.lbl_gmat, self.cmb_gmat, self.lbl_tgasket, self.sp_tgasket, self.lbl_tfixed, self.sp_tfixed, self.lbl_tmov, self.sp_tmov):
            w.setVisible(not is_brazed)

    def _on_changed(self) -> None:
        if self._loading:
            return
        self._refresh_derived()
        self.structureChanged.emit()

    def _build_current_library_entry(self) -> PlateLibraryEntry:
        a = self.get_assembly()
        p = self.get_plate()
        entry = PlateLibraryEntry(
            plate=p,
            exchanger_type=a.exchanger_type,
            duty_tags="用户自建",
            n_min=10,
            n_max=max(200, a.n_total),
            P_design_MPa=a.P_design_MPa,
            notes="由用户自建保存",
            is_builtin=False,
        )
        # Preserve existing approved ratings & calibration for the same (name, exchanger_type) (R6-01)
        for ex in self._library.entries:
            if ex.plate.name == p.name and ex.exchanger_type == a.exchanger_type:
                entry.n_min = ex.n_min
                entry.n_max = ex.n_max
                entry.P_design_MPa = ex.P_design_MPa
                entry.duty_tags = ex.duty_tags
                entry.notes = ex.notes
                entry.is_builtin = ex.is_builtin
                if ex.calib_mode != "generic":
                    entry.calibration_stale = ex.calibration_stale or (p != ex.plate)
                    entry.calib_mode = ex.calib_mode
                    entry.calib_ht_scale = ex.calib_ht_scale
                    entry.calib_dp_scale = ex.calib_dp_scale
                    entry.custom_C = ex.custom_C
                    entry.custom_m = ex.custom_m
                    entry.custom_n = ex.custom_n
                    entry.custom_K1 = ex.custom_K1
                    entry.custom_n1 = ex.custom_n1
                    entry.calib_mape_pct = ex.calib_mape_pct
                    entry.calib_note = ex.calib_note
                    entry.calib_base_corr_hot = ex.calib_base_corr_hot
                    entry.calib_base_corr_cold = ex.calib_base_corr_cold
                break
        return entry

    def _quick_save_to_library(self) -> None:
        a = self.get_assembly()
        p = self.get_plate()
        payload = {
            "plate": p.to_dict(),
            "exchanger_type": a.exchanger_type,
            "duty_tags": "用户自建",
            "n_min": 10,
            "n_max": max(200, a.n_total),
            "P_design_MPa": a.P_design_MPa,
            "notes": "由用户自建保存",
            "is_builtin": False,
        }
        try:
            saved, preserved = self._library.upsert_from_payload(payload, allow_rating_overwrite=False)
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", f"无法写入本地板片库文件：\n{exc}")
            return
        extra = (
            f"\n（已保留原有额定限值：{saved.n_min}–{saved.n_max} 片，{saved.P_design_MPa:.2f} MPa）"
            if preserved
            else ""
        )
        QMessageBox.information(
            self,
            "已存入开放板片库",
            f"已将「{saved.plate.name}」保存到本地开放板片库：\n{self._library.path}{extra}",
        )

    def _open_plate_library(self) -> None:
        if self._library.load_warning:
            QMessageBox.warning(self, "板片库恢复提示", self._library.load_warning)
            self._library.load_warning = ""
        dlg = PlateLibraryDialog(self._library, self._build_current_library_entry(), self)
        if dlg.exec() and dlg.selected_entry is not None:
            self.apply_library_entry(dlg.selected_entry)

    def apply_library_entry(
        self, entry: PlateLibraryEntry, n_total: Optional[int] = None, from_library: bool = True,
    ) -> None:
        """Apply a selected plate library entry (preserving all geometry, port distances & thermal mixing)."""
        self._loading = True
        try:
            p = entry.plate
            self.ed_plate_name.setText(p.name)
            self.sp_Lp.setValue(p.L_p)
            self.sp_Wp.setValue(p.W_p)
            self.sp_bpress.setValue(p.b_press)
            self.sp_pitch.setValue(p.pitch)
            self.sp_beta.setValue(p.beta)
            idx_ac = self.cmb_angle_conv.findData(p.angle_convention)
            self.cmb_angle_conv.setCurrentIndex(max(0, idx_ac))
            self.sp_comp_pitch.setValue(p.comp_pitch_mm)
            self.sp_vol.setValue(p.channel_volume_ml)
            self.sp_vol_c.setValue(p.channel_volume_cold_ml)
            self.sp_delta.setValue(p.delta)
            self.sp_Dport.setValue(p.D_port)
            self.sp_wedge.setValue(p.w_edge)
            self.sp_kb.setValue(p.kb)
            idx_m = self.cmb_mat.findText(p.material)
            if idx_m >= 0:
                self.cmb_mat.setCurrentIndex(idx_m)
            self.sp_A_ovr.setValue(p.A_plate_override)
            self.sp_L_ovr.setValue(p.L_eff_override)
            self.sp_W_ovr.setValue(p.W_eff_override)
            self.sp_Lv.setValue(p.L_v_port)
            self.sp_Lh.setValue(p.L_h_port)
            idx_am = self.cmb_area_model.findData(p.normalized_area_model)
            self.cmb_area_model.setCurrentIndex(max(0, idx_am))
            self.sp_port_eta.setValue(float(p.port_zone_eta))
            self.sp_port_collar.setValue(float(p.port_collar_mm))
            self._sync_area_model_visibility()

            self.chk_asym.setChecked(p.asymmetric)
            self.sp_bpress_c.setValue(p.b_press_cold)
            self.sp_pitch_c.setValue(p.pitch_cold)
            self.sp_beta_c.setValue(p.beta_cold)
            self.sp_kb_c.setValue(p.kb_cold)
            self.sp_Dport_c.setValue(p.D_port_cold)
            self._sync_asym_visibility()

            self.chk_mix.setChecked(p.thermal_mixing)
            self.sp_betaH.setValue(p.beta_H)
            self.sp_betaL.setValue(p.beta_L)
            self.sp_fH.setValue(p.frac_H * 100.0)
            self.sp_fM.setValue(p.frac_M * 100.0)
            self.sp_fL.setValue(p.frac_L * 100.0)
            self._sync_mix_visibility()

            idx_t = self.cmb_type.findData(entry.exchanger_type)
            if idx_t >= 0:
                self.cmb_type.setCurrentIndex(idx_t)
            self.sp_Pdes.setValue(entry.P_design_MPa)
            if n_total is not None:
                self.sp_ntotal.setValue(int(n_total))
            self._sync_exchanger_type_visibility()
            if from_library:
                self._lib_rating_snap = (
                    f"{entry.exchanger_type}:{entry.plate.name}",
                    int(entry.n_min),
                    int(entry.n_max),
                    float(entry.P_design_MPa),
                    entry.geometry_digest(),
                )
            else:
                self._lib_rating_snap = None
        finally:
            self._loading = False
        self._refresh_derived()
        if from_library or entry.is_calibrated:
            self.plateCalibrationLoaded.emit(entry)
        self.structureChanged.emit()

    def _refresh_derived(self) -> None:
        p = self.get_plate()
        a = self.get_assembly()
        # Dynamically enforce n_pass <= n_channels on both sides so invalid topologies cannot be entered
        max_nph = max(1, min(6, a.n_channels_hot))
        max_npc = max(1, min(6, a.n_channels_cold))
        self.sp_nph.blockSignals(True)
        self.sp_npc.blockSignals(True)
        self.sp_nph.setMaximum(max_nph)
        self.sp_npc.setMaximum(max_npc)
        if self.sp_nph.value() > max_nph:
            self.sp_nph.setValue(max_nph)
        if self.sp_npc.value() > max_npc:
            self.sp_npc.setValue(max_npc)
        self.sp_nph.blockSignals(False)
        self.sp_npc.blockSignals(False)
        ps = self.get_passes()
        ch_h = p.hot_channel
        ch_c = p.cold_channel
        conv_note = f" | 主流基准 β={ch_h.beta:.1f}°" if p.angle_convention == "horizontal" else ""
        cat_note = " [样本直录 p_comp]" if p.comp_pitch_mm > p.delta + 0.1 else ""
        if p.asymmetric:
            txt = (
                f"【非对称通道】截面积比 A_h/A_c = {p.channel_area_ratio:.2f} | 展开系数 Φ={p.Phi:.4f}{conv_note}\n"
                f"热侧: b_h={ch_h.b_mm:.2f} mm | De_h={ch_h.De_mm:.2f} mm | A_ch={ch_h.A_channel_m2*1e6:.1f} mm²\n"
                f"冷侧: b_c={ch_c.b_mm:.2f} mm | De_c={ch_c.De_mm:.2f} mm | A_ch={ch_c.A_channel_m2*1e6:.1f} mm²\n"
                f"主区尺寸 {p.L_eff_mm:.1f}×{p.W_eff_mm:.1f} mm | 流路 L_flow={p.L_flow_mm:.1f} mm | 单片面积 {p.A_plate_m2:.4f} m²"
            )
        else:
            txt = (
                f"半幅 a={p.amplitude_mm:.2f} mm | X={p.X:.3f} | 展开系数 Φ={p.Phi:.4f}{cat_note}{conv_note}\n"
                f"平均间隙 b={p.b_mm:.2f} mm | 当量直径 De={p.De_mm:.2f} mm\n"
                f"主区尺寸 {p.L_eff_mm:.1f}×{p.W_eff_mm:.1f} mm | 流路 L_flow={p.L_flow_mm:.1f} mm | 单片面积 {p.A_plate_m2:.4f} m²\n"
                f"单流道截面积 {p.A_channel_m2 * 1e6:.1f} mm² | 导热系数 {p.k_wall:.1f} W/(m·K)"
            )
        txt += f"\n面积口径：{p.area_source} | 投影 {p.A_core_proj_m2:.4f} + {p.A_port_band_eff_m2:.4f} = {p.A_proj_m2:.4f} m²"
        txt += f"\n净间隙来源：{ch_h.b_source}"
        if p.asymmetric:
            txt += f"（热） / {ch_c.b_source}（冷）"
        txt += f"\nΦ 来源 (热/冷)：{ch_h.phi_source} / {ch_c.phi_source}"
        txt += f"\n单流道有效区 (热/冷)：{ch_h.active_volume_ml:.4f} / {ch_c.active_volume_ml:.4f} mL"
        warns = p.validate()
        if not a.is_brazed and p.normalized_area_model == "bphe_port_net":
            warns = list(warns) + ["GPHE 角孔外围多为垫片与导流区，建议改用 core_rect 或降低 η_port"]
        if warns:
            txt += "\n⚠ " + "；".join(warns[:2])
        self.lbl_plate_derived.setText(txt)
        bc_arg = ch_c.b_mm if p.asymmetric else None
        pitch_mm = a.plate_pitch_mm(ch_h.b_mm, p.delta, bc_arg)
        bundle_mm = a.bundle_length_mm(ch_h.b_mm, p.delta, bc_arg)
        A_tot = a.n_thermal_plates * p.A_plate_m2
        self.lbl_asm_derived.setText(
            f"有效传热板 N_e={a.n_thermal_plates} | 总换热面积 A={A_tot:.3f} m²\n"
            f"总流道 N_ch={a.n_channels_total}（热侧 {a.n_channels_hot} / 冷侧 {a.n_channels_cold}）\n"
            f"平均叠加节距 p={pitch_mm:.2f} mm | 整机厚度 L={bundle_mm:.1f} mm"
        )
        ch_h_list = ps.channels_per_pass(a.n_channels_hot, ps.n_pass_hot)
        ch_c_list = ps.channels_per_pass(a.n_channels_cold, ps.n_pass_cold)
        self.lbl_pass_derived.setText(
            f"流路代号: {ps.label}\n"
            f"热侧各流程流道数: {ch_h_list}\n"
            f"冷侧各流程流道数: {ch_c_list}"
        )

    def get_plate(self) -> PlateGeometry:
        asym = self.chk_asym.isChecked()
        mix = self.chk_mix.isChecked()
        return PlateGeometry(
            name=self.ed_plate_name.text().strip() or "Plate",
            L_p=self.sp_Lp.value(),
            W_p=self.sp_Wp.value(),
            b_press=self.sp_bpress.value(),
            pitch=self.sp_pitch.value(),
            comp_pitch_mm=self.sp_comp_pitch.value(),
            channel_volume_ml=self.sp_vol.value(),
            channel_volume_cold_ml=self.sp_vol_c.value() if asym else 0.0,
            beta=self.sp_beta.value(),
            angle_convention=str(self.cmb_angle_conv.currentData() or "flow_axis"),
            delta=self.sp_delta.value(),
            D_port=self.sp_Dport.value(),
            w_edge=self.sp_wedge.value(),
            kb=self.sp_kb.value(),
            material=self.cmb_mat.currentText(),
            A_plate_override=self.sp_A_ovr.value(),
            L_eff_override=self.sp_L_ovr.value(),
            W_eff_override=self.sp_W_ovr.value(),
            L_v_port=self.sp_Lv.value(),
            L_h_port=self.sp_Lh.value(),
            area_model=str(self.cmb_area_model.currentData() or "core_rect"),
            port_zone_eta=self.sp_port_eta.value(),
            port_collar_mm=self.sp_port_collar.value(),
            asymmetric=asym,
            b_press_cold=self.sp_bpress_c.value() if asym else 0.0,
            pitch_cold=self.sp_pitch_c.value() if asym else 0.0,
            beta_cold=self.sp_beta_c.value() if asym else 0.0,
            kb_cold=self.sp_kb_c.value() if asym else 0.0,
            D_port_cold=self.sp_Dport_c.value() if asym else 0.0,
            thermal_mixing=mix,
            beta_H=self.sp_betaH.value(),
            beta_L=self.sp_betaL.value(),
            frac_H=self.sp_fH.value() / 100.0,
            frac_M=self.sp_fM.value() / 100.0,
            frac_L=self.sp_fL.value() / 100.0,
        )

    def get_assembly(self) -> AssemblyConfig:
        etype = str(self.cmb_type.currentData() or "brazed")
        lib_src = ""
        lib_nmin = 0
        lib_nmax = 0
        lib_pdes = 0.0
        lib_dig = ""
        snap = getattr(self, "_lib_rating_snap", None)
        if snap is not None:
            s_key, s_nmin, s_nmax, s_pdes, s_dig = snap
            cur_plate = self.get_plate()
            cur_key = f"{etype}:{cur_plate.name}"
            cur_dig = PlateLibraryEntry(plate=cur_plate, exchanger_type=etype).geometry_digest()
            if cur_key == s_key and (not s_dig or cur_dig == s_dig):
                lib_src, lib_nmin, lib_nmax, lib_pdes, lib_dig = s_key, s_nmin, s_nmax, s_pdes, s_dig
            else:
                self._lib_rating_snap = None
        return AssemblyConfig(
            exchanger_type=etype,
            n_total=self.sp_ntotal.value(),
            braze_filler=str(self.cmb_braze.currentData() or "Cu"),
            t_cover_mm=self.sp_tcover.value(),
            t_braze_mm=self.sp_tbraze.value(),
            gasket_material=self.cmb_gmat.currentText(),
            t_gasket_mm=self.sp_tgasket.value(),
            t_frame_fixed_mm=self.sp_tfixed.value(),
            t_frame_movable_mm=self.sp_tmov.value(),
            P_design_MPa=self.sp_Pdes.value(),
            T_design_C=self.sp_Tdes.value(),
            library_source_plate=lib_src,
            library_n_min=lib_nmin,
            library_n_max=lib_nmax,
            library_P_design_MPa=lib_pdes,
            library_geom_digest=lib_dig,
            orientation=str(self.cmb_orient.currentData() or "vertical"),
            hot_flow_dir=str(self.cmb_hdir.currentData() or "down"),
            cold_flow_dir=str(self.cmb_cdir.currentData() or "up"),
        )

    def get_passes(self) -> PassConfig:
        return PassConfig(
            n_pass_hot=self.sp_nph.value(),
            n_pass_cold=self.sp_npc.value(),
            arrangement=str(self.cmb_arr.currentData() or "counter"),
            nozzle_layout=str(self.cmb_noz.currentData() or "U"),
        )

    def load_project(self, project: PHEProject) -> None:
        self._loading = True
        try:
            p, a, ps = project.plate, project.assembly, project.passes
            self.ed_plate_name.setText(p.name)
            self.sp_Lp.setValue(p.L_p)
            self.sp_Wp.setValue(p.W_p)
            self.sp_bpress.setValue(p.b_press)
            self.sp_pitch.setValue(p.pitch)
            self.sp_beta.setValue(p.beta)
            idx_ac = self.cmb_angle_conv.findData(p.angle_convention)
            self.cmb_angle_conv.setCurrentIndex(max(0, idx_ac))
            self.sp_comp_pitch.setValue(p.comp_pitch_mm)
            self.sp_vol.setValue(p.channel_volume_ml)
            self.sp_vol_c.setValue(p.channel_volume_cold_ml)
            self.sp_delta.setValue(p.delta)
            self.sp_Dport.setValue(p.D_port)
            self.sp_wedge.setValue(p.w_edge)
            self.sp_kb.setValue(p.kb)
            idx_m = self.cmb_mat.findText(p.material)
            if idx_m >= 0:
                self.cmb_mat.setCurrentIndex(idx_m)
            self.sp_A_ovr.setValue(p.A_plate_override)
            self.sp_L_ovr.setValue(p.L_eff_override)
            self.sp_W_ovr.setValue(p.W_eff_override)
            self.sp_Lv.setValue(p.L_v_port)
            self.sp_Lh.setValue(p.L_h_port)
            idx_am = self.cmb_area_model.findData(p.normalized_area_model)
            self.cmb_area_model.setCurrentIndex(max(0, idx_am))
            self.sp_port_eta.setValue(float(p.port_zone_eta))
            self.sp_port_collar.setValue(float(p.port_collar_mm))
            self._sync_area_model_visibility()

            self.chk_asym.setChecked(p.asymmetric)
            self.sp_bpress_c.setValue(p.b_press_cold)
            self.sp_pitch_c.setValue(p.pitch_cold)
            self.sp_beta_c.setValue(p.beta_cold)
            self.sp_kb_c.setValue(p.kb_cold)
            self.sp_Dport_c.setValue(p.D_port_cold)
            self._sync_asym_visibility()

            self.chk_mix.setChecked(p.thermal_mixing)
            self.sp_betaH.setValue(p.beta_H)
            self.sp_betaL.setValue(p.beta_L)
            self.sp_fH.setValue(p.frac_H * 100.0)
            self.sp_fM.setValue(p.frac_M * 100.0)
            self.sp_fL.setValue(p.frac_L * 100.0)
            self._sync_mix_visibility()

            idx_t = self.cmb_type.findData(a.exchanger_type)
            self.cmb_type.setCurrentIndex(max(0, idx_t))
            self.sp_ntotal.setValue(a.n_total)
            idx_b = self.cmb_braze.findData(a.braze_filler)
            if idx_b >= 0:
                self.cmb_braze.setCurrentIndex(idx_b)
            self.sp_tcover.setValue(a.t_cover_mm)
            self.sp_tbraze.setValue(a.t_braze_mm)
            idx_g = self.cmb_gmat.findText(a.gasket_material)
            if idx_g >= 0:
                self.cmb_gmat.setCurrentIndex(idx_g)
            self.sp_tgasket.setValue(a.t_gasket_mm)
            self.sp_tfixed.setValue(a.t_frame_fixed_mm)
            self.sp_tmov.setValue(a.t_frame_movable_mm)
            self.sp_Pdes.setValue(a.P_design_MPa)
            self.sp_Tdes.setValue(a.T_design_C)
            if a.library_source_plate and a.library_n_min > 0 and a.library_n_max >= a.library_n_min:
                self._lib_rating_snap = (
                    a.library_source_plate,
                    int(a.library_n_min),
                    int(a.library_n_max),
                    float(a.library_P_design_MPa or a.P_design_MPa),
                    a.library_geom_digest,
                )
            else:
                self._lib_rating_snap = None
            self.cmb_orient.setCurrentIndex(max(0, self.cmb_orient.findData(a.orientation)))
            self.cmb_hdir.setCurrentIndex(max(0, self.cmb_hdir.findData(a.hot_flow_dir)))
            self.cmb_cdir.setCurrentIndex(max(0, self.cmb_cdir.findData(a.cold_flow_dir)))

            self.sp_nph.setValue(ps.n_pass_hot)
            self.sp_npc.setValue(ps.n_pass_cold)
            idx_arr = self.cmb_arr.findData(ps.arrangement)
            self.cmb_arr.setCurrentIndex(max(0, idx_arr))
            idx_noz = self.cmb_noz.findData(ps.nozzle_layout)
            self.cmb_noz.setCurrentIndex(max(0, idx_noz))
            self._sync_exchanger_type_visibility()
        finally:
            self._loading = False
        self._refresh_derived()
