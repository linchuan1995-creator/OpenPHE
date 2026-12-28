"""Studio CAD-grade 3D Plate & Assembly Viewer, 2D Engineering Drawing + Corrugation Profile, and Flow-Pass Diagram."""

from __future__ import annotations

import math
from typing import Optional

import matplotlib
import matplotlib.cm as cm
import matplotlib.colors as mcolors
import matplotlib.patches as mpatches
import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.colors import LightSource
from matplotlib.figure import Figure
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..models.project import PHEProject
from ..solver.segmented import SimulationResult


def _box_faces(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> list[list[tuple[float, float, float]]]:
    return [
        [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0)],
        [(x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)],
        [(x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)],
        [(x0, y1, z0), (x1, y1, z0), (x1, y1, z1), (x0, y1, z1)],
        [(x0, y0, z0), (x0, y1, z0), (x0, y1, z1), (x0, y0, z1)],
        [(x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)],
    ]


class PlatePreviewWidget(QWidget):
    """Studio-grade CAD 3D viewer (Single Plate 3D / Explodable Assembly 3D), 2D Engineering Drawing, and Flow-Pass Diagram.

    ``default_mode`` selects the initial view:
    - ``"assembly_3d"`` (index 0): Studio CAD 3D Assembly with corrugated pack, metallic frames & flanged nozzles
    - ``"plate_2d"``    (index 1): 2D Engineering Drawing (with beta angle callout) + true-scale wave cross-section
    - ``"flow_pass"``   (index 2): Multi-pass flow topology schematic
    - ``"plate_3d"``    (index 3): True 3D sinusoidal chevron corrugated single-plate surface mesh
    """

    _MODE_TO_INDEX = {
        "assembly_3d": 0,
        "plate_2d": 1,
        "flow_pass": 2,
        "plate_3d": 3,
    }

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        default_mode: str = "assembly_3d",
        hide_view_selector: bool = False,
    ) -> None:
        super().__init__(parent)
        self._project: Optional[PHEProject] = None
        self._result: Optional[SimulationResult] = None
        self._default_elev: float = 22.0 if default_mode != "plate_3d" else 34.0
        self._default_azim: float = -40.0 if default_mode != "plate_3d" else -52.0
        self._elev: float = self._default_elev
        self._azim: float = self._default_azim
        self._ax3d = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Clean studio CAD control strip
        bar1 = QHBoxLayout()
        bar1.setSpacing(7)

        self.lbl_view = QLabel("视图:")
        self.cmb_view = QComboBox()
        self.cmb_view.addItems([
            "整机 3D 结构",
            "单片 2D 工程图 + 波纹剖面",
            "多流程流路拓扑",
            "单片 3D 真实波纹曲面",
        ])
        self.cmb_view.setCurrentIndex(self._MODE_TO_INDEX.get(default_mode, 0))
        self.cmb_view.currentIndexChanged.connect(self._on_view_mode_changed)
        bar1.addWidget(self.lbl_view)
        bar1.addWidget(self.cmb_view)
        if hide_view_selector:
            self.lbl_view.setVisible(False)
            self.cmb_view.setVisible(False)

        self.lbl_color = QLabel("着色:")
        self.cmb_color = QComboBox()
        self.cmb_color.addItems(["结构材质", "热侧沿程温度", "冷侧沿程温度"])
        self.cmb_color.currentIndexChanged.connect(self.redraw)
        bar1.addWidget(self.lbl_color)
        bar1.addWidget(self.cmb_color)

        self.lbl_exp = QLabel("展开:")
        self.sld_explode = QSlider(Qt.Orientation.Horizontal)
        self.sld_explode.setRange(0, 100)
        self.sld_explode.setValue(0)
        self.sld_explode.setFixedWidth(115)
        self.sld_explode.setToolTip("拖动展开板片组，查看内部冷/热交替通道及非对称宽窄流道")
        self.sld_explode.valueChanged.connect(self.redraw)
        bar1.addWidget(self.lbl_exp)
        bar1.addWidget(self.sld_explode)

        self._cam_btns: list[QPushButton] = []
        for lbl, elev, azim in (
            ("等轴测", 22.0, -40.0),
            ("正视", 0.0, -90.0),
            ("侧视", 0.0, 0.0),
            ("复位", self._default_elev, self._default_azim),
        ):
            b = QPushButton(lbl)
            b.setObjectName("CamBtn")
            b.setFixedHeight(26)
            b.clicked.connect(lambda _=False, e=elev, a=azim: self._set_camera(e, a))
            bar1.addWidget(b)
            self._cam_btns.append(b)

        btn_ref = QPushButton("刷新")
        btn_ref.setObjectName("CamBtn")
        btn_ref.setFixedHeight(26)
        btn_ref.clicked.connect(self.redraw)
        bar1.addWidget(btn_ref)

        self.lbl_hint = QLabel("计算后可选热/冷侧温度云图 · 鼠标左键拖拽旋转 3D")
        self.lbl_hint.setStyleSheet("color: #64748b; font-size: 11px; padding-left: 4px;")
        bar1.addWidget(self.lbl_hint)
        bar1.addStretch(1)
        layout.addLayout(bar1)

        # Compact spec banner
        self.lbl_info = QLabel("")
        self.lbl_info.setStyleSheet(
            "background: #f0fdfa; border: 1px solid #ccebe5; border-radius: 5px; "
            "padding: 4px 10px; color: #115e59; font-size: 11.5px; font-weight: 500;"
        )
        layout.addWidget(self.lbl_info)

        # Matplotlib Studio Canvas (pure white)
        self.fig = Figure(figsize=(8.6, 5.8), dpi=100, facecolor="#ffffff")
        self.canvas = FigureCanvasQTAgg(self.fig)
        layout.addWidget(self.canvas, 1)

        self._sync_3d_controls()

    def _sync_3d_controls(self) -> None:
        idx = self.cmb_view.currentIndex()
        is_asm_3d = idx == 0
        is_any_3d = idx in (0, 3)
        is_colorable = idx in (0, 1, 3)
        self.lbl_exp.setVisible(is_asm_3d)
        self.sld_explode.setVisible(is_asm_3d)
        for b in self._cam_btns:
            b.setVisible(is_any_3d)
        self.lbl_color.setVisible(is_colorable)
        self.cmb_color.setVisible(is_colorable)
        self.lbl_hint.setVisible(is_any_3d)

    def _on_view_mode_changed(self) -> None:
        self._sync_3d_controls()
        self.redraw()

    def _set_camera(self, elev: float, azim: float) -> None:
        self._elev = elev
        self._azim = azim
        if self._ax3d is not None:
            self._ax3d.view_init(elev=elev, azim=azim)
            self.canvas.draw_idle()
        else:
            self.redraw()

    def update_view(self, project: PHEProject, result: Optional[SimulationResult] = None) -> None:
        self._project = project
        if result is not None:
            self._result = result
        self.redraw()

    def clear_result(self) -> None:
        self._result = None
        self.redraw()

    def _capture_camera(self) -> None:
        if self._ax3d is not None:
            try:
                self._elev = float(self._ax3d.elev)
                self._azim = float(self._ax3d.azim)
            except Exception:
                pass

    def redraw(self) -> None:
        self._capture_camera()
        self._ax3d = None
        self.fig.clear()
        if self._project is None:
            self.canvas.draw_idle()
            return

        p = self._project.plate
        a = self._project.assembly
        ps = self._project.passes
        ch_h = p.hot_channel
        ch_c = p.cold_channel
        mode_tag = f"钎焊式 BPHE ({a.braze_filler})" if a.is_brazed else f"可拆卸垫片式 GPHE ({a.gasket_material})"
        asym_tag = (
            f" | 非对称通道 b={ch_h.b_mm:.2f}/{ch_c.b_mm:.2f} mm, β={ch_h.beta:.0f}°/{ch_c.beta:.0f}°, Dp={ch_h.D_port:.0f}/{ch_c.D_port:.0f} mm"
            if p.asymmetric
            else f" | 对称通道 b={ch_h.b_mm:.2f} mm, β={p.beta:.0f}°, Dp={p.D_port:.0f} mm"
        )
        bundle_L = a.bundle_length_mm(ch_h.b_mm, p.delta, ch_c.b_mm if p.asymmetric else None)
        arr_txt = "并流" if ps.arrangement == "parallel" else "逆流"
        self.lbl_info.setText(
            f"{mode_tag}  |  外形 {p.L_p:.0f}×{p.W_p:.0f}×{bundle_L:.0f} mm  |  "
            f"N={a.n_total} (传热板 {a.n_thermal_plates})  |  流路 {ps.label} ({arr_txt}){asym_tag}"
        )

        idx = self.cmb_view.currentIndex()
        if idx == 1:
            self._draw_plate_2d_and_profile()
        elif idx == 2:
            self._draw_flow_pass_diagram()
        elif idx == 3:
            self._draw_plate_3d_corrugated()
        else:
            self._draw_assembly_3d()
        self.canvas.draw_idle()

    # ------------------------------------------------------------------
    # View 3: True 3D Sinusoidal Chevron Corrugated Single Plate Mesh
    # ------------------------------------------------------------------
    def _draw_plate_3d_corrugated(self) -> None:
        assert self._project is not None
        p = self._project.plate
        a = self._project.assembly
        ps = self._project.passes
        ch_h = p.hot_channel
        ch_c = p.cold_channel
        is_par = ps.arrangement == "parallel"

        ax = self.fig.add_subplot(111, projection="3d")
        self._ax3d = ax
        ax.set_facecolor("#ffffff")
        ax.set_axis_off()

        W, L, edge = p.W_p, p.L_p, p.w_edge
        r_ph, r_pc = 0.5 * ch_h.D_port, 0.5 * ch_c.D_port
        r_max = max(r_ph, r_pc)
        px_l = 0.5 * (W - p.L_h_port) if (0 < p.L_h_port < W - 2 * r_max) else max(edge + r_max + 6.0, W * 0.24)
        px_r = W - px_l
        py_b = 0.5 * (L - p.L_v_port) if (0 < p.L_v_port < L - 2 * r_max) else max(edge + r_max + 6.0, max(ch_h.D_port, ch_c.D_port) * 0.72)
        py_t = L - py_b

        # Dense chevron surface grid (balanced speed & crispness)
        nx, ny = 68, 120
        xs = np.linspace(0.0, W, nx)
        ys = np.linspace(0.0, L, ny)
        X, Y = np.meshgrid(xs, ys)

        # True chevron wave: Z = A * sin(2*pi/pitch_vis * (|x - W/2| * cos(beta) + y * sin(beta)))
        beta_rad = math.radians(max(20.0, min(72.0, ch_h.beta)))
        pitch_vis = max(ch_h.pitch, L / 28.0)
        amp = max(ch_h.b_press * 0.65, L * 0.008)  # subtle visual relief so ridges stand out clearly
        phase = (2.0 * math.pi / pitch_vis) * (np.abs(X - 0.5 * W) * math.cos(beta_rad) + Y * math.sin(beta_rad))
        Z = amp * np.sin(phase)

        # Flatten sealing rim & distribution port zones smoothly
        in_rim = (X < edge + 2.0) | (X > W - edge - 2.0) | (Y < edge + 2.0) | (Y > L - edge - 2.0)
        Z = np.where(in_rim, 0.0, Z)

        # Cut out 4 corner ports as NaN holes
        port_defs = [
            (px_l, py_t, r_ph, "#dc2626", "热进"),
            (px_l, py_b, r_ph, "#f97316", "热出"),
            (px_r, py_t if is_par else py_b, r_pc, "#2563eb", "冷进"),
            (px_r, py_b if is_par else py_t, r_pc, "#06b6d4", "冷出"),
        ]
        for px, py, r_cur, _col, _lbl in port_defs:
            dist2 = (X - px) ** 2 + (Y - py) ** 2
            Z = np.where(dist2 < (r_cur * 1.18) ** 2, 0.0, Z)
            Z = np.where(dist2 < (r_cur * 0.94) ** 2, np.nan, Z)

        # Color shading: metallic stainless steel OR thermal temperature heatmap
        color_mode = self.cmb_color.currentIndex()
        use_thermal = (color_mode > 0) and (self._result is not None) and bool(self._result.segments)
        ls = LightSource(azdeg=315, altdeg=48)
        if use_thermal:
            assert self._result is not None
            temps = np.array([s.T_hot_C if color_mode == 1 else s.T_cold_C for s in self._result.segments], dtype=float)
            # Segments run z=0 (hot inlet, top y=L) -> z=L (hot outlet, bottom y=0)
            y_norm = np.clip(1.0 - Y / max(L, 1.0), 0.0, 1.0)
            t_grid = np.interp(y_norm, np.linspace(0.0, 1.0, len(temps)), temps)
            t_lo, t_hi = float(temps.min()), float(temps.max())
            if abs(t_hi - t_lo) < 0.2:
                t_hi = t_lo + 1.0
            norm = mcolors.Normalize(vmin=t_lo, vmax=t_hi)
            cmap = matplotlib.colormaps["coolwarm"]
            face_rgb = ls.shade_rgb(cmap(norm(t_grid))[..., :3], np.nan_to_num(Z, nan=0.0), blend_mode="soft")
            ax.plot_surface(X, Y, Z, facecolors=face_rgb, rstride=1, cstride=1, linewidth=0, antialiased=True, shade=False)
            sm = cm.ScalarMappable(cmap=cmap, norm=norm)
            sm.set_array([])
            cb = self.fig.colorbar(sm, ax=ax, shrink=0.58, pad=0.03, fraction=0.03)
            cb.set_label("热侧温度 (°C)" if color_mode == 1 else "冷侧温度 (°C)", fontsize=8.5)
        else:
            # Realistic brushed stainless steel metallic lighting
            base_rgb = np.ones((ny, nx, 3), dtype=float)
            base_rgb[..., 0] = 0.78
            base_rgb[..., 1] = 0.82
            base_rgb[..., 2] = 0.86
            # Tint sealing perimeter (copper/gold for Cu-BPHE, dark elastomer for GPHE)
            rim_rgb = (0.78, 0.48, 0.22) if (a.is_brazed and a.braze_filler == "Cu") else (0.20, 0.25, 0.32)
            for ch_i in range(3):
                base_rgb[..., ch_i] = np.where(in_rim, rim_rgb[ch_i], base_rgb[..., ch_i])
            face_rgb = ls.shade_rgb(base_rgb, np.nan_to_num(Z, nan=0.0), vert_exag=2.2, blend_mode="soft")
            ax.plot_surface(X, Y, Z, facecolors=face_rgb, rstride=1, cstride=1, linewidth=0, antialiased=True, shade=False)

        # Draw crisp colored port rings + labels
        th = np.linspace(0.0, 2.0 * math.pi, 36)
        for px, py, r_cur, col, lbl in port_defs:
            ax.plot(px + r_cur * np.cos(th), py + r_cur * np.sin(th), np.full_like(th, amp * 0.4), color=col, linewidth=2.4)
            ax.text(px, py, amp * 3.5, lbl, color=col, fontsize=8.5, fontweight="bold", ha="center", va="center")

        ax.set_xlim(-W * 0.08, W * 1.08)
        ax.set_ylim(-L * 0.06, L * 1.06)
        ax.set_zlim(-amp * 6.0, amp * 6.0)
        ax.set_box_aspect((W, L, max(W * 0.16, amp * 8.0)))
        ax.view_init(elev=self._elev, azim=self._azim)

        rim_txt = f"{a.braze_filler} 钎焊封边" if a.is_brazed else f"{a.gasket_material} 垫片槽"
        self.fig.text(
            0.02, 0.03,
            f"单片 3D 人字波纹曲面  |  {p.name}  |  L×W={L:.0f}×{W:.0f} mm  |  β={ch_h.beta:.0f}°  |  b_press={ch_h.b_press:.2f} mm  |  {rim_txt}",
            fontsize=8.5, color="#334155",
            bbox=dict(boxstyle="round,pad=0.32", fc="#f8fafc", ec="#cbd5e1", alpha=0.92),
        )
        self.fig.subplots_adjust(left=0.01, right=0.98, top=0.98, bottom=0.04)

    # ------------------------------------------------------------------
    # View 1: 2D Engineering Drawing + True-Scale Corrugation Cross-Section
    # ------------------------------------------------------------------
    def _draw_plate_2d_and_profile(self) -> None:
        assert self._project is not None
        p = self._project.plate
        a = self._project.assembly
        ps = self._project.passes
        ch_h = p.hot_channel
        ch_c = p.cold_channel

        gs = self.fig.add_gridspec(1, 2, width_ratios=[1.45, 1.0], wspace=0.22)
        ax = self.fig.add_subplot(gs[0, 0])
        ax_prof = self.fig.add_subplot(gs[0, 1])

        ax.set_facecolor("#ffffff")
        W, L, edge = p.W_p, p.L_p, p.w_edge
        is_par = ps.arrangement == "parallel"

        # Outer plate with chamfered corners
        ax.add_patch(mpatches.FancyBboxPatch(
            (0, 0), W, L, boxstyle="round,pad=0,rounding_size=14",
            facecolor="#e2e8f0", edgecolor="#1e293b", linewidth=1.8, zorder=1,
        ))
        rim_color = "#b45309" if a.is_brazed else "#0f172a"
        rim_ls = "-" if a.is_brazed else "--"
        inner_rect = mpatches.Rectangle(
            (edge, edge), W - 2 * edge, L - 2 * edge,
            facecolor="#f8fafc", edgecolor=rim_color, linewidth=1.5, linestyle=rim_ls, zorder=2,
        )
        ax.add_patch(inner_rect)

        r_ph, r_pc = 0.5 * ch_h.D_port, 0.5 * ch_c.D_port
        r_max = max(r_ph, r_pc)
        if p.L_h_port > 0 and p.L_h_port < W - 2 * r_max:
            px_l = 0.5 * (W - p.L_h_port)
            px_r = 0.5 * (W + p.L_h_port)
        else:
            px_l = max(edge + r_max + 6.0, W * 0.24)
            px_r = W - px_l
        if p.L_v_port > 0 and p.L_v_port < L - 2 * r_max:
            py_b = 0.5 * (L - p.L_v_port)
            py_t = 0.5 * (L + p.L_v_port)
        else:
            py_b = max(edge + r_max + 6.0, max(ch_h.D_port, ch_c.D_port) * 0.72)
            py_t = L - py_b

        y_lo = py_b + r_max + 6.0
        y_hi = py_t - r_max - 6.0
        if y_hi <= y_lo + 20.0:
            y_lo, y_hi = L * 0.20, L * 0.80

        color_mode = self.cmb_color.currentIndex()
        if color_mode > 0 and self._result is not None and self._result.segments:
            temps = [s.T_hot_C if color_mode == 1 else s.T_cold_C for s in self._result.segments]
            arr = np.array(temps, dtype=float)[::-1, None]
            im = ax.imshow(
                arr, extent=[edge, W - edge, y_lo, y_hi],
                aspect="auto", cmap="coolwarm", alpha=0.58, origin="lower", zorder=3,
            )
            cb = self.fig.colorbar(im, ax=ax, fraction=0.045, pad=0.02)
            cb.set_label("热侧温度 (°C)" if color_mode == 1 else "冷侧温度 (°C)", fontsize=8.5)

        half_w = 0.5 * (W - 2 * edge)
        tan_b = math.tan(math.radians(max(15.0, min(75.0, 90.0 - ch_h.beta))))
        dy_tip = half_w * tan_b
        step = max(ch_h.pitch * 2.0, (y_hi - y_lo) / 22.0)
        clip_box = mpatches.Rectangle((edge, y_lo), W - 2 * edge, y_hi - y_lo, transform=ax.transData)
        ys = np.arange(y_lo - dy_tip, y_hi + step, step)
        for y0 in ys:
            ln, = ax.plot([edge, W * 0.5, W - edge], [y0, y0 + dy_tip, y0], color="#475569", linewidth=0.9, alpha=0.72, zorder=4)
            ln.set_clip_path(clip_box)

        y_mid = 0.5 * (y_lo + y_hi)
        r_arc = min(half_w * 0.42, (y_hi - y_lo) * 0.14)
        ax.plot([W * 0.5, W * 0.5], [y_mid - r_arc * 1.1, y_mid + r_arc * 1.1], color="#0f766e", linewidth=1.0, linestyle="-.", zorder=5)
        ax.add_patch(mpatches.Arc(
            (W * 0.5, y_mid), 2 * r_arc, 2 * r_arc,
            angle=0.0, theta1=90.0 - ch_h.beta, theta2=90.0,
            color="#0f766e", linewidth=1.6, zorder=6,
        ))
        ax.text(
            W * 0.5 + r_arc * 0.55, y_mid + r_arc * 0.95, f"β={ch_h.beta:.0f}°",
            fontsize=8, fontweight="bold", color="#0f766e", ha="left", va="bottom",
            bbox=dict(boxstyle="round,pad=0.15", fc="#ffffff", ec="none", alpha=0.8), zorder=7,
        )

        for y_dist in (y_lo, y_hi):
            ax.plot([edge, W - edge], [y_dist, y_dist], color="#94a3b8", linewidth=0.8, linestyle=":", zorder=4)

        ax.annotate("", xy=(px_l, y_lo + 12), xytext=(px_l, y_hi - 12),
                    arrowprops=dict(arrowstyle="->", color="#dc2626", lw=2.0, alpha=0.75), zorder=5)
        if is_par:
            ax.annotate("", xy=(px_r, y_lo + 12), xytext=(px_r, y_hi - 12),
                        arrowprops=dict(arrowstyle="->", color="#2563eb", lw=2.0, alpha=0.75), zorder=5)
        else:
            ax.annotate("", xy=(px_r, y_hi - 12), xytext=(px_r, y_lo + 12),
                        arrowprops=dict(arrowstyle="->", color="#2563eb", lw=2.0, alpha=0.75), zorder=5)

        ports = [
            (px_l, py_t, r_ph, "#dc2626", "热进"),
            (px_l, py_b, r_ph, "#f97316", "热出"),
            (px_r, py_t if is_par else py_b, r_pc, "#2563eb", "冷进"),
            (px_r, py_b if is_par else py_t, r_pc, "#06b6d4", "冷出"),
        ]
        for x, y, r_cur, col, txt in ports:
            ax.add_patch(mpatches.Circle((x, y), r_cur, facecolor="#ffffff", edgecolor=col, linewidth=2.3, zorder=6))
            ax.text(x, y, txt, ha="center", va="center", fontsize=8, fontweight="bold", color=col, zorder=7)

        ax.annotate("", xy=(W, -L * 0.045), xytext=(0, -L * 0.045),
                    arrowprops=dict(arrowstyle="<->", color="#334155", lw=1.0))
        ax.text(W * 0.5, -L * 0.075, f"W_p = {W:.0f} mm", ha="center", va="top", fontsize=8.5, color="#334155")

        ax.annotate("", xy=(-W * 0.09, L), xytext=(-W * 0.09, 0),
                    arrowprops=dict(arrowstyle="<->", color="#334155", lw=1.0))
        ax.text(-W * 0.14, L * 0.5, f"L_p = {L:.0f} mm", ha="right", va="center", rotation=90, fontsize=8.5, color="#334155")

        ax.set_xlim(-W * 0.24, W * 1.10)
        ax.set_ylim(-L * 0.12, L * 1.05)
        ax.set_aspect("equal", adjustable="box")
        ax.axis("off")
        rim_lbl = "钎焊密封边" if a.is_brazed else f"{a.gasket_material} 垫片槽"
        ax.set_title(f"单片 2D 工程图 ({rim_lbl})", fontsize=10.5, fontweight="bold", color="#0f172a")

        ax_prof.set_facecolor("#f8fafc")
        pitch_show = max(ch_h.pitch, ch_c.pitch)
        xs = np.linspace(0.0, 2.5 * pitch_show, 300)
        d = p.delta

        amp_h = 0.5 * ch_h.b_press
        amp_c = 0.5 * ch_c.b_press
        y0_mid = amp_h * np.sin(2.0 * np.pi * xs / max(ch_h.pitch, 0.5))
        y1_center = ch_h.b_mm + d
        y1_mid = y1_center - amp_h * np.sin(2.0 * np.pi * xs / max(ch_h.pitch, 0.5))
        y2_center = y1_center + ch_c.b_mm + d
        y2_mid = y2_center + amp_c * np.sin(2.0 * np.pi * xs / max(ch_c.pitch, 0.5))

        ax_prof.fill_between(xs, y0_mid + 0.5 * d, y1_mid - 0.5 * d, color="#fecaca", alpha=0.55, label=f"热侧通道 (b_h={ch_h.b_mm:.2f} mm, β={ch_h.beta:.0f}°)")
        ax_prof.fill_between(xs, y1_mid + 0.5 * d, y2_mid - 0.5 * d, color="#bfdbfe", alpha=0.60, label=f"冷侧通道 (b_c={ch_c.b_mm:.2f} mm, β={ch_c.beta:.0f}°)")

        for ym in (y0_mid, y1_mid, y2_mid):
            ax_prof.fill_between(xs, ym - 0.5 * d, ym + 0.5 * d, color="#475569", edgecolor="#0f172a", linewidth=0.7)

        ax_prof.annotate("", xy=(ch_h.pitch, y0_mid.min() - 0.8), xytext=(0.0, y0_mid.min() - 0.8),
                         arrowprops=dict(arrowstyle="<->", color="#0f766e", lw=1.2))
        ax_prof.text(0.5 * ch_h.pitch, y0_mid.min() - 1.15, f"pitch={ch_h.pitch:.1f} mm", ha="center", va="top", fontsize=8.5, color="#0f766e", fontweight="bold")

        ax_prof.text(xs[-1] * 0.5, 0.5 * y1_center, f"热侧通道  De_h={ch_h.De_mm:.2f} mm", ha="center", va="center", fontsize=8.5, fontweight="bold", color="#991b1b")
        ax_prof.text(xs[-1] * 0.5, 0.5 * (y1_center + y2_center), f"冷侧通道  De_c={ch_c.De_mm:.2f} mm", ha="center", va="center", fontsize=8.5, fontweight="bold", color="#1e40af")

        ax_prof.set_xlim(0, xs[-1])
        ax_prof.set_ylim(y0_mid.min() - 2.2, y2_mid.max() + 1.6)
        ax_prof.set_xlabel("沿波纹垂直方向距离 (mm)")
        ax_prof.set_ylabel("法向高度 (mm)")
        ax_prof.spines["top"].set_visible(False)
        ax_prof.spines["right"].set_visible(False)
        ax_prof.grid(True, color="#e2e8f0", linewidth=0.7)
        ax_prof.legend(loc="upper right", fontsize=8, framealpha=0.92)
        prof_title = (
            f"非对称波纹截面放大 (A_h/A_c={p.channel_area_ratio:.2f}, δ={d:.2f} mm)"
            if p.asymmetric
            else f"对称波纹截面放大 (Φ={p.Phi:.3f}, δ={d:.2f} mm)"
        )
        ax_prof.set_title(prof_title, fontsize=10, fontweight="bold", color="#0f172a")
        self.fig.subplots_adjust(left=0.04, right=0.97, top=0.91, bottom=0.10, wspace=0.22)

    # ------------------------------------------------------------------
    # View 0: Studio CAD Explodable 3D Assembly (axis-free metallic studio look)
    # ------------------------------------------------------------------
    def _draw_assembly_3d(self) -> None:
        assert self._project is not None
        p = self._project.plate
        a = self._project.assembly
        ps = self._project.passes
        ch_h = p.hot_channel
        ch_c = p.cold_channel
        is_par = ps.arrangement == "parallel"

        ax = self.fig.add_subplot(111, projection="3d")
        self._ax3d = ax
        ax.set_facecolor("#ffffff")
        ax.set_axis_off()

        W, L = p.W_p, p.L_p
        pitch = a.plate_pitch_mm(ch_h.b_mm, p.delta, ch_c.b_mm if p.asymmetric else None)
        pack_d = a.n_thermal_plates * pitch
        t_front = a.t_cover_mm if a.is_brazed else a.t_frame_fixed_mm
        t_back = a.t_cover_mm if a.is_brazed else a.t_frame_movable_mm
        explode_frac = self.sld_explode.value() / 100.0
        extra_gap = explode_frac * max(L * 0.55, pack_d * 1.35)
        pack_d_vis = pack_d + extra_gap
        total_d = t_front + pack_d_vis + t_back

        color_mode = self.cmb_color.currentIndex()
        use_thermal = (color_mode > 0) and (self._result is not None) and bool(self._result.segments)
        cmap = matplotlib.colormaps["coolwarm"]
        norm = None
        temps_seg: list[float] = []
        if use_thermal:
            assert self._result is not None
            temps_seg = [s.T_hot_C if color_mode == 1 else s.T_cold_C for s in self._result.segments]
            t_lo, t_hi = min(temps_seg), max(temps_seg)
            if abs(t_hi - t_lo) < 0.2:
                t_hi = t_lo + 1.0
            norm = mcolors.Normalize(vmin=t_lo, vmax=t_hi)

        # Studio metallic dark-slate end covers / GPHE frame plates
        if a.is_brazed:
            fc = Poly3DCollection(_box_faces(0, W, 0, t_front, 0, L), facecolors="#475569", edgecolors="#1e293b", alpha=0.98, linewidths=0.7)
            bc = Poly3DCollection(_box_faces(0, W, t_front + pack_d_vis, total_d, 0, L), facecolors="#334155", edgecolors="#0f172a", alpha=0.98, linewidths=0.7)
            ax.add_collection3d(fc)
            ax.add_collection3d(bc)
            # Subtle center reinforcement rib on brazed end cover
            rib = Poly3DCollection(
                _box_faces(W * 0.08, W * 0.92, -1.8, 0.0, L * 0.485, L * 0.515),
                facecolors="#334155", edgecolors="#1e293b", alpha=0.95, linewidths=0.4,
            )
            ax.add_collection3d(rib)
        else:
            pad_w, pad_l = W * 0.14, L * 0.08
            fc = Poly3DCollection(_box_faces(-pad_w, W + pad_w, 0, t_front, -pad_l, L + pad_l), facecolors="#334155", edgecolors="#0f172a", alpha=0.96, linewidths=0.8)
            bc = Poly3DCollection(_box_faces(-pad_w, W + pad_w, t_front + pack_d_vis, total_d, -pad_l, L + pad_l), facecolors="#1e293b", edgecolors="#0f172a", alpha=0.96, linewidths=0.8)
            ax.add_collection3d(fc)
            ax.add_collection3d(bc)
            # Clamping tie-bolts + upper & lower carrying bars
            bolt_ext = max(32.0, total_d * 0.12)
            for bx in (-pad_w * 0.65, W + pad_w * 0.65):
                for bz in (L * 0.18, L * 0.82):
                    ax.plot([bx, bx], [-bolt_ext * 0.25, total_d + bolt_ext], [bz, bz], color="#64748b", linewidth=3.4)
            ax.plot([W * 0.5, W * 0.5], [0, total_d + bolt_ext * 0.85], [L + pad_l * 0.72, L + pad_l * 0.72], color="#1e293b", linewidth=4.8)
            ax.plot([W * 0.5, W * 0.5], [0, total_d + bolt_ext * 0.85], [-pad_l * 0.72, -pad_l * 0.72], color="#334155", linewidth=4.2)

        # Corrugated Plate Pack (compact or exploded)
        braze_tint = "#b45309" if (a.is_brazed and a.braze_filler == "Cu") else "#475569"
        if explode_frac < 0.03:
            if use_thermal and norm is not None:
                n_bands = 18
                zs = np.linspace(1.5, L - 1.5, n_bands + 1)
                idx_map = np.linspace(len(temps_seg) - 1, 0, n_bands).astype(int)
                for b_i in range(n_bands):
                    col_rgb = cmap(norm(temps_seg[idx_map[b_i]]))
                    band = Poly3DCollection(
                        _box_faces(1.5, W - 1.5, t_front, t_front + pack_d_vis, zs[b_i], zs[b_i + 1]),
                        facecolors=col_rgb, edgecolors=col_rgb, alpha=0.94, linewidths=0.1,
                    )
                    ax.add_collection3d(band)
            else:
                pack = Poly3DCollection(
                    _box_faces(1.5, W - 1.5, t_front, t_front + pack_d_vis, 1.5, L - 1.5),
                    facecolors="#cbd5e1", edgecolors="#64748b", alpha=0.95, linewidths=0.5,
                )
                ax.add_collection3d(pack)
                # Fine metallic corrugated side ribs + plate seam stack lines
                n_seams = min(36, max(12, a.n_thermal_plates // 2))
                if p.asymmetric:
                    r_h = ch_h.b_mm / max(ch_h.b_mm + ch_c.b_mm, 0.1)
                    pair_d = pack_d_vis / max(n_seams // 2, 1)
                    y_cur = t_front
                    for k in range(n_seams):
                        col_s = "#dc2626" if k % 2 == 0 else "#2563eb"
                        ax.plot([1.2, W - 1.2, W - 1.2, 1.2, 1.2], [y_cur] * 5, [1.2, 1.2, L - 1.2, L - 1.2, 1.2],
                                color=col_s, linewidth=0.55, alpha=0.72)
                        y_cur += pair_d * (r_h if k % 2 == 0 else (1.0 - r_h))
                        if y_cur > t_front + pack_d_vis:
                            break
                else:
                    for y_s in np.linspace(t_front + 1.0, t_front + pack_d_vis - 1.0, n_seams):
                        ax.plot([1.2, W - 1.2, W - 1.2, 1.2, 1.2], [y_s] * 5, [1.2, 1.2, L - 1.2, L - 1.2, 1.2],
                                color=braze_tint, linewidth=0.52, alpha=0.65)
                # Subtle chevron hatching along exposed side walls to give true corrugated pack realism
                z_ribs = np.linspace(L * 0.08, L * 0.92, 16)
                for zr in z_ribs:
                    ax.plot([1.2, 1.2], [t_front, t_front + pack_d_vis], [zr, zr + L * 0.025], color="#64748b", linewidth=0.45, alpha=0.55)
                    ax.plot([W - 1.2, W - 1.2], [t_front, t_front + pack_d_vis], [zr, zr + L * 0.025], color="#64748b", linewidth=0.45, alpha=0.55)
        else:
            n_show = min(11, max(5, a.n_thermal_plates // 5))
            ys_p = np.linspace(t_front + pack_d_vis * 0.06, t_front + pack_d_vis * 0.94, n_show)
            t_slice = max(2.5, pack_d_vis / (n_show * 4.5))
            for k, y_p in enumerate(ys_p):
                if use_thermal and norm is not None:
                    zs = np.linspace(2.0, L - 2.0, 7)
                    idx_map = np.linspace(len(temps_seg) - 1, 0, 6).astype(int)
                    for b_i in range(6):
                        col_rgb = cmap(norm(temps_seg[idx_map[b_i]]))
                        sl = Poly3DCollection(
                            _box_faces(2.0, W - 2.0, y_p - 0.5 * t_slice, y_p + 0.5 * t_slice, zs[b_i], zs[b_i + 1]),
                            facecolors=col_rgb, edgecolors="#475569", alpha=0.92, linewidths=0.25,
                        )
                        ax.add_collection3d(sl)
                else:
                    fcol = "#fecaca" if k % 2 == 0 else "#bfdbfe"
                    ecol = "#dc2626" if k % 2 == 0 else "#2563eb"
                    sl = Poly3DCollection(
                        _box_faces(2.0, W - 2.0, y_p - 0.5 * t_slice, y_p + 0.5 * t_slice, 2.0, L - 2.0),
                        facecolors=fcol, edgecolors=ecol, alpha=0.88, linewidths=0.65,
                    )
                    ax.add_collection3d(sl)

        if use_thermal and norm is not None:
            sm = cm.ScalarMappable(cmap=cmap, norm=norm)
            sm.set_array([])
            cb = self.fig.colorbar(sm, ax=ax, shrink=0.58, pad=0.03, fraction=0.032)
            cb.set_label("热侧温度 (°C)" if color_mode == 1 else "冷侧温度 (°C)", fontsize=8.5)

        # 4 Realistic Flanged Cylindrical Stub Nozzles (outer barrel + weld collar + dark inner bore)
        r_nh, r_nc = 0.5 * ch_h.D_port, 0.5 * ch_c.D_port
        noz_len = max(36.0, max(ch_h.D_port, ch_c.D_port) * 0.90)
        px_l, px_r = W * 0.25, W * 0.75
        pz_b = max(max(r_nh, r_nc) + 10.0, L * 0.13)
        pz_t = L - pz_b
        is_z = ps.nozzle_layout == "Z"
        nozzles = [
            (px_l, pz_t, r_nh, -noz_len, 0.0, "#dc2626", "热进"),
            (px_l, pz_b, r_nh, total_d if is_z else -noz_len, total_d + noz_len if is_z else 0.0, "#ef4444", "热出"),
            (px_r, pz_t if is_par else pz_b, r_nc, -noz_len, 0.0, "#2563eb", "冷进"),
            (px_r, pz_b if is_par else pz_t, r_nc, total_d if is_z else -noz_len, total_d + noz_len if is_z else 0.0, "#3b82f6", "冷出"),
        ]
        theta = np.linspace(0, 2 * np.pi, 24)
        for nx, nz, r_cur, y0, y1, col, lbl in nozzles:
            yy = np.array([[y0, y1]] * len(theta))
            xx = nx + r_cur * np.cos(theta)[:, None] * np.ones((1, 2))
            zz = nz + r_cur * np.sin(theta)[:, None] * np.ones((1, 2))
            ax.plot_surface(xx, yy, zz, color=col, alpha=0.96, shade=True, linewidth=0)
            # Outer lip ring + dark inner bore cap for authentic CAD look
            y_tip = y0 if y0 < 0 else y1
            ax.plot(nx + r_cur * np.cos(theta), np.full_like(theta, y_tip), nz + r_cur * np.sin(theta), color="#0f172a", linewidth=0.9, alpha=0.65)
            bore_poly = [[(nx + r_cur * 0.78 * math.cos(t), y_tip, nz + r_cur * 0.78 * math.sin(t)) for t in theta]]
            ax.add_collection3d(Poly3DCollection(bore_poly, facecolors="#0f172a", edgecolors="none", alpha=0.82))
            y_lbl = y0 - 20.0 if y0 < 0 else y1 + 20.0
            ax.text(nx, y_lbl, nz, lbl, color=col, fontsize=8.5, fontweight="bold", ha="center", va="center")

        x_lo, x_hi = -W * 0.22, W * 1.22
        y_lo, y_hi = -noz_len * 1.5, total_d + (noz_len * 1.5 if is_z else max(noz_len * 0.5, 40.0))
        z_lo, z_hi = -L * 0.08, L * 1.08
        ax.set_xlim(x_lo, x_hi)
        ax.set_ylim(y_lo, y_hi)
        ax.set_zlim(z_lo, z_hi)
        ax.set_box_aspect((x_hi - x_lo, max(y_hi - y_lo, (x_hi - x_lo) * 0.55), z_hi - z_lo))
        ax.view_init(elev=self._elev, azim=self._azim)

        title = "钎焊板式换热器 (BPHE)" if a.is_brazed else "可拆卸垫片式板换 (GPHE)"
        if p.asymmetric:
            title += " · 非对称宽窄通道"
        if explode_frac >= 0.03:
            title += f"（已展开 {int(explode_frac * 100)}%）"
        self.fig.text(
            0.02, 0.03,
            f"{title}  |  L={L:.0f} × W={W:.0f} × D={total_d:.0f} mm  |  N={a.n_total} ({ps.label}, {ps.nozzle_layout}型接管)",
            fontsize=8.5, color="#334155",
            bbox=dict(boxstyle="round,pad=0.32", fc="#f8fafc", ec="#cbd5e1", alpha=0.92),
        )
        self.fig.subplots_adjust(left=0.01, right=0.98, top=0.98, bottom=0.04)

    # ------------------------------------------------------------------
    # View 2: Authentic PHE Alternating-Channel Multi-Pass Flow Topology
    # ------------------------------------------------------------------
    def _draw_flow_pass_diagram(self) -> None:
        assert self._project is not None
        a = self._project.assembly
        ps = self._project.passes
        ax = self.fig.add_subplot(111)
        ax.set_facecolor("#ffffff")

        n_ph = min(ps.n_pass_hot, max(1, a.n_channels_hot))
        n_pc = min(ps.n_pass_cold, max(1, a.n_channels_cold))
        ch_h = ps.channels_per_pass(a.n_channels_hot, n_ph)
        ch_c = ps.channels_per_pass(a.n_channels_cold, n_pc)
        is_par = ps.arrangement == "parallel"
        is_z = ps.nozzle_layout == "Z"

        # Build representative visual alternating channel sequence (H, C, H, C, ...)
        # Ensure each hot/cold pass has enough visual channels to show flow direction clearly
        n_groups = max(n_ph, n_pc)
        pairs_per_group = 3 if n_groups <= 2 else (2 if n_groups <= 4 else 1)
        n_pairs = n_groups * pairs_per_group
        total_vis_ch = n_pairs * 2  # H, C alternating

        # Layout coordinates
        x_frame_l = 1.65
        x_frame_r = 10.35
        frame_w = 0.28
        x_stack_l = x_frame_l + frame_w
        x_stack_r = x_frame_r - frame_w
        stack_w = x_stack_r - x_stack_l
        dx = stack_w / total_vis_ch

        y_bot = 2.05
        y_top = 6.55
        plate_h = y_top - y_bot

        # Left fixed cover & right back/movable cover
        cover_fc = "#475569" if a.is_brazed else "#334155"
        ax.add_patch(mpatches.FancyBboxPatch(
            (x_frame_l, y_bot - 0.35), frame_w, plate_h + 0.70,
            boxstyle="round,pad=0.02,rounding_size=0.06",
            facecolor=cover_fc, edgecolor="#0f172a", linewidth=1.4, zorder=4,
        ))
        ax.add_patch(mpatches.FancyBboxPatch(
            (x_stack_r, y_bot - 0.35), frame_w, plate_h + 0.70,
            boxstyle="round,pad=0.02,rounding_size=0.06",
            facecolor=cover_fc, edgecolor="#0f172a", linewidth=1.4, zorder=4,
        ))
        ax.text(x_frame_l + frame_w * 0.5, y_bot - 0.65, "前端固定板\n(接管侧)", ha="center", va="top", fontsize=7.8, color="#475569", fontweight="bold")
        ax.text(x_stack_r + frame_w * 0.5, y_bot - 0.65, "后端压紧板", ha="center", va="top", fontsize=7.8, color="#475569", fontweight="bold")

        # Draw alternating vertical channels & corrugated thermal plates
        # Hot pass index & Cold pass index for each channel index
        hot_pass_bounds: dict[int, list[float]] = {i: [1e9, -1e9] for i in range(n_ph)}
        cold_pass_bounds: dict[int, list[float]] = {j: [1e9, -1e9] for j in range(n_pc)}

        hot_ch_idx = 0
        cold_ch_idx = 0
        for c in range(total_vis_ch):
            x0 = x_stack_l + c * dx
            xc = x0 + dx * 0.5
            is_hot = (c % 2 == 0)

            if is_hot:
                p_idx = min(n_ph - 1, int(hot_ch_idx * n_ph / max(1, n_pairs)))
                hot_ch_idx += 1
                hot_pass_bounds[p_idx][0] = min(hot_pass_bounds[p_idx][0], x0)
                hot_pass_bounds[p_idx][1] = max(hot_pass_bounds[p_idx][1], x0 + dx)
                dir_down = (p_idx % 2 == 0)
                fc, ac = "#fee2e2", "#dc2626"
                lbl = f"H{p_idx + 1}"
            else:
                # For counter-flow, cold enters at the far end (or flows upward against hot pass 1)
                c_pos = min(n_pc - 1, int(cold_ch_idx * n_pc / max(1, n_pairs)))
                p_idx = c_pos if is_par else (n_pc - 1 - c_pos)
                cold_ch_idx += 1
                cold_pass_bounds[p_idx][0] = min(cold_pass_bounds[p_idx][0], x0)
                cold_pass_bounds[p_idx][1] = max(cold_pass_bounds[p_idx][1], x0 + dx)
                dir_down = (p_idx % 2 == 0) if is_par else (p_idx % 2 == 1)
                fc, ac = "#dbeafe", "#2563eb"
                lbl = f"C{p_idx + 1}"

            # Channel fill
            ax.add_patch(mpatches.Rectangle(
                (x0 + 0.02, y_bot), dx - 0.04, plate_h,
                facecolor=fc, edgecolor="none", alpha=0.88, zorder=1,
            ))

            # Vertical flow arrow inside channel
            y_s, y_e = (y_top - 0.42, y_bot + 0.42) if dir_down else (y_bot + 0.42, y_top - 0.42)
            ax.annotate(
                "", xy=(xc, y_e), xytext=(xc, y_s),
                arrowprops=dict(arrowstyle="-|>", color=ac, lw=1.7, mutation_scale=11),
                zorder=3,
            )
            ax.text(
                xc, 0.5 * (y_bot + y_top), lbl,
                ha="center", va="center", fontsize=7.6, fontweight="bold", color=ac,
                bbox=dict(boxstyle="round,pad=0.14", fc="#ffffff", ec=ac, lw=0.7, alpha=0.92),
                zorder=4,
            )

        # Draw vertical corrugated thermal plates between channels
        for k in range(1, total_vis_ch):
            xp = x_stack_l + k * dx
            ys_w = np.linspace(y_bot + 0.08, y_top - 0.08, 36)
            xs_w = xp + 0.022 * np.sin(np.linspace(0, 14 * np.pi, 36))
            ax.plot(xs_w, ys_w, color="#475569", linewidth=1.25, zorder=2)

        # --- Top & Bottom Horizontal Manifold Headers (Hot: outer y, Cold: inner y) ---
        y_h_top, y_h_bot = y_top + 0.20, y_bot - 0.20
        y_c_top, y_c_bot = y_top - 0.16, y_bot + 0.16

        ax.plot([x_stack_l, x_stack_r], [y_h_top, y_h_top], color="#dc2626", lw=2.6, alpha=0.75, zorder=3)
        ax.plot([x_stack_l, x_stack_r], [y_h_bot, y_h_bot], color="#dc2626", lw=2.6, alpha=0.75, zorder=3)
        ax.plot([x_stack_l, x_stack_r], [y_c_top, y_c_top], color="#2563eb", lw=2.2, ls="--", alpha=0.75, zorder=3)
        ax.plot([x_stack_l, x_stack_r], [y_c_bot, y_c_bot], color="#2563eb", lw=2.2, ls="--", alpha=0.75, zorder=3)

        # Draw pass-turnaround blind plates (盲板/换向隔板) on multi-pass manifolds
        for i in range(n_ph - 1):
            xb = 0.5 * (hot_pass_bounds[i][1] + hot_pass_bounds[i + 1][0])
            y_blind = y_h_top if (i % 2 == 0) else y_h_bot
            ax.plot([xb, xb], [y_blind - 0.18, y_blind + 0.18], color="#991b1b", lw=4.2, zorder=6)
            ax.plot([xb, xb], [y_bot, y_top], color="#991b1b", lw=1.1, ls=":", alpha=0.55, zorder=2)
            ax.text(xb, y_blind + (0.24 if i % 2 == 0 else -0.26), "换向盲板", ha="center",
                    va="bottom" if i % 2 == 0 else "top", fontsize=7.3, fontweight="bold", color="#991b1b")
        for j in range(n_pc - 1):
            b0, b1 = sorted([cold_pass_bounds[j], cold_pass_bounds[j + 1]], key=lambda t: t[0])
            xb = 0.5 * (b0[1] + b1[0])
            y_blind = y_c_top if ((j % 2 == 0) == is_par) else y_c_bot
            ax.plot([xb, xb], [y_blind - 0.15, y_blind + 0.15], color="#1e3a8a", lw=4.2, zorder=6)

        # --- Pass Brackets & Labels (Top: Hot passes, Bottom: Cold passes) ---
        for i in range(n_ph):
            xl, xr = hot_pass_bounds[i]
            xm = 0.5 * (xl + xr)
            arr = "↓" if i % 2 == 0 else "↑"
            ax.plot([xl + 0.08, xr - 0.08], [y_top + 0.68, y_top + 0.68], color="#dc2626", lw=1.5)
            ax.text(xm, y_top + 0.80, f"热第 {i+1} 程 {arr} ({ch_h[i]} 道)", ha="center", va="bottom",
                    fontsize=8.6, fontweight="bold", color="#991b1b")

        for j in range(n_pc):
            xl, xr = cold_pass_bounds[j]
            xm = 0.5 * (xl + xr)
            arr = ("↓" if j % 2 == 0 else "↑") if is_par else ("↑" if j % 2 == 0 else "↓")
            ax.plot([xl + 0.08, xr - 0.08], [y_bot - 0.56, y_bot - 0.56], color="#2563eb", lw=1.5)
            ax.text(xm, y_bot - 0.70, f"冷第 {j+1} 程 {arr} ({ch_c[j]} 道)", ha="center", va="top",
                    fontsize=8.6, fontweight="bold", color="#1e40af")

        # --- External Nozzle Ports (Physically consistent with pass count & turnaround blinds) ---
        # Hot inlet: top-left fixed cover
        ax.text(0.62, y_h_top, "热进 H1", ha="center", va="center", fontsize=8.4, fontweight="bold", color="#fff",
                bbox=dict(boxstyle="round,pad=0.28", fc="#dc2626", ec="#991b1b", lw=1.0), zorder=6)
        ax.annotate("", xy=(x_frame_l, y_h_top), xytext=(1.16, y_h_top),
                    arrowprops=dict(arrowstyle="-|>", color="#dc2626", lw=2.3, mutation_scale=13), zorder=6)

        # Hot outlet: even passes exit top-right (past top blind); odd passes exit bottom (left for U, right for Z or n_ph>=3)
        h_out_y = y_h_bot if (n_ph % 2 == 1) else y_h_top
        h_out_right = (n_ph % 2 == 0) or is_z or (n_ph >= 3)
        if h_out_right:
            ax.text(11.38, h_out_y, "热出 H2", ha="center", va="center", fontsize=8.4, fontweight="bold", color="#fff",
                    bbox=dict(boxstyle="round,pad=0.28", fc="#ea580c", ec="#9a3412", lw=1.0), zorder=6)
            ax.annotate("", xy=(10.84, h_out_y), xytext=(x_frame_r, h_out_y),
                        arrowprops=dict(arrowstyle="-|>", color="#ea580c", lw=2.3, mutation_scale=13), zorder=6)
        else:
            ax.text(0.62, h_out_y, "热出 H2", ha="center", va="center", fontsize=8.4, fontweight="bold", color="#fff",
                    bbox=dict(boxstyle="round,pad=0.28", fc="#ea580c", ec="#9a3412", lw=1.0), zorder=6)
            ax.annotate("", xy=(1.16, h_out_y), xytext=(x_frame_l, h_out_y),
                        arrowprops=dict(arrowstyle="-|>", color="#ea580c", lw=2.3, mutation_scale=13), zorder=6)

        # Cold inlet & outlet (offset slightly if colliding with hot outlet on right)
        c_in_y = y_c_top if is_par else y_c_bot
        c_out_y = (y_c_bot if n_pc % 2 == 1 else y_c_top) if is_par else (y_c_top if n_pc % 2 == 1 else y_c_bot)
        if h_out_right and abs(c_out_y - h_out_y) < 0.45:
            c_out_y = y_c_top - 0.34 if c_out_y > 4.0 else y_c_bot + 0.34
        if is_z:
            # Z-type: cold enters right back cover, exits left fixed cover (for odd pass)
            ax.text(11.38, c_in_y, "冷进 C1", ha="center", va="center", fontsize=8.4, fontweight="bold", color="#fff",
                    bbox=dict(boxstyle="round,pad=0.28", fc="#2563eb", ec="#1e40af", lw=1.0), zorder=6)
            ax.annotate("", xy=(x_frame_r, c_in_y), xytext=(10.84, c_in_y),
                        arrowprops=dict(arrowstyle="-|>", color="#2563eb", lw=2.3, mutation_scale=13), zorder=6)
            c_out_x_lbl, c_out_arr_xy, c_out_arr_txt = (0.62, (1.16, c_out_y), (x_frame_l, c_out_y)) if (n_pc % 2 == 1) else (11.38, (10.84, c_out_y), (x_frame_r, c_out_y))
            ax.text(c_out_x_lbl, c_out_y, "冷出 C2", ha="center", va="center", fontsize=8.4, fontweight="bold", color="#fff",
                    bbox=dict(boxstyle="round,pad=0.28", fc="#0284c7", ec="#075985", lw=1.0), zorder=6)
            ax.annotate("", xy=c_out_arr_xy, xytext=c_out_arr_txt,
                        arrowprops=dict(arrowstyle="-|>", color="#0284c7", lw=2.3, mutation_scale=13), zorder=6)
        else:
            # U-type: all 4 nozzles on fixed front frame (drawn right-side for C1/C2 clarity if needed -> place C1/C2 on right cover ONLY as schematic, OR clearly on front cover; here draw C1/C2 on right side with U-manifold note or left with offset)
            # Standard engineering PHE U-diagram shows H ports on left, C ports on right (front-view side projection) with U-type same-side callout
            ax.text(11.38, c_in_y, "冷进 C1", ha="center", va="center", fontsize=8.4, fontweight="bold", color="#fff",
                    bbox=dict(boxstyle="round,pad=0.28", fc="#2563eb", ec="#1e40af", lw=1.0), zorder=6)
            ax.annotate("", xy=(x_frame_r, c_in_y), xytext=(10.84, c_in_y),
                        arrowprops=dict(arrowstyle="-|>", color="#2563eb", lw=2.3, mutation_scale=13), zorder=6)
            ax.text(11.38, c_out_y, "冷出 C2", ha="center", va="center", fontsize=8.4, fontweight="bold", color="#fff",
                    bbox=dict(boxstyle="round,pad=0.28", fc="#0284c7", ec="#075985", lw=1.0), zorder=6)
            ax.annotate("", xy=(10.84, c_out_y), xytext=(x_frame_r, c_out_y),
                        arrowprops=dict(arrowstyle="-|>", color="#0284c7", lw=2.3, mutation_scale=13), zorder=6)

        # Top & Bottom Telemetry Summary Bars
        x_mid = 0.5 * (x_frame_l + x_frame_r)
        if self._result is not None:
            r = self._result
            ax.text(
                x_mid, 8.38,
                f"热侧：{r.T_hot_in_C:.1f}°C → {r.T_hot_out_C:.1f}°C  |  水力ΔP = {r.dp_hot.hydraulic_kPa:.2f} kPa  |  角孔流速 {r.v_port_hot:.2f} m/s  |  Q = {r.Q_total_kW:.2f} kW",
                ha="center", va="center", fontsize=9.2, fontweight="bold", color="#dc2626",
            )
            ax.text(
                x_mid, 0.52,
                f"冷侧：{r.T_cold_in_C:.1f}°C → {r.T_cold_out_C:.1f}°C  |  水力ΔP = {r.dp_cold.hydraulic_kPa:.2f} kPa  |  逆流区 {r.counterflow_area_pct:.0f}%  |  F_mp = {r.F_multipass:.3f}  |  端板因子 {r.end_plate_factor:.3f}",
                ha="center", va="center", fontsize=9.1, fontweight="bold", color="#2563eb",
            )
        else:
            ax.text(x_mid, 8.38, "注：波浪竖线表示传热板片，红/蓝流道交替相邻换热；运行计算后显示温度、压降与逆流区占比。",
                    ha="center", va="center", fontsize=8.8, color="#64748b")

        ax.set_xlim(0.0, 12.0)
        ax.set_ylim(0.1, 9.0)
        ax.axis("off")
        arr_lbl = "并流 (Parallel)" if is_par else "逆流 (Counter-flow)"
        noz_lbl = "Z型异侧接管" if is_z else "U型同侧接管(侧视展开)"
        ax.set_title(
            f"板片流道交替拓扑图 — {ps.label} | {arr_lbl} | {noz_lbl} | 总板片 N={a.n_total} (热 {a.n_channels_hot} / 冷 {a.n_channels_cold} 道)",
            fontsize=10.8, fontweight="bold", color="#0f172a", pad=6,
        )
        self.fig.tight_layout()
