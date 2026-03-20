"""
create_features_panel.py  --  ArcGIS-style Create Features panel for QGIS

Exact clone of the ArcGIS Pro 'Create Features' dockable panel.
"""

import logging
import re

from qgis.PyQt.QtWidgets import (
    QAction, QApplication, QDockWidget, QFrame, QHBoxLayout, QLabel, QLayout,
    QLineEdit, QScrollArea, QSizePolicy, QSplitter, QToolBar, QToolButton,
    QVBoxLayout, QWidget,
)
from qgis.PyQt.QtCore import QPoint, QRect, QSize, Qt
from qgis.PyQt.QtGui import (
    QColor, QCursor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap,
)
from qgis.core import (
    QgsCategorizedSymbolRenderer, QgsDefaultValue, QgsProject,
    QgsSingleSymbolRenderer, QgsVectorLayer, QgsWkbTypes,
)

from .gdb_engine import get_engine, get_gdb_path, get_ogr_layer_name

log = logging.getLogger("GDBEngine")


# ══════════════════════════════════════════════════════════════════════
#  Flow Layout  (multi-column wrapping, exactly how ArcGIS lays items)
# ══════════════════════════════════════════════════════════════════════

class _FlowLayout(QLayout):
    """Wrapping grid layout — all items share the widest item's width
    so they form clean, uniform columns exactly like ArcGIS Pro."""

    def __init__(self, parent=None, margin=0, hspacing=6, vspacing=2,
                 uniform=True):
        super().__init__(parent)
        self.setContentsMargins(margin, margin, margin, margin)
        self._hspacing = hspacing
        self._vspacing = vspacing
        self._uniform = uniform
        self._items = []

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations()

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for item in self._items:
            s = s.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect, test_only):
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        if not self._items:
            return 0

        # Determine uniform cell width (widest item) for grid-like columns
        if self._uniform and len(self._items) > 1:
            cell_w = max(it.sizeHint().width() for it in self._items)
        else:
            cell_w = 0  # use natural width

        x, y, row_h = eff.x(), eff.y(), 0
        for item in self._items:
            w = cell_w if cell_w else item.sizeHint().width()
            h = item.sizeHint().height()
            if x + w > eff.right() and row_h > 0:
                x = eff.x()
                y += row_h + self._vspacing
                row_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), QSize(w, h)))
            x += w + self._hspacing
            row_h = max(row_h, h)
        return y + row_h - rect.y() + m.bottom()


# ══════════════════════════════════════════════════════════════════════
#  Color helpers
# ══════════════════════════════════════════════════════════════════════


_GEOM_DEFAULTS = {
    QgsWkbTypes.PolygonGeometry: QColor("#e6e6e6"),
    QgsWkbTypes.LineGeometry:    QColor("#888888"),
    QgsWkbTypes.PointGeometry:   QColor("#333333"),
}


def _layer_primary_color(layer):
    r = layer.renderer()
    if not r:
        return _GEOM_DEFAULTS.get(layer.geometryType(), QColor("#888"))
    if isinstance(r, QgsSingleSymbolRenderer) and r.symbol():
        return r.symbol().color()
    if isinstance(r, QgsCategorizedSymbolRenderer):
        cats = r.categories()
        if cats and cats[0].symbol():
            return cats[0].symbol().color()
    return _GEOM_DEFAULTS.get(layer.geometryType(), QColor("#888"))


