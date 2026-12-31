"""In-app Open Literature, Correlations, Handbooks & Live Experimental Validation (MAPE/Bias) dialog."""

from __future__ import annotations

from typing import Optional

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..correlations.references import LITERATURE_CATALOG
from ..correlations.validation import (
    CorrelationValidationStats,
    export_validation_report_csv,
    load_custom_benchmark_csv,
    run_experimental_validation,
)
from ..properties.backend import PropertyEngine


class LiteratureDialog(QDialog):
    """Browse built-in PHE literature & inspect live experimental MAPE/Bias parity validation."""

    def __init__(self, parent: Optional[QWidget] = None, engine: Optional[PropertyEngine] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("OpenPHE — 权威公开文献库与实验数据精度验证 (MAPE / Bias)")
        self.resize(1160, 680)
        self._engine = engine or PropertyEngine("auto")
        self._filtered: list[dict[str, str]] = []
        self._all_stats: list[CorrelationValidationStats] = []
        self._filtered_stats: list[CorrelationValidationStats] = []
        self._custom_datasets: Optional[list[dict]] = None

        root = QVBoxLayout(self)
        root.setSpacing(8)

        hdr = QLabel(
            "OpenPHE 全部计算引擎严格基于国际公开发表的工程传热文献与开源/标准物性库构建，不含任何商业软件私有数据。"
            "您可在下方查看参考文献目录，或实时核验各关联式对照公开实验 (h, ΔP) 数据集的 MAPE、Bias 与适用范围。"
        )
        hdr.setWordWrap(True)
        hdr.setStyleSheet("color: #334155; background: #e2f1ef; padding: 8px 10px; border-radius: 6px;")
        root.addWidget(hdr)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_validation_tab(), "参考数据对照 (MAPE / Bias)")
        self.tabs.addTab(self._build_catalog_tab(), "公开文献与数据源目录")
        root.addWidget(self.tabs, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)

        self._refresh_catalog()
        self._reset_and_run_builtin()

    def _build_catalog_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("按类别筛选:"))
        self.cmb_cat = QComboBox()
        self.cmb_cat.addItem("全部类别", "all")
        cats: list[str] = []
        for item in LITERATURE_CATALOG:
            if item["category"] not in cats:
                cats.append(item["category"])
                self.cmb_cat.addItem(item["category"], item["category"])
        self.cmb_cat.currentIndexChanged.connect(self._refresh_catalog)
        bar.addWidget(self.cmb_cat)
        bar.addStretch(1)

        btn_copy = QPushButton("复制选中条目引文")
        btn_copy.clicked.connect(self._copy_selected)
        bar.addWidget(btn_copy)
        lay.addLayout(bar)

        self.tbl = QTableWidget(0, 5)
        self.tbl.setHorizontalHeaderLabels(["类别", "关联式 / 资源名称", "状态", "适用范围与特点", "完整参考文献引文"])
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setWordWrap(True)
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tbl.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.tbl, 1)
        return w

    def _build_validation_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("筛选验证维度:"))
        self.cmb_val_cat = QComboBox()
        for label, code in (
            ("全部维度", "all"),
            ("单相传热 (Nu/h)", "single_phase_htc"),
            ("单相摩擦 (f/ΔP)", "single_phase_dp"),
            ("两相蒸发沸腾 (h)", "evaporation"),
            ("两相冷凝 (h)", "condensation"),
            ("两相摩擦压降 (ΔP)", "two_phase_dp"),
        ):
            self.cmb_val_cat.addItem(label, code)
        self.cmb_val_cat.currentIndexChanged.connect(self._refresh_validation_table)
        bar.addWidget(self.cmb_val_cat)

        self.lbl_val_source = QLabel("数据源: 内置参考库（待核实）")
        self.lbl_val_source.setStyleSheet("color: #0f766e; font-size: 11px;")
        bar.addWidget(self.lbl_val_source, 1)

        btn_rerun = QPushButton("重新校验内置库")
        btn_rerun.clicked.connect(self._reset_and_run_builtin)
        bar.addWidget(btn_rerun)

        btn_import = QPushButton("导入自定义实验 CSV")
        btn_import.clicked.connect(self._import_custom_csv)
        bar.addWidget(btn_import)

        btn_export = QPushButton("导出验证报告 CSV")
        btn_export.clicked.connect(self._export_validation_csv)
        bar.addWidget(btn_export)
        lay.addLayout(bar)

        split = QSplitter(Qt.Orientation.Vertical)
        self.tbl_val = QTableWidget(0, 11)
        self.tbl_val.setHorizontalHeaderLabels([
            "验证维度", "关联式名称", "样本 N", "MAPE (%)", "Bias (%)",
            "±20% 命中", "±30% 命中", "适用范围", "验证工质", "原文献参考说明", "数据状态",
        ])
        self.tbl_val.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_val.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.tbl_val.verticalHeader().setVisible(False)
        self.tbl_val.setAlternatingRowColors(True)
        for col in range(7):
            self.tbl_val.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        for col in (7, 8, 9):
            self.tbl_val.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        self.tbl_val.currentCellChanged.connect(self._on_val_row_selected)
        split.addWidget(self.tbl_val)

        self.fig_parity = Figure(figsize=(8.0, 2.8), dpi=100, facecolor="#ffffff")
        self.can_parity = FigureCanvasQTAgg(self.fig_parity)
        split.addWidget(self.can_parity)
        split.setSizes([340, 220])
        lay.addWidget(split, 1)
        return w

    def _refresh_catalog(self) -> None:
        cat = str(self.cmb_cat.currentData() or "all")
        self._filtered = [x for x in LITERATURE_CATALOG if cat == "all" or x["category"] == cat]
        self.tbl.setRowCount(len(self._filtered))
        for r, item in enumerate(self._filtered):
            vals = [item["category"], item["name"], item["status"], item["scope"], item["citation"]]
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl.setItem(r, c, it)
        self.tbl.resizeRowsToContents()

    def _reset_and_run_builtin(self) -> None:
        try:
            self._load_validation(None, "数据源: 内置参考库（待核实）")
        except Exception as exc:
            QMessageBox.warning(self, "实验验证失败", str(exc))

    def _load_validation(self, datasets, label: str) -> None:
        # Parsing and property evaluation must both succeed before replacing a good result.
        stats = run_experimental_validation(engine=self._engine, datasets=datasets)
        self._all_stats = stats
        self._custom_datasets = datasets
        self.lbl_val_source.setText(label)
        self._refresh_validation_table()

    def _refresh_validation_table(self) -> None:
        cat = str(self.cmb_val_cat.currentData() or "all")
        self._filtered_stats = [
            s for s in self._all_stats
            if cat == "all" or s.category == cat
        ]
        self.tbl_val.setRowCount(len(self._filtered_stats))
        for r, s in enumerate(self._filtered_stats):
            vals = [
                s.category_cn,
                s.display_name,
                str(s.n_points),
                f"{s.mape_pct:.2f}%" if s.n_points else "—",
                f"{s.bias_pct:+.2f}%" if s.n_points else "—",
                f"{s.within_20_pct:.1f}%" if s.n_points else "—",
                f"{s.within_30_pct:.1f}%" if s.n_points else "—",
                s.applicability_range,
                s.validated_fluids,
                s.published_benchmark_note, s.status_badge,
            ]
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if c == 3 and s.n_points and s.eligible_for_accuracy_claim:
                    if s.mape_pct <= 20.0:
                        it.setForeground(QColor("#0f766e"))
                    elif s.mape_pct <= 35.0:
                        it.setForeground(QColor("#b45309"))
                    else:
                        it.setForeground(QColor("#dc2626"))
                self.tbl_val.setItem(r, c, it)
        if self._filtered_stats:
            first = next((i for i, st in enumerate(self._filtered_stats) if st.n_points), 0)
            self.tbl_val.selectRow(first)
            self._plot_parity(self._filtered_stats[first])
        else:
            self.fig_parity.clear()
            self.can_parity.draw_idle()

    def _on_val_row_selected(self, row: int, _col: int, _prev_r: int, _prev_c: int) -> None:
        if 0 <= row < len(self._filtered_stats):
            self._plot_parity(self._filtered_stats[row])

    def _plot_parity(self, st: CorrelationValidationStats) -> None:
        self.fig_parity.clear()
        ax = self.fig_parity.add_subplot(111)
        pts = st.point_results
        if not pts:
            ax.set_title("无样本，未验证")
            self.can_parity.draw_idle()
            return
        xs = [p.exp_val for p in pts]
        ys = [p.pred_val for p in pts]
        lo = max(1e-6, min(min(xs), min(ys)) * 0.80)
        hi = max(max(xs), max(ys)) * 1.15
        ax.plot([lo, hi], [lo, hi], color="#0f172a", linewidth=1.2, label="理想 45° 线")
        ax.plot([lo, hi], [lo * 1.20, hi * 1.20], color="#0f766e", linestyle="--", linewidth=0.9, label="±20% 误差带")
        ax.plot([lo, hi], [lo * 0.80, hi * 0.80], color="#0f766e", linestyle="--", linewidth=0.9)
        ax.plot([lo, hi], [lo * 1.30, hi * 1.30], color="#f59e0b", linestyle=":", linewidth=0.9, label="±30% 误差带")
        ax.plot([lo, hi], [lo * 0.70, hi * 0.70], color="#f59e0b", linestyle=":", linewidth=0.9)
        ax.scatter(xs, ys, color="#dc2626", s=34, alpha=0.85, zorder=5, label=f"N={st.n_points} 实测点")
        ax.set_xlim(lo, hi)
        ax.set_ylim(lo, hi)
        unit = pts[0].metric
        ax.set_xlabel(f"参考值 ({unit})")
        ax.set_ylabel(f"OpenPHE 预测值 ({unit})")
        ax.set_title(
            f"{st.display_name} [{st.category_cn}] — MAPE={st.mape_pct:.2f}% | Bias={st.bias_pct:+.2f}% | ±30%命中={st.within_30_pct:.1f}%",
            fontsize=9,
        )
        ax.grid(True, alpha=0.25)
        ax.legend(loc="upper left", fontsize=7.5)
        self.fig_parity.tight_layout()
        self.can_parity.draw_idle()

    def _import_custom_csv(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "导入自定义实测 (h, ΔP) 数据集 CSV", "", "CSV 文件 (*.csv)")
        if not fp:
            return
        try:
            ds = load_custom_benchmark_csv(fp)
            if not ds:
                QMessageBox.warning(self, "无有效数据", "未识别到符合格式的 single_phase/evaporation/condensation 实测行。")
                return
            self._load_validation(ds, f"数据源: 用户 CSV（未核实） {fp}")
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", str(exc))

    def _export_validation_csv(self) -> None:
        if not self._all_stats:
            return
        fp, _ = QFileDialog.getSaveFileName(self, "导出关联式实验验证报告 CSV", "openphe_validation_report.csv", "CSV 文件 (*.csv)")
        if not fp:
            return
        try:
            out = export_validation_report_csv(self._all_stats, fp)
            QMessageBox.information(self, "导出成功", f"实验验证报告已导出至：\n{out}")
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def _copy_selected(self) -> None:
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._filtered):
            QMessageBox.information(self, "提示", "请先选中一条文献记录。")
            return
        item = self._filtered[row]
        txt = f"{item['name']} — {item['citation']}"
        QApplication.clipboard().setText(txt)
        QMessageBox.information(self, "已复制", f"已复制到剪贴板：\n{txt}")