def _subtype_color(layer, code, label, index, total=1):
    """Get color from QGIS symbology, or generate unique colors for subtypes.

    When the layer has a categorized renderer, read colors directly.
    When it only has a single-symbol renderer but multiple subtypes,
    generate distinct colors using HSL hue rotation so each subtype
    gets a visually different color — just like ArcGIS.
    """
    r = layer.renderer()
    if r and isinstance(r, QgsCategorizedSymbolRenderer):
        cs = _norm(code)
        cl = (label or '').strip().lower()
        # First pass: match by value/code
        for cat in r.categories():
            v = cat.value()
            if v is not None and _norm(v) == cs and cat.symbol():
                return cat.symbol().color()
        # Second pass: match by label (for subtype name matching)
        if cl:
            for cat in r.categories():
                if (cat.label() or '').strip().lower() == cl and cat.symbol():
                    return cat.symbol().color()

    # If multiple subtypes but only single-symbol renderer,
    # generate unique colors by rotating hue around the color wheel
    if total > 1:
        # Use pastel-ish saturation & lightness similar to ArcGIS
        hue = (index * 360 // total) % 360
        c = QColor.fromHsl(hue, 120, 180)
        return c

    # Single item: use the layer's own primary symbol color
    return _layer_primary_color(layer)


def _norm(v):
    if v is None:
        return ''
    try:
        return str(int(float(str(v))))
    except (ValueError, TypeError):
        return str(v).strip()


def _panel_key(name):
    return re.sub(r'[^a-z0-9]+', '', (name or '').lower())


def _pretty(name):
    raw = (name or '').strip()
    if (raw and '_' not in raw and '-' not in raw and ' ' not in raw
            and any(c.islower() for c in raw)
            and any(c.isupper() for c in raw)):
        return re.sub(r'(?<!^)(?=[A-Z])', '_', raw)
    return raw


# ══════════════════════════════════════════════════════════════════════
#  Icon rendering
# ══════════════════════════════════════════════════════════════════════

def _color_swatch(color, size=14, geom_type=None):
    """Small colored icon: square for polygon, zigzag for line, dot for point."""
    px = QPixmap(size, size)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing, True)
    c = color if isinstance(color, QColor) else QColor(color)
    border = QPen(c.darker(160), 1.2)

    if geom_type == QgsWkbTypes.PolygonGeometry:
        # Filled rectangle with visible darker border — matching ArcGIS
        p.setPen(border)
        p.setBrush(c)
        p.drawRect(1, 1, size - 3, size - 3)
    elif geom_type == QgsWkbTypes.LineGeometry:
        # Zigzag line
        pen = QPen(c.darker(120), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.drawLine(1, size - 2, size // 3, size // 3)
        p.drawLine(size // 3, size // 3, 2 * size // 3, 2 * size // 3)
        p.drawLine(2 * size // 3, 2 * size // 3, size - 2, 2)
    elif geom_type == QgsWkbTypes.PointGeometry:
        # Filled circle
        p.setPen(border)
        p.setBrush(c)
        p.drawEllipse(2, 2, size - 4, size - 4)
    else:
        p.setPen(border)
        p.setBrush(c)
        p.drawRect(1, 1, size - 3, size - 3)

    p.end()
    return px


def _tool_icon(label):
    """ArcGIS construction-tool icons."""
    px = QPixmap(16, 16)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing, True)

    fill = QColor("#eef5c8")
    out = QColor("#8f9469")
    line_c = QColor("#7b5d45")

    fp = QPen(out, 1.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    lp = QPen(line_c, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def plus(cx, cy):
        pp = QPen(QColor("#4d8b33"), 1.4, Qt.SolidLine, Qt.RoundCap)
        p.setPen(pp)
        p.drawLine(cx - 2, cy, cx + 2, cy)
        p.drawLine(cx, cy - 2, cx, cy + 2)

    if label == "Polygon":
        path = QPainterPath()
        path.moveTo(3, 11); path.lineTo(5, 4); path.lineTo(12, 3)
        path.lineTo(13, 10); path.lineTo(7, 13); path.closeSubpath()
        p.setPen(fp); p.setBrush(fill); p.drawPath(path)
    elif label == "Rectangle":
        p.setPen(fp); p.setBrush(fill); p.drawRect(3, 4, 10, 8)
    elif label == "Circle":
        p.setPen(fp); p.setBrush(fill); p.drawEllipse(3, 3, 10, 10)
    elif label == "Ellipse":
        p.setPen(fp); p.setBrush(fill); p.drawEllipse(2, 4, 12, 8)
    elif label == "Freehand":
        path = QPainterPath()
        path.moveTo(2, 11); path.cubicTo(5, 4, 8, 13, 14, 6)
        p.setPen(lp); p.setBrush(Qt.NoBrush); p.drawPath(path)
    elif label == "Auto Complete Polygon":
        path = QPainterPath()
        path.moveTo(3, 11); path.lineTo(5, 5); path.lineTo(11, 4)
        path.lineTo(12, 10); path.lineTo(7, 13); path.closeSubpath()
        p.setPen(fp); p.setBrush(fill); p.drawPath(path)
        plus(12, 11)
    elif label == "Auto Complete Freehand":
        path = QPainterPath()
        path.moveTo(2, 11); path.cubicTo(5, 4, 8, 13, 12, 8)
        p.setPen(lp); p.setBrush(Qt.NoBrush); p.drawPath(path)
        plus(12, 11)
    elif label == "Line":
        p.setPen(lp); p.drawLine(2, 11, 14, 5)
    elif label == "Point":
        p.setPen(QPen(QColor("#2e6d9e"), 1.0))
        p.setBrush(QColor("#79b6ef")); p.drawEllipse(5, 5, 6, 6)
    elif label == "Point at end of line":
        p.setPen(lp); p.drawLine(3, 11, 11, 5)
        p.setPen(QPen(QColor("#8f2117"), 1.0))
        p.setBrush(QColor("#de5d4c")); p.drawEllipse(10, 4, 4, 4)
    else:
        p.setPen(lp); p.drawLine(2, 8, 14, 8)

    p.end()
    return px


def _grid_icon():
    """Small grid icon for Construction Tools header."""
    px = QPixmap(16, 16)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing, False)
    p.setPen(QPen(QColor("#555"), 1.0))
    for r in range(3):
        for c in range(3):
            p.drawRect(1 + c * 5, 2 + r * 5, 3, 3)
    p.end()
    return px


# ══════════════════════════════════════════════════════════════════════
#  Construction-tool definitions
# ══════════════════════════════════════════════════════════════════════

_TOOLS = {
    QgsWkbTypes.PolygonGeometry: [
        ("polygon",        "Polygon",               "mActionAddFeature"),
("rectangle", "Rectangle", "mActionDigitizeWithRectangle"),
("circle",    "Circle",    "mActionDigitizeWithCircle"),
("ellipse",   "Ellipse",   "mActionDigitizeWithEllipse"),
        ("freehand",       "Freehand",              "mActionStreamDigitize"),
        ("auto_poly",      "Auto Complete Polygon", "mActionAddFeature"),
        ("auto_freehand",  "Auto Complete Freehand","__stream__"),
    ],
    QgsWkbTypes.LineGeometry: [
        ("line",      "Line",      "mActionAddFeature"),
        ("rectangle", "Rectangle", "mActionDigitizeWithRectangle"),
        ("circle",    "Circle",    "mActionDigitizeWithCircle"),
        ("ellipse",   "Ellipse",   "mActionDigitizeWithEllipse"),
        ("freehand",  "Freehand",  "mActionStreamDigitize"),
    ],
    QgsWkbTypes.PointGeometry: [
        ("point",     "Point",               "mActionAddFeature"),
        ("point_end", "Point at end of line","mActionAddFeature"),
    ],
}


# ══════════════════════════════════════════════════════════════════════
#  The Panel  (exact ArcGIS Pro "Create Features" clone)
# ══════════════════════════════════════════════════════════════════════

class CreateFeaturesPanel(QDockWidget):

    _HDR_BLUE = "#3e6faa"           # ArcGIS header text colour
    _LINE_CLR = "#b8cce4"           # horizontal rule colour

    def __init__(self, iface, engines=None):
        super().__init__("Create Features", iface.mainWindow())
        self.iface = iface
        self._engines = engines or {}
        self._sel_layer = None
        self._sel_field = None
        self._sel_code = None
        self._sel_tool_id = None
        self._all_btns = []
        self._tool_btns = {}
        self._sections = []
        self._tools_expanded = True
        self._expanded_h = 200

        self.setObjectName("GDBCreateFeaturesPanel")
        self.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
        self.setMinimumWidth(280)

        self._build_ui()
        self.refresh()

        QgsProject.instance().layersAdded.connect(self._on_layers_changed)
        QgsProject.instance().layersRemoved.connect(self._on_layers_changed)

    def set_engines(self, engines):
        self._engines = engines
        self.refresh()

    # ── UI skeleton ──────────────────────────────────────────────────

    def _build_ui(self):
        root = QWidget()
        root.setStyleSheet("background:#fff;")
        root_lay = QVBoxLayout(root)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        self._splitter = QSplitter(Qt.Vertical)
        self._splitter.setChildrenCollapsible(True)
        self._splitter.setHandleWidth(6)
        self._splitter.setStyleSheet(
            "QSplitter::handle {"
            "  background: qlineargradient(x1:0, y1:0, x2:1, y2:0,"
            "    stop:0 #fff, stop:0.3 #ccc, stop:0.5 #b0b0b0,"
            "    stop:0.7 #ccc, stop:1 #fff);"
            "  height: 5px;"
            "}")
        root_lay.addWidget(self._splitter, 1)

        # ─── TOP: search bar + template list ──────────
        top = QWidget()
        top.setStyleSheet("background:#fff;")
        top_lay = QVBoxLayout(top)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(0)

        # ---- Toolbar row (ArcGIS: grid btn, filter ▾, search, search btn, settings btn)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(4, 3, 4, 3)
        toolbar.setSpacing(2)

        # View mode icon (grid)
        self._btn_view = self._make_toolbar_btn("⊞")
        self._btn_view.setToolTip("Active Template")
        toolbar.addWidget(self._btn_view)

        # Filter dropdown
        self._btn_filter = self._make_toolbar_btn("▾")
        self._btn_filter.setToolTip("Filter")
        toolbar.addWidget(self._btn_filter)

        # Search field
        self._search = QLineEdit()
        self._search.setPlaceholderText("<Search>")
        self._search.setClearButtonEnabled(True)
        self._search.setStyleSheet(
            "QLineEdit {"
            "  border: 1px solid #a0b8d0;"
            "  background: #fff;"
            "  padding: 2px 4px;"
            "  font-size: 11px;"
            "  min-height: 20px;"
            "}")
        self._search.textChanged.connect(self._filter)
        toolbar.addWidget(self._search, 1)

        # Search/filter dropdown arrow inside search
        self._btn_search_dd = self._make_toolbar_btn("▾")
        self._btn_search_dd.setToolTip("Search Options")
        toolbar.addWidget(self._btn_search_dd)

        # Magnifying glass
        self._btn_search = self._make_toolbar_btn("🔍")
        self._btn_search.setToolTip("Search")
        toolbar.addWidget(self._btn_search)

        # Settings gear
        self._btn_settings = self._make_toolbar_btn("⚙")
        self._btn_settings.setToolTip("Manage Templates")
        toolbar.addWidget(self._btn_settings)

        top_lay.addLayout(toolbar)

        # Thin separator below toolbar
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet("background:#c0c0c0;")
        top_lay.addWidget(sep)

        # ---- Scrollable template list ----
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            "QScrollArea { border:none; background:#fff; }")

        self._list_w = QWidget()
        self._list_w.setStyleSheet("background:#fff;")
        self._list_lay = QVBoxLayout(self._list_w)
        self._list_lay.setContentsMargins(0, 0, 0, 0)
        self._list_lay.setSpacing(0)
        self._list_lay.addStretch(1)

        self._scroll.setWidget(self._list_w)
        top_lay.addWidget(self._scroll, 1)

        # ─── BOTTOM: Construction Tools ──────────
        bottom = QWidget()
        bottom.setStyleSheet("background:#fff;")
        bottom_lay = QVBoxLayout(bottom)
        bottom_lay.setContentsMargins(0, 0, 0, 0)
        bottom_lay.setSpacing(0)

        # Header bar (gray)
        self._tools_hdr = QToolButton()
        self._tools_hdr.setText(" Construction Tools")
        self._tools_hdr.setIcon(QIcon(_grid_icon()))
        self._tools_hdr.setIconSize(QSize(14, 14))
        self._tools_hdr.setCheckable(True)
        self._tools_hdr.setChecked(True)
        self._tools_hdr.setArrowType(Qt.NoArrow)
        self._tools_hdr.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self._tools_hdr.setCursor(QCursor(Qt.PointingHandCursor))
        self._tools_hdr.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._tools_hdr.setStyleSheet(
            "QToolButton {"
            "  background: #e8e8e8;"
            "  padding: 4px 6px;"
            "  font-weight: bold; font-size: 11px;"
            "  color: #111; text-align: left;"
            "  border-top: 1px solid #b8b8b8;"
            "  border-bottom: 1px solid #b8b8b8;"
            "  border-left: none; border-right: none;"
            "}"
            "QToolButton:hover { background: #ddd; }")
        self._tools_hdr.toggled.connect(self._toggle_tools)
        bottom_lay.addWidget(self._tools_hdr)

        # Tools container
        self._tools_w = QWidget()
        self._tools_w.setStyleSheet("background:#fff;")
        self._tools_lay = QVBoxLayout(self._tools_w)
        self._tools_lay.setContentsMargins(6, 2, 6, 4)
        self._tools_lay.setSpacing(0)
        bottom_lay.addWidget(self._tools_w, 1)

        self._splitter.addWidget(top)
        self._splitter.addWidget(bottom)
        self._splitter.setSizes([400, 200])

        self.setWidget(root)

    @staticmethod
    def _make_toolbar_btn(text):
        b = QToolButton()
        b.setText(text)
        b.setAutoRaise(True)
        b.setFixedSize(QSize(22, 22))
        b.setStyleSheet(
            "QToolButton {"
            "  border:none; background:transparent;"
            "  font-size:12px; color:#555; padding:0;"
            "}"
            "QToolButton:hover { background:#dde6f0; }")
        return b

    # ── Events ───────────────────────────────────────────────────────

    def _on_layers_changed(self, *_):
        self.refresh()

    def _toggle_tools(self, expanded):
        self._tools_expanded = expanded
        self._tools_w.setVisible(expanded)
        sizes = self._splitter.sizes()
        total = sum(sizes) if sizes else 600
        hdr_h = self._tools_hdr.sizeHint().height() + 2
        if expanded:
            h = max(self._expanded_h, 140)
            self._splitter.setSizes([max(total - h, 160), h])
        else:
            if sizes and sizes[1] > hdr_h:
                self._expanded_h = sizes[1]
            self._splitter.setSizes([max(total - hdr_h, 160), hdr_h])

    # ── Refresh ──────────────────────────────────────────────────────

    def _display_name(self, layer, engine=None):
        engine = engine or self._engines.get(get_gdb_path(layer))
        raw = get_ogr_layer_name(layer)
        if engine and hasattr(engine, 'get_layer_display_name'):
            raw = engine.get_layer_display_name(raw)
        return _pretty(raw) or raw

    @staticmethod
    def _rank(layer):
        n = get_ogr_layer_name(layer)
        return (
            1 if n.lower().endswith('_table') else 0,
            1 if n == n.upper() else 0,
            0 if '_' in n else 1, len(n), n.lower(),
        )

    def refresh(self):
        # auto-register engines for new GDBs
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsVectorLayer):
                gp = get_gdb_path(lyr)
                if gp and gp not in self._engines:
                    self._engines[gp] = get_engine(gp)

        # clear old
        self._all_btns.clear()
        self._sections.clear()
        while self._list_lay.count() > 1:
            w = self._list_lay.takeAt(0).widget()
            if w:
                w.deleteLater()

        # unique layers
        uniq = {}
        for lyr in QgsProject.instance().mapLayers().values():
            if not isinstance(lyr, QgsVectorLayer):
                continue
            if lyr.geometryType() not in (
                    QgsWkbTypes.PointGeometry,
                    QgsWkbTypes.LineGeometry,
                    QgsWkbTypes.PolygonGeometry):
                continue
            gp = get_gdb_path(lyr)
            if not gp:
                continue
            dn = self._display_name(lyr, self._engines.get(gp))
            key = (gp, _panel_key(dn))
            if key not in uniq or self._rank(lyr) < self._rank(uniq[key]):
                uniq[key] = lyr

        layers = sorted(uniq.values(),
                        key=lambda l: self._display_name(
                            l, self._engines.get(get_gdb_path(l))).lower())

        for lyr in layers:
            sec = self._make_section(lyr, self._engines.get(get_gdb_path(lyr)))
            if sec:
                self._list_lay.insertWidget(self._list_lay.count() - 1, sec)
                self._sections.append(sec)

        self._update_tools(
            self._sel_layer.geometryType() if self._sel_layer else None)

    # ── Section builder ──────────────────────────────────────────────

    def _make_section(self, layer, engine):
        ogr = get_ogr_layer_name(layer)
        dn = self._display_name(layer, engine)
        cascade = engine.get_cascade_data(ogr) if engine else None

        frame = QFrame()
        frame.setStyleSheet(
            "QFrame { background:#fff; border:none; }")
        frame.setProperty("display_name", dn)

        lay = QVBoxLayout(frame)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ── Header: blue text + thin line ──
        hdr = QWidget()
        hdr.setStyleSheet("background:#fff;")
        hdr_lay = QHBoxLayout(hdr)
        hdr_lay.setContentsMargins(8, 5, 8, 2)
        hdr_lay.setSpacing(5)

        lbl = QLabel(dn)
        lbl.setStyleSheet(
            f"color:{self._HDR_BLUE}; background:transparent;"
            f" padding:0; margin:0;")
        fnt = lbl.font()
        fnt.setPointSizeF(9.0)
        lbl.setFont(fnt)
        lbl.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        hdr_lay.addWidget(lbl, 0)

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Plain)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background:{self._LINE_CLR};")
        hdr_lay.addWidget(line, 1)

        lay.addWidget(hdr)

        # ── Template buttons in flow layout ──
        flow_w = QWidget()
        flow_w.setStyleSheet("background:transparent;")
        flow = _FlowLayout()
        flow.setContentsMargins(12, 0, 4, 4)   # 12px left indent under header
        flow_w.setLayout(flow)

        if cascade and cascade.get('subtype_domain'):
            items = sorted(cascade['subtype_domain'].items(), key=lambda kv: kv[1])
            total_items = len(items)
            for idx, (code, label) in enumerate(items):
                # read color from QGIS symbology matching by code or label
                col = _subtype_color(layer, code, label, idx, total_items)
                btn = self._make_btn(layer, cascade['subtype_field'],
                                     code, label, idx, col)
                flow.addWidget(btn)
                self._all_btns.append(btn)
        else:
            r = layer.renderer()
            if r and isinstance(r, QgsCategorizedSymbolRenderer):
                cats = sorted(r.categories(),
                              key=lambda c: c.label() or str(c.value()))
                total_cats = len(cats)
                for idx, cat in enumerate(cats):
                    v = cat.value()
                    if v is None or v == "":
                        continue
                    col = cat.symbol().color() if cat.symbol() else \
                        _subtype_color(layer, v, cat.label(), idx, total_cats)
                    btn = self._make_btn(layer, r.classAttribute(), v,
                                         cat.label() or str(v), idx, col)
                    flow.addWidget(btn)
                    self._all_btns.append(btn)
            else:
                col = _layer_primary_color(layer)
                btn = self._make_btn(layer, None, None, dn, 0, col)
                flow.addWidget(btn)
                self._all_btns.append(btn)

        lay.addWidget(flow_w)
        return frame

    def _make_btn(self, layer, field, code, label, index, color=None):
        if color is None:
            color = _subtype_color(layer, code, label, index)
        px = _color_swatch(color, 13, layer.geometryType())

        btn = QToolButton()
        btn.setText(label)
        btn.setIcon(QIcon(px))
        btn.setIconSize(QSize(13, 13))
        btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        btn.setAutoRaise(True)
        btn.setCheckable(True)
        btn.setCursor(QCursor(Qt.PointingHandCursor))
        btn.setStyleSheet(
            "QToolButton {"
            "  border:none; padding:1px 3px;"
            "  font-size:11px; color:#111;"
            "  background:transparent;"
            "}"
            "QToolButton:hover { background:#dce8f5; }"
            "QToolButton:checked {"
            "  background:#c4d8ef; border:1px solid #90b0d4;"
            "}")
        btn.clicked.connect(
            lambda _, ly=layer, f=field, c=code:
                self._select_template(ly, f, c))
        return btn

    # ── Selection ────────────────────────────────────────────────────

    def _uncheck_all(self, keep=None):
        for b in self._all_btns:
            if b is not keep:
                b.blockSignals(True)
                b.setChecked(False)
                b.blockSignals(False)

    def _select_template(self, layer, field, code):
        sender = self.sender()
        self._uncheck_all(sender)

        self._sel_layer = layer
        self._sel_field = field
        self._sel_code = code
        self._sel_tool_id = self._default_tool(layer.geometryType())

        self.iface.setActiveLayer(layer)
        if not layer.isEditable():
            layer.startEditing()

        self._set_template(layer, field, code)

        # For layers whose subtype field has no dependent cascade (e.g.
        # Water_NW_Line where Sub_Class IS the subtype with no child field),
        # the form-init function is not injected, so the Code field is never
        # auto-filled.  Set Code's default value here at template-selection
        # time instead.
        # Set the Code field default to the selected code whenever the layer
        # does NOT have a cascading form-init that handles Code dynamically
        # (i.e. no dependent fields).  This covers:
        #   • layers with cascade but no dependent fields (e.g. Water_NW_Line)
        #   • layers with no cascade at all (e.g. Sew_NW_Line) where Sub_Class
        #     is a plain domain field — Code should mirror the selected code.
        gp = get_gdb_path(layer)
        engine = self._engines.get(gp)
        cascade = engine.get_cascade_data(
            get_ogr_layer_name(layer)) if engine else None
        has_dep_fields = bool(cascade and cascade.get('dependent_fields'))
        if not has_dep_fields and code is not None:
            skip = (field or '').lower()
            for i, f in enumerate(layer.fields()):
                if 'code' in f.name().lower() and f.name().lower() != skip:
                    expr = str(code) if f.isNumeric() else f"'{code}'"
                    layer.setDefaultValueDefinition(i, QgsDefaultValue(expr))
                    break

        self._update_tools(layer.geometryType())
        if self._sel_tool_id:
            self._activate_tool(self._sel_tool_id)

    # ── Default-value template ───────────────────────────────────────

    @staticmethod
    def _set_template(layer, field_name, code):
        if not field_name:
            return
        idx = layer.fields().indexFromName(field_name)
        if idx < 0:
            fl = field_name.lower()
            for i, f in enumerate(layer.fields()):
                if f.name().lower() == fl:
                    idx = i; break
        if idx < 0:
            log.warning("Field '%s' not found in '%s'", field_name, layer.name())
            return
        fld = layer.fields().at(idx)
        expr = str(code) if fld.isNumeric() else f"'{code}'"
        layer.setDefaultValueDefinition(idx, QgsDefaultValue(expr))

    # ── Digitising tools ─────────────────────────────────────────────

    def _trigger_add(self):
        a = self.iface.mainWindow().findChild(QAction, 'mActionAddFeature')
        if a and a.isEnabled():
            a.trigger()
        else:
            self.iface.actionAddFeature().trigger()

    # Maps _TOOLS action-name → shape keyword for the Shape Digitizing Toolbar.
    # In QGIS 3.26+ shape tools are a two-step process:
    #   1. Enter "Digitize Shape" mode  (replaces the old per-shape actions)
    #   2. Pick the shape from mShapeDigitizeToolBar
    _SHAPE_ACTIONS = {
        'mActionDigitizeWithRectangle': 'rectangle',
        'mActionDigitizeWithCircle':    'circle',
        'mActionDigitizeWithEllipse':   'ellipse',
    }

    def _trigger(self, action_name):
        if self._sel_layer:
            self.iface.setActiveLayer(self._sel_layer)
            if not self._sel_layer.isEditable():
                self._sel_layer.startEditing()
            QApplication.processEvents()

        # Deactivate stream first always
        self._deactivate_stream()

        if action_name == "__stream__":
            act = self.iface.mainWindow().findChild(QAction, 'mActionStreamDigitize')
            if act and act.isEnabled():
                act.setChecked(True)
                act.trigger()
            else:
                self._trigger_add()
            return

        # Direct action trigger — no shape-mode dance
        a = self.iface.mainWindow().findChild(QAction, action_name)
        if a and a.isEnabled():
            a.trigger()
        else:
            self._trigger_add()

    def _activate_shape_tool(self, shape_keyword):
        """Enter 'Digitize Shape' mode and select the shape.

        Works with QGIS 3.26+ where shape digitizing is a sub-mode of
        the main Add Feature tool, selected via a dedicated toolbar.
        Returns True on success, False if shape mode is unavailable.
        """
        mw = self.iface.mainWindow()

        # 1. Ensure Add Feature is active (base digitizing tool)
        self._trigger_add()
        QApplication.processEvents()

        # 2. Switch to "Digitize Shape" digitizing method.
        #    Try by objectName first, then fall back to text search.
        shape_mode = mw.findChild(QAction, 'mActionDigitizeShape')
        if shape_mode is None:
            for act in mw.findChildren(QAction):
                txt = (act.text() or '').replace('&', '').strip().lower()
                if 'digitize' in txt and 'shape' in txt and len(txt) < 30:
                    shape_mode = act
                    break
        if shape_mode is None:
            return False
        if shape_mode.isCheckable():
            shape_mode.setChecked(True)
        shape_mode.trigger()
        QApplication.processEvents()

        # 3. Pick the specific shape from the Shape Digitizing Toolbar.
        tb = mw.findChild(QToolBar, 'mShapeDigitizeToolBar')
        if not tb:
            return True          # shape mode entered, no toolbar to refine

        if not tb.isVisible():
            tb.setVisible(True)
            QApplication.processEvents()

        kw = shape_keyword.lower()
        for act in tb.actions():
            name = (act.objectName() or '').lower()
            text = (act.text() or '').lower()
            if kw in name or kw in text:
                btn = tb.widgetForAction(act)
                if isinstance(btn, QToolButton):
                    btn.animateClick()
                else:
                    act.trigger()
                return True

        return True              # shape mode active, specific shape not found

    def _default_tool(self, geom):
        t = _TOOLS.get(geom, [])
        return t[0][0] if t else None

    @staticmethod
    def _tool_action(geom, tid):
        for cid, _, act in _TOOLS.get(geom, []):
            if cid == tid:
                return act
        return None

    def _activate_tool(self, tid):
        # Toggle off if already active
        if self._sel_tool_id == tid:
            self._sel_tool_id = None
            for name, btn in self._tool_btns.items():
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.blockSignals(False)
            self._deactivate_stream()
            return

        self._sel_tool_id = tid
        for name, btn in self._tool_btns.items():
            btn.blockSignals(True)
            btn.setChecked(name == tid)
            btn.blockSignals(False)

        self._deactivate_stream()   # always clear freehand first

        geom = self._sel_layer.geometryType() if self._sel_layer else None
        act = self._tool_action(geom, tid)
        if act:
            self._trigger(act)
        else:
            self._trigger_add()

    # ── Construction Tools list ──────────────────────────────────────

    def _update_tools(self, geom):
        while self._tools_lay.count():
            w = self._tools_lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        self._tool_btns = {}

        if geom is None:
            lbl = QLabel("  Select a feature template above")
            lbl.setStyleSheet(
                "color:#999; font-size:11px; padding:6px; background:#fff;")
            self._tools_lay.addWidget(lbl)
            self._tools_lay.addStretch(1)
            return

        tools = _TOOLS.get(geom, [])
        ids = [t[0] for t in tools]
        if tools and self._sel_tool_id not in ids:
            self._sel_tool_id = tools[0][0]

        for tid, label, _ in tools:
            btn = QToolButton()
            btn.setText(label)
            btn.setIcon(QIcon(_tool_icon(label)))
            btn.setIconSize(QSize(16, 16))
            btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            btn.setAutoRaise(False)
            btn.setCheckable(True)
            btn.setChecked(tid == self._sel_tool_id)
            btn.setCursor(QCursor(Qt.PointingHandCursor))
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btn.setStyleSheet(
                "QToolButton {"
                "  border:1px solid transparent; padding:3px 8px;"
                "  min-height:22px; font-size:11px; text-align:left;"
                "  background:#fff; color:#111;"
                "}"
                "QToolButton:hover { background:#e5ecf4; }"
                "QToolButton:checked {"
                "  background:#dce6f0; border-color:#b0c4de;"
                "}")
            btn.clicked.connect(
                lambda _, t=tid: self._activate_tool(t))
            self._tools_lay.addWidget(btn)
            self._tool_btns[tid] = btn

        self._tools_lay.addStretch(1)

    # ── Filter ───────────────────────────────────────────────────────

    def _filter(self, text=None):
        q = (text or '').strip().lower()
        for sec in self._sections:
            if not q:
                sec.setVisible(True)
                for b in sec.findChildren(QToolButton):
                    b.setVisible(True)
                continue
            nm = str(sec.property("display_name") or '').lower()
            nm_hit = q in nm
            any_btn = False
            for b in sec.findChildren(QToolButton):
                vis = nm_hit or q in b.text().lower()
                b.setVisible(vis)
                if vis:
                    any_btn = True
            sec.setVisible(nm_hit or any_btn)

    def _deactivate_stream(self):
        """Explicitly uncheck stream/freehand tool before switching."""
        act = self.iface.mainWindow().findChild(QAction, 'mActionStreamDigitize')
        if act and act.isChecked():
            act.setChecked(False)

    # ── Cleanup ──────────────────────────────────────────────────────

    def closeEvent(self, event):
        try:
            QgsProject.instance().layersAdded.disconnect(self._on_layers_changed)
            QgsProject.instance().layersRemoved.disconnect(self._on_layers_changed)
        except (TypeError, RuntimeError):
            pass
        super().closeEvent(event)
