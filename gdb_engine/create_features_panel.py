# """
# create_features_panel.py  --  ArcGIS-style Create Features panel for QGIS
# Exact clone of the ArcGIS Pro 'Create Features' dockable panel.

# Fixes applied:
#   - Removed __shape_*__ sentinel strings that were never handled by _trigger()
#   - Removed Rectangle/Circle/Ellipse from PolygonGeometry (mShapeDigitizeToolBar
#     is empty in this QGIS build — those tools are unavailable)
#   - LineGeometry shape tools (Rectangle/Circle/Ellipse) are probed at runtime;
#     if the action is disabled/missing they are hidden rather than silently
#     falling back to Add Feature
#   - _trigger() is now fully consistent with _TOOLS entries — no dead branches
# """

# import logging
# import re

# from qgis.PyQt.QtWidgets import (
#     QAction, QApplication, QDockWidget, QFrame, QHBoxLayout, QLabel, QLayout,
#     QLineEdit, QScrollArea, QSizePolicy, QSplitter, QToolBar, QToolButton,
#     QVBoxLayout, QWidget,
# )
# from qgis.PyQt.QtCore import QPoint, QRect, QSize, Qt
# from qgis.PyQt.QtGui import (
#     QColor, QCursor, QIcon, QPainter, QPainterPath, QPen, QPixmap,
# )
# from qgis.core import (
#     QgsCategorizedSymbolRenderer, QgsDefaultValue, QgsProject,
#     QgsSingleSymbolRenderer, QgsVectorLayer, QgsWkbTypes,
# )

# from .gdb_engine import get_engine, get_gdb_path, get_ogr_layer_name

# log = logging.getLogger("GDBEngine")


# # ══════════════════════════════════════════════════════════════════════
# #  Flow Layout  (multi-column wrapping, exactly how ArcGIS lays items)
# # ══════════════════════════════════════════════════════════════════════

# class _FlowLayout(QLayout):
#     """Wrapping grid layout — all items share the widest item's width
#     so they form clean, uniform columns exactly like ArcGIS Pro."""

#     def __init__(self, parent=None, margin=0, hspacing=6, vspacing=2,
#                  uniform=True):
#         super().__init__(parent)
#         self.setContentsMargins(margin, margin, margin, margin)
#         self._hspacing = hspacing
#         self._vspacing = vspacing
#         self._uniform  = uniform
#         self._items    = []

#     def addItem(self, item):       self._items.append(item)
#     def count(self):               return len(self._items)
#     def itemAt(self, index):       return self._items[index] if 0 <= index < len(self._items) else None
#     def takeAt(self, index):       return self._items.pop(index) if 0 <= index < len(self._items) else None
#     def expandingDirections(self): return Qt.Orientations()
#     def hasHeightForWidth(self):   return True

#     def heightForWidth(self, width):
#         return self._do_layout(QRect(0, 0, width, 0), True)

#     def setGeometry(self, rect):
#         super().setGeometry(rect)
#         self._do_layout(rect, False)

#     def sizeHint(self):    return self.minimumSize()

#     def minimumSize(self):
#         s = QSize()
#         for item in self._items:
#             s = s.expandedTo(item.minimumSize())
#         m = self.contentsMargins()
#         return s + QSize(m.left() + m.right(), m.top() + m.bottom())

#     def _do_layout(self, rect, test_only):
#         m   = self.contentsMargins()
#         eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
#         if not self._items:
#             return 0
#         cell_w = (max(it.sizeHint().width() for it in self._items)
#                   if self._uniform and len(self._items) > 1 else 0)
#         x, y, row_h = eff.x(), eff.y(), 0
#         for item in self._items:
#             w = cell_w if cell_w else item.sizeHint().width()
#             h = item.sizeHint().height()
#             if x + w > eff.right() and row_h > 0:
#                 x = eff.x()
#                 y += row_h + self._vspacing
#                 row_h = 0
#             if not test_only:
#                 item.setGeometry(QRect(QPoint(x, y), QSize(w, h)))
#             x    += w + self._hspacing
#             row_h = max(row_h, h)
#         return y + row_h - rect.y() + m.bottom()


# # ══════════════════════════════════════════════════════════════════════
# #  Color helpers
# # ══════════════════════════════════════════════════════════════════════

# _GEOM_DEFAULTS = {
#     QgsWkbTypes.PolygonGeometry: QColor("#e6e6e6"),
#     QgsWkbTypes.LineGeometry:    QColor("#888888"),
#     QgsWkbTypes.PointGeometry:   QColor("#333333"),
# }


# def _layer_primary_color(layer):
#     r = layer.renderer()
#     if not r:
#         return _GEOM_DEFAULTS.get(layer.geometryType(), QColor("#888"))
#     if isinstance(r, QgsSingleSymbolRenderer) and r.symbol():
#         return r.symbol().color()
#     if isinstance(r, QgsCategorizedSymbolRenderer):
#         cats = r.categories()
#         if cats and cats[0].symbol():
#             return cats[0].symbol().color()
#     return _GEOM_DEFAULTS.get(layer.geometryType(), QColor("#888"))


# def _subtype_color(layer, code, label, index, total=1):
#     """Get color from QGIS symbology, or generate unique HSL colors for subtypes."""
#     r = layer.renderer()
#     if r and isinstance(r, QgsCategorizedSymbolRenderer):
#         cs = _norm(code)
#         cl = (label or '').strip().lower()
#         for cat in r.categories():
#             v = cat.value()
#             if v is not None and _norm(v) == cs and cat.symbol():
#                 return cat.symbol().color()
#         if cl:
#             for cat in r.categories():
#                 if (cat.label() or '').strip().lower() == cl and cat.symbol():
#                     return cat.symbol().color()
#     if total > 1:
#         hue = (index * 360 // total) % 360
#         return QColor.fromHsl(hue, 120, 180)
#     return _layer_primary_color(layer)


# def _norm(v):
#     if v is None:
#         return ''
#     try:
#         return str(int(float(str(v))))
#     except (ValueError, TypeError):
#         return str(v).strip()


# def _panel_key(name):
#     return re.sub(r'[^a-z0-9]+', '', (name or '').lower())


# def _pretty(name):
#     raw = (name or '').strip()
#     if (raw and '_' not in raw and '-' not in raw and ' ' not in raw
#             and any(c.islower() for c in raw)
#             and any(c.isupper() for c in raw)):
#         return re.sub(r'(?<!^)(?=[A-Z])', '_', raw)
#     return raw


# # ══════════════════════════════════════════════════════════════════════
# #  Icon rendering
# # ══════════════════════════════════════════════════════════════════════

# def _color_swatch(color, size=14, geom_type=None):
#     """Small colored icon: square for polygon, zigzag for line, dot for point."""
#     px = QPixmap(size, size)
#     px.fill(Qt.transparent)
#     p  = QPainter(px)
#     p.setRenderHint(QPainter.Antialiasing, True)
#     c      = color if isinstance(color, QColor) else QColor(color)
#     border = QPen(c.darker(160), 1.2)

#     if geom_type == QgsWkbTypes.PolygonGeometry:
#         p.setPen(border); p.setBrush(c)
#         p.drawRect(1, 1, size - 3, size - 3)
#     elif geom_type == QgsWkbTypes.LineGeometry:
#         pen = QPen(c.darker(120), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
#         p.setPen(pen)
#         p.drawLine(1, size - 2, size // 3, size // 3)
#         p.drawLine(size // 3, size // 3, 2 * size // 3, 2 * size // 3)
#         p.drawLine(2 * size // 3, 2 * size // 3, size - 2, 2)
#     elif geom_type == QgsWkbTypes.PointGeometry:
#         p.setPen(border); p.setBrush(c)
#         p.drawEllipse(2, 2, size - 4, size - 4)
#     else:
#         p.setPen(border); p.setBrush(c)
#         p.drawRect(1, 1, size - 3, size - 3)

#     p.end()
#     return px


# def _tool_icon(label):
#     """ArcGIS-style construction-tool icons rendered from scratch."""
#     px = QPixmap(16, 16)
#     px.fill(Qt.transparent)
#     p  = QPainter(px)
#     p.setRenderHint(QPainter.Antialiasing, True)

#     fill  = QColor("#eef5c8")
#     out   = QColor("#8f9469")
#     line_c = QColor("#7b5d45")
#     fp = QPen(out,    1.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
#     lp = QPen(line_c, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

#     def plus(cx, cy):
#         pp = QPen(QColor("#4d8b33"), 1.4, Qt.SolidLine, Qt.RoundCap)
#         p.setPen(pp)
#         p.drawLine(cx - 2, cy, cx + 2, cy)
#         p.drawLine(cx, cy - 2, cx, cy + 2)

#     if label == "Polygon":
#         path = QPainterPath()
#         path.moveTo(3, 11); path.lineTo(5, 4); path.lineTo(12, 3)
#         path.lineTo(13, 10); path.lineTo(7, 13); path.closeSubpath()
#         p.setPen(fp); p.setBrush(fill); p.drawPath(path)
#     elif label == "Freehand":
#         path = QPainterPath()
#         path.moveTo(2, 11); path.cubicTo(5, 4, 8, 13, 14, 6)
#         p.setPen(lp); p.setBrush(Qt.NoBrush); p.drawPath(path)
#     elif label == "Auto Complete Polygon":
#         path = QPainterPath()
#         path.moveTo(3, 11); path.lineTo(5, 5); path.lineTo(11, 4)
#         path.lineTo(12, 10); path.lineTo(7, 13); path.closeSubpath()
#         p.setPen(fp); p.setBrush(fill); p.drawPath(path)
#         plus(12, 11)
#     elif label == "Auto Complete Freehand":
#         path = QPainterPath()
#         path.moveTo(2, 11); path.cubicTo(5, 4, 8, 13, 12, 8)
#         p.setPen(lp); p.setBrush(Qt.NoBrush); p.drawPath(path)
#         plus(12, 11)
#     elif label == "Line":
#         p.setPen(lp); p.drawLine(2, 11, 14, 5)
#     elif label == "Rectangle":
#         p.setPen(fp); p.setBrush(fill); p.drawRect(3, 4, 10, 8)
#     elif label == "Circle":
#         p.setPen(fp); p.setBrush(fill); p.drawEllipse(3, 3, 10, 10)
#     elif label == "Ellipse":
#         p.setPen(fp); p.setBrush(fill); p.drawEllipse(2, 4, 12, 8)
#     elif label == "Point":
#         p.setPen(QPen(QColor("#2e6d9e"), 1.0))
#         p.setBrush(QColor("#79b6ef")); p.drawEllipse(5, 5, 6, 6)
#     elif label == "Point at end of line":
#         p.setPen(lp); p.drawLine(3, 11, 11, 5)
#         p.setPen(QPen(QColor("#8f2117"), 1.0))
#         p.setBrush(QColor("#de5d4c")); p.drawEllipse(10, 4, 4, 4)
#     else:
#         p.setPen(lp); p.drawLine(2, 8, 14, 8)

#     p.end()
#     return px


# def _grid_icon():
#     """Small 3×3 grid icon for the Construction Tools header."""
#     px = QPixmap(16, 16)
#     px.fill(Qt.transparent)
#     p = QPainter(px)
#     p.setRenderHint(QPainter.Antialiasing, False)
#     p.setPen(QPen(QColor("#555"), 1.0))
#     for row in range(3):
#         for col in range(3):
#             p.drawRect(1 + col * 5, 2 + row * 5, 3, 3)
#     p.end()
#     return px


# # ══════════════════════════════════════════════════════════════════════
# #  Construction-tool definitions
# #
# #  RULES:
# #   • Only list action names that actually exist in QGIS's toolbar dump.
# #   • mShapeDigitizeToolBar is empty in this build → no __shape_*__ entries.
# #   • LineGeometry shape tools (Rectangle/Circle/Ellipse) are kept but probed
# #     at runtime in _build_tools_for_geom(); hidden if the action is missing.
# #   • "mActionStreamDigitize" is handled explicitly in _trigger().
# # ══════════════════════════════════════════════════════════════════════

# # Polygon: Polygon/Auto Complete use mActionDigitizeWithSegment to explicitly
# # switch the digitizing method away from shape mode.
# # Rectangle/Circle/Ellipse use __shape_*__ sentinels → _activate_shape_tool().
# # Freehand/Auto Complete Freehand use mActionStreamDigitize.
# _TOOLS_POLYGON = [
#     ("polygon",       "Polygon",               "mActionDigitizeWithSegment"),
#     ("rectangle",     "Rectangle",             "__shape_rectangle__"),
#     ("circle",        "Circle",                "__shape_circle__"),
#     ("ellipse",       "Ellipse",               "__shape_ellipse__"),
#     ("freehand",      "Freehand",              "mActionStreamDigitize"),
#     ("auto_poly",     "Auto Complete Polygon", "mActionDigitizeWithSegment"),
#     ("auto_freehand", "Auto Complete Freehand","mActionStreamDigitize"),
# ]

# # Line: same pattern — plain Line uses mActionDigitizeWithSegment,
# # shape tools use their own actions, freehand uses mActionStreamDigitize.
# _TOOLS_LINE = [
#     ("line",      "Line",      "mActionDigitizeWithSegment"),
#     ("rectangle", "Rectangle", "mActionDigitizeWithRectangle"),
#     ("circle",    "Circle",    "mActionDigitizeWithCircle"),
#     ("ellipse",   "Ellipse",   "mActionDigitizeWithEllipse"),
#     ("freehand",  "Freehand",  "mActionStreamDigitize"),
# ]

# # Point: straightforward
# _TOOLS_POINT = [
#     ("point",     "Point",               "mActionAddFeature"),
#     ("point_end", "Point at end of line","mActionAddFeature"),
# ]

# _TOOLS = {
#     QgsWkbTypes.PolygonGeometry: _TOOLS_POLYGON,
#     QgsWkbTypes.LineGeometry:    _TOOLS_LINE,
#     QgsWkbTypes.PointGeometry:   _TOOLS_POINT,
# }


# def _available_tools(iface, geom):
#     """Return only the tools whose backing QAction (or shape toolbar) exists.

#     Shape tools use __shape_*__ sentinels or mActionDigitizeWithRectangle /
#     Circle / Ellipse — these are shown only when mShapeDigitizeToolBar exists.

#     mActionDigitizeWithSegment is NOT a shape tool — it's the regular
#     vertex-by-vertex digitizing method. It must be probed normally.
#     """
#     mw = iface.mainWindow()
#     shape_tb_exists = mw.findChild(QToolBar, 'mShapeDigitizeToolBar') is not None

#     # Exact set of shape-mode action names (NOT including mActionDigitizeWithSegment)
#     _SHAPE_ACTIONS = {
#         "mActionDigitizeWithRectangle",
#         "mActionDigitizeWithCircle",
#         "mActionDigitizeWithEllipse",
#     }

#     result = []
#     for tid, label, action_name in _TOOLS.get(geom, []):
#         # Always-available actions — no probe needed
#         if action_name in ("mActionAddFeature", "mActionStreamDigitize",
#                            "mActionDigitizeWithSegment"):
#             result.append((tid, label, action_name))
#             continue
#         # Shape sentinel strings (__shape_*__): need shape toolbar
#         if action_name.startswith("__shape_"):
#             if shape_tb_exists:
#                 result.append((tid, label, action_name))
#             else:
#                 log.debug("Hiding shape tool '%s': mShapeDigitizeToolBar absent", label)
#             continue
#         # Direct shape actions (Rectangle/Circle/Ellipse for lines): need shape toolbar
#         if action_name in _SHAPE_ACTIONS:
#             if shape_tb_exists:
#                 result.append((tid, label, action_name))
#             else:
#                 log.debug("Hiding shape tool '%s': mShapeDigitizeToolBar absent", label)
#             continue
#         # All other direct actions: probe normally
#         act = mw.findChild(QAction, action_name)
#         if act is not None:
#             result.append((tid, label, action_name))
#         else:
#             log.debug("Hiding tool '%s': action '%s' not found", label, action_name)
#     return result


# # ══════════════════════════════════════════════════════════════════════
# #  The Panel  (exact ArcGIS Pro "Create Features" clone)
# # ══════════════════════════════════════════════════════════════════════

# class CreateFeaturesPanel(QDockWidget):

#     _HDR_BLUE = "#3e6faa"
#     _LINE_CLR = "#b8cce4"

#     def __init__(self, iface, engines=None):
#         super().__init__("Create Features", iface.mainWindow())
#         self.iface         = iface
#         self._engines      = engines or {}
#         self._sel_layer    = None
#         self._sel_field    = None
#         self._sel_code     = None
#         self._sel_tool_id  = None
#         self._all_btns     = []
#         self._tool_btns    = {}
#         self._sections     = []
#         self._tools_expanded = True
#         self._expanded_h   = 200

#         self.setObjectName("GDBCreateFeaturesPanel")
#         self.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
#         self.setMinimumWidth(280)

#         self._build_ui()
#         self.refresh()

#         QgsProject.instance().layersAdded.connect(self._on_layers_changed)
#         QgsProject.instance().layersRemoved.connect(self._on_layers_changed)

#     def set_engines(self, engines):
#         self._engines = engines
#         self.refresh()

#     # ── UI skeleton ──────────────────────────────────────────────────

#     def _build_ui(self):
#         root = QWidget()
#         root.setStyleSheet("background:#fff;")
#         root_lay = QVBoxLayout(root)
#         root_lay.setContentsMargins(0, 0, 0, 0)
#         root_lay.setSpacing(0)

#         self._splitter = QSplitter(Qt.Vertical)
#         self._splitter.setChildrenCollapsible(True)
#         self._splitter.setHandleWidth(6)
#         self._splitter.setStyleSheet(
#             "QSplitter::handle {"
#             "  background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
#             "    stop:0 #fff,stop:0.3 #ccc,stop:0.5 #b0b0b0,"
#             "    stop:0.7 #ccc,stop:1 #fff);"
#             "  height:5px;}")
#         root_lay.addWidget(self._splitter, 1)

#         # ── TOP: search bar + template list ──────────────────────────
#         top = QWidget(); top.setStyleSheet("background:#fff;")
#         top_lay = QVBoxLayout(top)
#         top_lay.setContentsMargins(0, 0, 0, 0)
#         top_lay.setSpacing(0)

#         toolbar = QHBoxLayout()
#         toolbar.setContentsMargins(4, 3, 4, 3)
#         toolbar.setSpacing(2)

#         self._btn_view      = self._make_toolbar_btn("⊞")
#         self._btn_view.setToolTip("Active Template")
#         self._btn_filter    = self._make_toolbar_btn("▾")
#         self._btn_filter.setToolTip("Filter")

#         self._search = QLineEdit()
#         self._search.setPlaceholderText("<Search>")
#         self._search.setClearButtonEnabled(True)
#         self._search.setStyleSheet(
#             "QLineEdit{"
#             "  border:1px solid #a0b8d0; background:#fff;"
#             "  padding:2px 4px; font-size:11px; min-height:20px;"
#             "}")
#         self._search.textChanged.connect(self._filter)

#         self._btn_search_dd = self._make_toolbar_btn("▾")
#         self._btn_search_dd.setToolTip("Search Options")
#         self._btn_search    = self._make_toolbar_btn("🔍")
#         self._btn_search.setToolTip("Search")
#         self._btn_settings  = self._make_toolbar_btn("⚙")
#         self._btn_settings.setToolTip("Manage Templates")

#         for w in (self._btn_view, self._btn_filter):
#             toolbar.addWidget(w)
#         toolbar.addWidget(self._search, 1)
#         for w in (self._btn_search_dd, self._btn_search, self._btn_settings):
#             toolbar.addWidget(w)
#         top_lay.addLayout(toolbar)

#         sep = QFrame()
#         sep.setFrameShape(QFrame.HLine)
#         sep.setFixedHeight(1)
#         sep.setStyleSheet("background:#c0c0c0;")
#         top_lay.addWidget(sep)

#         self._scroll = QScrollArea()
#         self._scroll.setWidgetResizable(True)
#         self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
#         self._scroll.setStyleSheet("QScrollArea{border:none;background:#fff;}")
#         self._list_w = QWidget(); self._list_w.setStyleSheet("background:#fff;")
#         self._list_lay = QVBoxLayout(self._list_w)
#         self._list_lay.setContentsMargins(0, 0, 0, 0)
#         self._list_lay.setSpacing(0)
#         self._list_lay.addStretch(1)
#         self._scroll.setWidget(self._list_w)
#         top_lay.addWidget(self._scroll, 1)

#         # ── BOTTOM: Construction Tools ────────────────────────────────
#         bottom = QWidget(); bottom.setStyleSheet("background:#fff;")
#         bottom_lay = QVBoxLayout(bottom)
#         bottom_lay.setContentsMargins(0, 0, 0, 0)
#         bottom_lay.setSpacing(0)

#         self._tools_hdr = QToolButton()
#         self._tools_hdr.setText(" Construction Tools")
#         self._tools_hdr.setIcon(QIcon(_grid_icon()))
#         self._tools_hdr.setIconSize(QSize(14, 14))
#         self._tools_hdr.setCheckable(True)
#         self._tools_hdr.setChecked(True)
#         self._tools_hdr.setArrowType(Qt.NoArrow)
#         self._tools_hdr.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
#         self._tools_hdr.setCursor(QCursor(Qt.PointingHandCursor))
#         self._tools_hdr.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
#         self._tools_hdr.setStyleSheet(
#             "QToolButton{"
#             "  background:#e8e8e8; padding:4px 6px;"
#             "  font-weight:bold; font-size:11px; color:#111;"
#             "  text-align:left;"
#             "  border-top:1px solid #b8b8b8; border-bottom:1px solid #b8b8b8;"
#             "  border-left:none; border-right:none;"
#             "}"
#             "QToolButton:hover{background:#ddd;}")
#         self._tools_hdr.toggled.connect(self._toggle_tools)
#         bottom_lay.addWidget(self._tools_hdr)

#         self._tools_w = QWidget(); self._tools_w.setStyleSheet("background:#fff;")
#         self._tools_lay = QVBoxLayout(self._tools_w)
#         self._tools_lay.setContentsMargins(6, 2, 6, 4)
#         self._tools_lay.setSpacing(0)
#         bottom_lay.addWidget(self._tools_w, 1)

#         self._splitter.addWidget(top)
#         self._splitter.addWidget(bottom)
#         self._splitter.setSizes([400, 200])
#         self.setWidget(root)

#     @staticmethod
#     def _make_toolbar_btn(text):
#         b = QToolButton()
#         b.setText(text)
#         b.setAutoRaise(True)
#         b.setFixedSize(QSize(22, 22))
#         b.setStyleSheet(
#             "QToolButton{border:none;background:transparent;font-size:12px;color:#555;padding:0;}"
#             "QToolButton:hover{background:#dde6f0;}")
#         return b

#     # ── Events ───────────────────────────────────────────────────────

#     def _on_layers_changed(self, *_):
#         self.refresh()

#     def _toggle_tools(self, expanded):
#         self._tools_expanded = expanded
#         self._tools_w.setVisible(expanded)
#         sizes = self._splitter.sizes()
#         total = sum(sizes) if sizes else 600
#         hdr_h = self._tools_hdr.sizeHint().height() + 2
#         if expanded:
#             h = max(self._expanded_h, 140)
#             self._splitter.setSizes([max(total - h, 160), h])
#         else:
#             if sizes and sizes[1] > hdr_h:
#                 self._expanded_h = sizes[1]
#             self._splitter.setSizes([max(total - hdr_h, 160), hdr_h])

#     # ── Refresh ──────────────────────────────────────────────────────

#     def _display_name(self, layer, engine=None):
#         engine = engine or self._engines.get(get_gdb_path(layer))
#         raw = get_ogr_layer_name(layer)
#         if engine and hasattr(engine, 'get_layer_display_name'):
#             raw = engine.get_layer_display_name(raw)
#         return _pretty(raw) or raw

#     @staticmethod
#     def _rank(layer):
#         n = get_ogr_layer_name(layer)
#         return (1 if n.lower().endswith('_table') else 0,
#                 1 if n == n.upper() else 0,
#                 0 if '_' in n else 1, len(n), n.lower())

#     def refresh(self):
#         # Auto-register engines for any new GDB paths
#         for lyr in QgsProject.instance().mapLayers().values():
#             if isinstance(lyr, QgsVectorLayer):
#                 gp = get_gdb_path(lyr)
#                 if gp and gp not in self._engines:
#                     self._engines[gp] = get_engine(gp)

#         # If the selected layer was removed, clear selection state to avoid
#         # accessing a deleted C++ QGIS object which would crash QGIS.
#         if self._sel_layer is not None:
#             live_ids = set(QgsProject.instance().mapLayers().keys())
#             try:
#                 still_alive = self._sel_layer.id() in live_ids
#             except RuntimeError:
#                 still_alive = False  # C++ object already deleted
#             if not still_alive:
#                 self._sel_layer   = None
#                 self._sel_field   = None
#                 self._sel_code    = None
#                 self._sel_tool_id = None

#         # Clear previous widgets
#         self._all_btns.clear()
#         self._sections.clear()
#         while self._list_lay.count() > 1:
#             w = self._list_lay.takeAt(0).widget()
#             if w:
#                 w.deleteLater()

#         # Deduplicate layers by (gdb_path, display_name)
#         uniq = {}
#         for lyr in QgsProject.instance().mapLayers().values():
#             if not isinstance(lyr, QgsVectorLayer):
#                 continue
#             if lyr.geometryType() not in (QgsWkbTypes.PointGeometry,
#                                           QgsWkbTypes.LineGeometry,
#                                           QgsWkbTypes.PolygonGeometry):
#                 continue
#             gp = get_gdb_path(lyr)
#             if not gp:
#                 continue
#             dn  = self._display_name(lyr, self._engines.get(gp))
#             key = (gp, _panel_key(dn))
#             if key not in uniq or self._rank(lyr) < self._rank(uniq[key]):
#                 uniq[key] = lyr

#         layers = sorted(
#             uniq.values(),
#             key=lambda l: self._display_name(
#                 l, self._engines.get(get_gdb_path(l))).lower())

#         for lyr in layers:
#             sec = self._make_section(lyr, self._engines.get(get_gdb_path(lyr)))
#             if sec:
#                 self._list_lay.insertWidget(self._list_lay.count() - 1, sec)
#                 self._sections.append(sec)

#         self._update_tools(
#             self._sel_layer.geometryType() if self._sel_layer else None)

#     # ── Section builder ──────────────────────────────────────────────

#     def _make_section(self, layer, engine):
#         ogr_name = get_ogr_layer_name(layer)
#         dn       = self._display_name(layer, engine)
#         cascade  = engine.get_cascade_data(ogr_name) if engine else None

#         frame = QFrame()
#         frame.setStyleSheet("QFrame{background:#fff;border:none;}")
#         frame.setProperty("display_name", dn)

#         lay = QVBoxLayout(frame)
#         lay.setContentsMargins(0, 0, 0, 0)
#         lay.setSpacing(0)

#         # Blue header + horizontal rule
#         hdr = QWidget(); hdr.setStyleSheet("background:#fff;")
#         hdr_lay = QHBoxLayout(hdr)
#         hdr_lay.setContentsMargins(8, 5, 8, 2)
#         hdr_lay.setSpacing(5)
#         lbl = QLabel(dn)
#         lbl.setStyleSheet(
#             f"color:{self._HDR_BLUE};background:transparent;padding:0;margin:0;")
#         fnt = lbl.font(); fnt.setPointSizeF(9.0); lbl.setFont(fnt)
#         lbl.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
#         hdr_lay.addWidget(lbl, 0)
#         line = QFrame(); line.setFrameShape(QFrame.HLine)
#         line.setFrameShadow(QFrame.Plain); line.setFixedHeight(1)
#         line.setStyleSheet(f"background:{self._LINE_CLR};")
#         hdr_lay.addWidget(line, 1)
#         lay.addWidget(hdr)

#         # Flow layout of template buttons
#         flow_w = QWidget(); flow_w.setStyleSheet("background:transparent;")
#         flow = _FlowLayout(); flow.setContentsMargins(12, 0, 4, 4)
#         flow_w.setLayout(flow)

#         if cascade and cascade.get('subtype_domain'):
#             items = sorted(cascade['subtype_domain'].items(), key=lambda kv: kv[1])
#             total_items = len(items)
#             for idx, (code, label) in enumerate(items):
#                 col = _subtype_color(layer, code, label, idx, total_items)
#                 btn = self._make_btn(layer, cascade['subtype_field'],
#                                      code, label, idx, col)
#                 flow.addWidget(btn)
#                 self._all_btns.append(btn)
#         else:
#             r = layer.renderer()
#             if r and isinstance(r, QgsCategorizedSymbolRenderer):
#                 cats = sorted(r.categories(),
#                               key=lambda c: c.label() or str(c.value()))
#                 total_cats = len(cats)
#                 for idx, cat in enumerate(cats):
#                     v = cat.value()
#                     if v is None or v == "":
#                         continue
#                     col = (cat.symbol().color() if cat.symbol()
#                            else _subtype_color(layer, v, cat.label(),
#                                                idx, total_cats))
#                     btn = self._make_btn(layer, r.classAttribute(), v,
#                                         cat.label() or str(v), idx, col)
#                     flow.addWidget(btn)
#                     self._all_btns.append(btn)
#             else:
#                 col = _layer_primary_color(layer)
#                 btn = self._make_btn(layer, None, None, dn, 0, col)
#                 flow.addWidget(btn)
#                 self._all_btns.append(btn)

#         lay.addWidget(flow_w)
#         return frame

#     def _make_btn(self, layer, field, code, label, index, color=None):
#         if color is None:
#             color = _subtype_color(layer, code, label, index)
#         px  = _color_swatch(color, 13, layer.geometryType())
#         btn = QToolButton()
#         btn.setText(label)
#         btn.setIcon(QIcon(px))
#         btn.setIconSize(QSize(13, 13))
#         btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
#         btn.setAutoRaise(True)
#         btn.setCheckable(True)
#         btn.setCursor(QCursor(Qt.PointingHandCursor))
#         btn.setStyleSheet(
#             "QToolButton{border:none;padding:1px 3px;font-size:11px;"
#             "  color:#111;background:transparent;}"
#             "QToolButton:hover{background:#dce8f5;}"
#             "QToolButton:checked{background:#c4d8ef;border:1px solid #90b0d4;}")
#         btn.clicked.connect(
#             lambda _, ly=layer, f=field, c=code:
#                 self._select_template(ly, f, c))
#         return btn

#     # ── Selection ────────────────────────────────────────────────────

#     def _uncheck_all(self, keep=None):
#         for b in self._all_btns:
#             if b is not keep:
#                 b.blockSignals(True)
#                 b.setChecked(False)
#                 b.blockSignals(False)

#     def _select_template(self, layer, field, code):
#         sender = self.sender()
#         self._uncheck_all(sender)

#         self._sel_layer   = layer
#         self._sel_field   = field
#         self._sel_code    = code
#         self._sel_tool_id = self._default_tool(layer.geometryType())

#         self.iface.setActiveLayer(layer)
#         if not layer.isEditable():
#             layer.startEditing()

#         self._set_template(layer, field, code)

#         # Auto-fill Code field for layers without a dependent cascade
#         gp      = get_gdb_path(layer)
#         engine  = self._engines.get(gp)
#         cascade = engine.get_cascade_data(
#             get_ogr_layer_name(layer)) if engine else None
#         has_dep_fields = bool(cascade and cascade.get('dependent_fields'))
#         if not has_dep_fields and code is not None:
#             skip = (field or '').lower()
#             for i, f in enumerate(layer.fields()):
#                 if 'code' in f.name().lower() and f.name().lower() != skip:
#                     expr = str(code) if f.isNumeric() else f"'{code}'"
#                     layer.setDefaultValueDefinition(i, QgsDefaultValue(expr))
#                     break

#         self._update_tools(layer.geometryType())
#         # toggle=False — programmatic call, never deactivates
#         if self._sel_tool_id:
#             self._activate_tool(self._sel_tool_id, toggle=False)

#     # ── Default-value template ───────────────────────────────────────

#     @staticmethod
#     def _set_template(layer, field_name, code):
#         if not field_name:
#             return
#         idx = layer.fields().indexFromName(field_name)
#         if idx < 0:
#             fl = field_name.lower()
#             for i, f in enumerate(layer.fields()):
#                 if f.name().lower() == fl:
#                     idx = i; break
#         if idx < 0:
#             log.warning("Field '%s' not found in '%s'", field_name, layer.name())
#             return
#         fld  = layer.fields().at(idx)
#         expr = str(code) if fld.isNumeric() else f"'{code}'"
#         layer.setDefaultValueDefinition(idx, QgsDefaultValue(expr))

#     # ── Digitising tools ─────────────────────────────────────────────

#     def _trigger_add(self):
#         """Activate the plain Add Feature tool.

#         GUARD: mActionAddFeature is checkable. Triggering it when already
#         checked toggles it OFF, which breaks all subsequent tool activation.
#         Only trigger if not already active.
#         """
#         a = self.iface.mainWindow().findChild(QAction, 'mActionAddFeature')
#         if a and a.isEnabled():
#             if not a.isChecked():
#                 a.trigger()
#         else:
#             act = self.iface.actionAddFeature()
#             if act and not act.isChecked():
#                 act.trigger()

#     def _deactivate_stream(self):
#         """Uncheck stream digitize. Only needed before entering shape mode."""
#         act = self.iface.mainWindow().findChild(QAction, 'mActionStreamDigitize')
#         if act and act.isChecked():
#             act.trigger()   # toggle OFF
#             QApplication.processEvents()

#     def _deactivate_shape_mode(self):
#         """Turn OFF Digitize Shape mode.

#         QGIS listens to triggered() not just toggled(), so:
#           • setChecked(False) alone  → internal QGIS state unchanged → still draws shapes
#           • setChecked(False)+trigger() → sets False, then trigger toggles back ON → wrong
#           • trigger() when checked=True → toggles to False AND fires triggered(False) → CORRECT
#         """
#         mw = self.iface.mainWindow()
#         shape_mode = mw.findChild(QAction, 'mActionDigitizeShape')
#         if shape_mode and shape_mode.isCheckable() and shape_mode.isChecked():
#             shape_mode.trigger()   # toggles OFF: checked True→False + fires triggered(False)
#             QApplication.processEvents()

#     def _find_shape_mode_action(self):
#         mw = self.iface.mainWindow()
#         return mw.findChild(QAction, 'mActionDigitizeShape')

#     # Map our shape keyword → substring to match inside QToolButton.toolTip()
#     # Ground-truth from live QGIS console output:
#     #   Index 0: '' (separator)
#     #   Index 1: 'Circular string by radius'
#     #   Index 2: 'Circle from 2 points'
#     #   Index 3: 'Ellipse from center and 2 points'
#     #   Index 4: 'Rectangle from center and a point'
#     #   Index 5: 'Regular polygon from 2 points'
#     _SHAPE_TOOLTIP_KW = {
#         "rectangle": "rectangle",
#         "circle":    "circle from",     # avoids matching 'Circular string'
#         "ellipse":   "ellipse",
#     }

#     def _activate_shape_tool(self, shape_keyword):
#         """Enter shape-digitize mode and click the correct toolbar button.

#         WHAT WAS WRONG BEFORE:
#           - All shape QActions have empty objectName AND empty text,
#             so findChild(QAction, 'mActionDigitizeWithRectangle') always
#             returned None and keyword search on action text found nothing.
#           - Fell through to 'shape mode active but shape not found' path,
#             leaving QGIS in shape mode with the LAST USED shape (Ellipse).

#         CORRECT APPROACH (confirmed from live console output):
#           1. Enter Add Feature mode.
#           2. Enter Digitize Shape sub-mode (mActionDigitizeShape).
#           3. processEvents() — synchronous, no timer.
#           4. Find QToolButton children of mShapeDigitizeToolBar by TOOLTIP
#              (the only non-empty identifying property on these buttons).
#           5. animateClick() on the matching button.

#         Returns True if shape mode entered, False if unavailable.
#         """
#         mw = self.iface.mainWindow()

#         # ── 1. Enter Add Feature ─────────────────────────────────────────
#         self._trigger_add()
#         QApplication.processEvents()

#         # ── 2. Enter Digitize Shape sub-mode ────────────────────────────
#         shape_mode = self._find_shape_mode_action()
#         if shape_mode is None:
#             log.warning("mActionDigitizeShape not found — falling back")
#             return False

#         if not shape_mode.isChecked():
#             shape_mode.trigger()   # toggles ON: checked False→True + fires triggered(True)
#             QApplication.processEvents()

#         # ── 3. Find the toolbar ──────────────────────────────────────────
#         tb = mw.findChild(QToolBar, 'mShapeDigitizeToolBar')
#         if not tb:
#             log.warning("mShapeDigitizeToolBar not found")
#             return True  # shape mode is on at least

#         if not tb.isVisible():
#             tb.setVisible(True)
#             QApplication.processEvents()

#         # ── 4. Match by tooltip (objectName & text are both empty) ───────
#         kw = self._SHAPE_TOOLTIP_KW.get(shape_keyword, shape_keyword).lower()
#         buttons = tb.findChildren(QToolButton)
#         for btn in buttons:
#             tip = (btn.toolTip() or '').lower()
#             if kw in tip:
#                 btn.animateClick()
#                 log.debug("Shape '%s' activated via tooltip '%s'", shape_keyword, btn.toolTip())
#                 return True

#         log.warning("Shape '%s' button not found by tooltip (kw='%s')", shape_keyword, kw)
#         return True

#     def _trigger(self, action_name):
#         """Activate a construction tool by action name or sentinel.

#         QGIS DIGITIZING METHOD ACTIONS are mutually exclusive (same QActionGroup):
#           mActionDigitizeWithSegment → regular vertex-by-vertex
#           mActionDigitizeShape       → shape sub-mode (rect/circle/ellipse)
#           mActionStreamDigitize      → freehand/stream
#           mActionDigitizeWithCurve   → curve digitizing

#         Triggering any one of these automatically unchecks the others — QGIS
#         handles this internally. We do NOT need to manually deactivate shape
#         mode before triggering segment/stream tools. Trying to do so manually
#         causes race conditions and double-toggling bugs.

#         The only exception is shape tools (__shape_*__): we must explicitly
#         enter shape mode AND then select the specific shape button.
#         """
#         mw = self.iface.mainWindow()

#         if self._sel_layer:
#             self.iface.setActiveLayer(self._sel_layer)
#             if not self._sel_layer.isEditable():
#                 self._sel_layer.startEditing()
#             QApplication.processEvents()

#         # ── Shape sentinel strings (__shape_*__) ────────────────────────
#         _SHAPE_KW = {
#             "__shape_rectangle__": "rectangle",
#             "__shape_circle__":    "circle",
#             "__shape_ellipse__":   "ellipse",
#         }
#         if action_name in _SHAPE_KW:
#             if not self._activate_shape_tool(_SHAPE_KW[action_name]):
#                 self._trigger_add()
#             return

#         # ── Regular segment digitizing: Polygon / Auto Complete Polygon ──
#         # Step 1: trigger mActionAddFeature (enables feature creation)
#         # Step 2: trigger mActionDigitizeWithSegment (sets drawing method)
#         # QGIS mutual exclusivity automatically turns shape mode OFF.
#         # GUARD: if already checked, do NOT trigger again — triggering a
#         # checked action in QGIS toggles it OFF, leaving no method active,
#         # which causes QGIS to fall back to the previous mode (e.g. stream).
#         if action_name == "mActionDigitizeWithSegment":
#             self._trigger_add()
#             QApplication.processEvents()
#             a = mw.findChild(QAction, 'mActionDigitizeWithSegment')
#             if a and a.isEnabled() and not a.isChecked():
#                 a.trigger()
#             return

#         # ── Stream / freehand ───────────────────────────────────────────
#         # mActionStreamDigitize is also in the exclusive group — triggering
#         # it automatically exits shape mode without any manual intervention.
#         if action_name == "mActionStreamDigitize":
#             self._trigger_add()
#             QApplication.processEvents()
#             act = mw.findChild(QAction, 'mActionStreamDigitize')
#             if act and act.isEnabled():
#                 if not act.isChecked():
#                     act.trigger()
#             else:
#                 log.warning("mActionStreamDigitize unavailable — falling back")
#                 self._trigger_add()
#             return

#         # ── Everything else ──────────────────────────────────────────────
#         a = mw.findChild(QAction, action_name)
#         if a and a.isEnabled():
#             a.trigger()
#         else:
#             log.warning("Action '%s' unavailable — falling back", action_name)
#             self._trigger_add()

#     def _default_tool(self, geom):
#         """Return the first available tool ID for this geometry type."""
#         available = _available_tools(self.iface, geom)
#         return available[0][0] if available else None

#     @staticmethod
#     def _tool_action(geom, tid):
#         for cid, _, act in _TOOLS.get(geom, []):
#             if cid == tid:
#                 return act
#         return None

#     def _activate_tool(self, tid, toggle=True):
#         """Activate a construction tool by ID.

#         toggle=True  → clicking the already-active tool deactivates it (user click)
#         toggle=False → always activate, never deactivate (programmatic call)
#         """
#         if toggle and self._sel_tool_id == tid:
#             # User clicked the active tool — deactivate it
#             self._sel_tool_id = None
#             for btn in self._tool_btns.values():
#                 btn.blockSignals(True)
#                 btn.setChecked(False)
#                 btn.blockSignals(False)
#             self._deactivate_stream()
#             return

#         self._sel_tool_id = tid
#         for name, btn in self._tool_btns.items():
#             btn.blockSignals(True)
#             btn.setChecked(name == tid)
#             btn.blockSignals(False)

#         self._deactivate_stream()

#         geom = self._sel_layer.geometryType() if self._sel_layer else None
#         act  = self._tool_action(geom, tid)
#         if act:
#             self._trigger(act)
#         else:
#             self._trigger_add()

#     # ── Construction Tools list ──────────────────────────────────────

#     def _update_tools(self, geom):
#         """Rebuild the Construction Tools list for the given geometry type.
#         Only shows tools that are actually available in this QGIS build."""
#         while self._tools_lay.count():
#             w = self._tools_lay.takeAt(0).widget()
#             if w:
#                 w.deleteLater()
#         self._tool_btns = {}

#         if geom is None:
#             lbl = QLabel("  Select a feature template above")
#             lbl.setStyleSheet(
#                 "color:#999;font-size:11px;padding:6px;background:#fff;")
#             self._tools_lay.addWidget(lbl)
#             self._tools_lay.addStretch(1)
#             return

#         # Only build buttons for tools whose actions actually exist
#         tools = _available_tools(self.iface, geom)
#         ids   = [t[0] for t in tools]
#         if tools and self._sel_tool_id not in ids:
#             self._sel_tool_id = tools[0][0]

#         for tid, label, _ in tools:
#             btn = QToolButton()
#             btn.setText(label)
#             btn.setIcon(QIcon(_tool_icon(label)))
#             btn.setIconSize(QSize(16, 16))
#             btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
#             btn.setAutoRaise(False)
#             btn.setCheckable(True)
#             btn.setChecked(tid == self._sel_tool_id)
#             btn.setCursor(QCursor(Qt.PointingHandCursor))
#             btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
#             btn.setStyleSheet(
#                 "QToolButton{"
#                 "  border:1px solid transparent; padding:3px 8px;"
#                 "  min-height:22px; font-size:11px; text-align:left;"
#                 "  background:#fff; color:#111;"
#                 "}"
#                 "QToolButton:hover{background:#e5ecf4;}"
#                 "QToolButton:checked{background:#dce6f0;border-color:#b0c4de;}")
#             btn.clicked.connect(lambda _, t=tid: self._activate_tool(t, toggle=True))
#             self._tools_lay.addWidget(btn)
#             self._tool_btns[tid] = btn

#         self._tools_lay.addStretch(1)

#     # ── Filter ───────────────────────────────────────────────────────

#     def _filter(self, text=None):
#         q = (text or '').strip().lower()
#         for sec in self._sections:
#             if not q:
#                 sec.setVisible(True)
#                 for b in sec.findChildren(QToolButton):
#                     b.setVisible(True)
#                 continue
#             nm      = str(sec.property("display_name") or '').lower()
#             nm_hit  = q in nm
#             any_btn = False
#             for b in sec.findChildren(QToolButton):
#                 vis = nm_hit or q in b.text().lower()
#                 b.setVisible(vis)
#                 if vis:
#                     any_btn = True
#             sec.setVisible(nm_hit or any_btn)

#     # ── Cleanup ──────────────────────────────────────────────────────

#     def closeEvent(self, event):
#         try:
#             QgsProject.instance().layersAdded.disconnect(self._on_layers_changed)
#             QgsProject.instance().layersRemoved.disconnect(self._on_layers_changed)
#         except (TypeError, RuntimeError):
#             pass
#         super().closeEvent(event)


"""
create_features_panel.py  --  ArcGIS-style Create Features panel for QGIS
Exact clone of the ArcGIS Pro 'Create Features' dockable panel.

Key design decisions:
  - Polygon/AutoComplete → mActionDigitizeWithSegment (not mActionAddFeature)
  - Rectangle/Circle/Ellipse → __shape_*__ sentinels → _activate_shape_tool()
    which enters mActionDigitizeShape mode and clicks the correct toolbar
    button by TOOLTIP (objectName and text are both empty in this QGIS build)
  - Freehand/AutoComplete Freehand → mActionStreamDigitize
  - mActionDigitizeWithSegment / mActionDigitizeShape / mActionStreamDigitize
    are mutually exclusive (QActionGroup) — triggering one auto-unchecks others
  - _trigger_add() and all method-switch triggers are guarded with isChecked()
    to prevent double-toggle (checked → trigger → unchecked → broken state)
  - refresh() clears _sel_layer if the layer was removed to prevent C++ crash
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
    QColor, QCursor, QIcon, QPainter, QPainterPath, QPen, QPixmap,
)
from qgis.core import (
    QgsCategorizedSymbolRenderer, QgsDefaultValue, QgsProject,
    QgsSingleSymbolRenderer, QgsVectorLayer, QgsWkbTypes, Qgis,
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
        self._uniform  = uniform
        self._items    = []

    def addItem(self, item):       self._items.append(item)
    def count(self):               return len(self._items)
    def itemAt(self, index):       return self._items[index] if 0 <= index < len(self._items) else None
    def takeAt(self, index):       return self._items.pop(index) if 0 <= index < len(self._items) else None
    def expandingDirections(self): return Qt.Orientations()
    def hasHeightForWidth(self):   return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):    return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for item in self._items:
            s = s.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect, test_only):
        m   = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        if not self._items:
            return 0
        cell_w = (max(it.sizeHint().width() for it in self._items)
                  if self._uniform and len(self._items) > 1 else 0)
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
            x    += w + self._hspacing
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
    """Get color from QGIS symbology, or generate unique HSL colors for subtypes."""
    r = layer.renderer()
    if r and isinstance(r, QgsCategorizedSymbolRenderer):
        cs = _norm(code)
        cl = (label or '').strip().lower()
        for cat in r.categories():
            v = cat.value()
            if v is not None and _norm(v) == cs and cat.symbol():
                return cat.symbol().color()
        if cl:
            for cat in r.categories():
                if (cat.label() or '').strip().lower() == cl and cat.symbol():
                    return cat.symbol().color()
    if total > 1:
        hue = (index * 360 // total) % 360
        return QColor.fromHsl(hue, 120, 180)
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
    p  = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing, True)
    c      = color if isinstance(color, QColor) else QColor(color)
    border = QPen(c.darker(160), 1.2)

    if geom_type == QgsWkbTypes.PolygonGeometry:
        p.setPen(border); p.setBrush(c)
        p.drawRect(1, 1, size - 3, size - 3)
    elif geom_type == QgsWkbTypes.LineGeometry:
        pen = QPen(c.darker(120), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.drawLine(1, size - 2, size // 3, size // 3)
        p.drawLine(size // 3, size // 3, 2 * size // 3, 2 * size // 3)
        p.drawLine(2 * size // 3, 2 * size // 3, size - 2, 2)
    elif geom_type == QgsWkbTypes.PointGeometry:
        p.setPen(border); p.setBrush(c)
        p.drawEllipse(2, 2, size - 4, size - 4)
    else:
        p.setPen(border); p.setBrush(c)
        p.drawRect(1, 1, size - 3, size - 3)

    p.end()
    return px


def _tool_icon(label):
    """ArcGIS-style construction-tool icons rendered from scratch."""
    px = QPixmap(16, 16)
    px.fill(Qt.transparent)
    p  = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing, True)

    fill  = QColor("#eef5c8")
    out   = QColor("#8f9469")
    line_c = QColor("#7b5d45")
    fp = QPen(out,    1.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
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
    elif label == "Ortho Polygon":
        path = QPainterPath()
        path.moveTo(3, 12); path.lineTo(3, 5); path.lineTo(9, 5)
        path.lineTo(9, 9); path.lineTo(13, 9); path.lineTo(13, 12)
        path.closeSubpath()
        p.setPen(QPen(QColor("#a64b00"), 1.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(QColor("#f3ddb8"))
        p.drawPath(path)
        p.setPen(QPen(QColor("#a64b00"), 1.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(9, 5, 9, 8)
        p.drawLine(9, 9, 12, 9)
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
    elif label == "Rectangle":
        p.setPen(fp); p.setBrush(fill); p.drawRect(3, 4, 10, 8)
    elif label == "Circle":
        p.setPen(fp); p.setBrush(fill); p.drawEllipse(3, 3, 10, 10)
    elif label == "Ellipse":
        p.setPen(fp); p.setBrush(fill); p.drawEllipse(2, 4, 12, 8)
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
    """Small 3×3 grid icon for the Construction Tools header."""
    px = QPixmap(16, 16)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing, False)
    p.setPen(QPen(QColor("#555"), 1.0))
    for row in range(3):
        for col in range(3):
            p.drawRect(1 + col * 5, 2 + row * 5, 3, 3)
    p.end()
    return px


# ══════════════════════════════════════════════════════════════════════
#  Construction-tool definitions
#
#  RULES:
#   • Only list action names that actually exist in QGIS's toolbar dump.
#   • mShapeDigitizeToolBar is empty in this build → no __shape_*__ entries.
#   • LineGeometry shape tools (Rectangle/Circle/Ellipse) are kept but probed
#     at runtime in _build_tools_for_geom(); hidden if the action is missing.
#   • "mActionStreamDigitize" is handled explicitly in _trigger().
# ══════════════════════════════════════════════════════════════════════

# Polygon: Polygon/Auto Complete use mActionDigitizeWithSegment to explicitly
# switch the digitizing method away from shape mode.
# Rectangle/Circle/Ellipse use __shape_*__ sentinels → _activate_shape_tool().
# Freehand/Auto Complete Freehand use mActionStreamDigitize.
_TOOLS_POLYGON = [
    ("polygon",       "Polygon",               "mActionDigitizeWithSegment"),
    ("ortho_polygon", "Ortho Polygon",         "__ortho_polygon__"),
    ("rectangle",     "Rectangle",             "__shape_rectangle__"),
    ("circle",        "Circle",                "__shape_circle__"),
    ("ellipse",       "Ellipse",               "__shape_ellipse__"),
    ("freehand",      "Freehand",              "mActionStreamDigitize"),
    ("auto_poly",     "Auto Complete Polygon", "mActionDigitizeWithSegment"),
    ("auto_freehand", "Auto Complete Freehand","mActionStreamDigitize"),
]

# Line: same pattern — plain Line uses mActionDigitizeWithSegment,
# shape tools use their own actions, freehand uses mActionStreamDigitize.
_TOOLS_LINE = [
    ("line",      "Line",      "mActionDigitizeWithSegment"),
    ("rectangle", "Rectangle", "mActionDigitizeWithRectangle"),
    ("circle",    "Circle",    "mActionDigitizeWithCircle"),
    ("ellipse",   "Ellipse",   "mActionDigitizeWithEllipse"),
    ("freehand",  "Freehand",  "mActionStreamDigitize"),
]

# Point: straightforward
_TOOLS_POINT = [
    ("point",     "Point",               "mActionAddFeature"),
    ("point_end", "Point at end of line","mActionAddFeature"),
]

_TOOLS = {
    QgsWkbTypes.PolygonGeometry: _TOOLS_POLYGON,
    QgsWkbTypes.LineGeometry:    _TOOLS_LINE,
    QgsWkbTypes.PointGeometry:   _TOOLS_POINT,
}


def _available_tools(iface, geom):
    """Return only the tools whose backing QAction (or shape toolbar) exists.

    Shape tools use __shape_*__ sentinels or mActionDigitizeWithRectangle /
    Circle / Ellipse — these are shown only when mShapeDigitizeToolBar exists.

    mActionDigitizeWithSegment is NOT a shape tool — it's the regular
    vertex-by-vertex digitizing method. It must be probed normally.
    """
    mw = iface.mainWindow()
    shape_tb_exists = mw.findChild(QToolBar, 'mShapeDigitizeToolBar') is not None

    # Exact set of shape-mode action names (NOT including mActionDigitizeWithSegment)
    _SHAPE_ACTIONS = {
        "mActionDigitizeWithRectangle",
        "mActionDigitizeWithCircle",
        "mActionDigitizeWithEllipse",
    }

    result = []
    for tid, label, action_name in _TOOLS.get(geom, []):
        # Always-available actions — no probe needed
        if action_name in ("mActionAddFeature", "mActionStreamDigitize",
                           "mActionDigitizeWithSegment"):
            result.append((tid, label, action_name))
            continue
        if action_name == "__ortho_polygon__":
            result.append((tid, label, action_name))
            continue
        # Shape sentinel strings (__shape_*__): need shape toolbar
        if action_name.startswith("__shape_"):
            if shape_tb_exists:
                result.append((tid, label, action_name))
            else:
                log.debug("Hiding shape tool '%s': mShapeDigitizeToolBar absent", label)
            continue
        # Direct shape actions (Rectangle/Circle/Ellipse for lines): need shape toolbar
        if action_name in _SHAPE_ACTIONS:
            if shape_tb_exists:
                result.append((tid, label, action_name))
            else:
                log.debug("Hiding shape tool '%s': mShapeDigitizeToolBar absent", label)
            continue
        # All other direct actions: probe normally
        act = mw.findChild(QAction, action_name)
        if act is not None:
            result.append((tid, label, action_name))
        else:
            log.debug("Hiding tool '%s': action '%s' not found", label, action_name)
    return result


# ══════════════════════════════════════════════════════════════════════
#  The Panel  (exact ArcGIS Pro "Create Features" clone)
# ══════════════════════════════════════════════════════════════════════

class CreateFeaturesPanel(QDockWidget):

    _HDR_BLUE = "#3e6faa"
    _LINE_CLR = "#b8cce4"

    def __init__(self, iface, engines=None):
        super().__init__("Create Features", iface.mainWindow())
        self.iface         = iface
        self._engines      = engines or {}
        self._sel_layer    = None
        self._sel_field    = None
        self._sel_code     = None
        self._sel_tool_id  = None
        self._custom_map_tool = None
        self._all_btns     = []
        self._tool_btns    = {}
        self._sections     = []
        self._tools_expanded = True
        self._expanded_h   = 200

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
            "  background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            "    stop:0 #fff,stop:0.3 #ccc,stop:0.5 #b0b0b0,"
            "    stop:0.7 #ccc,stop:1 #fff);"
            "  height:5px;}")
        root_lay.addWidget(self._splitter, 1)

        # ── TOP: search bar + template list ──────────────────────────
        top = QWidget(); top.setStyleSheet("background:#fff;")
        top_lay = QVBoxLayout(top)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(0)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(4, 3, 4, 3)
        toolbar.setSpacing(2)

        self._btn_view      = self._make_toolbar_btn("⊞")
        self._btn_view.setToolTip("Active Template")
        self._btn_filter    = self._make_toolbar_btn("▾")
        self._btn_filter.setToolTip("Filter")

        self._search = QLineEdit()
        self._search.setPlaceholderText("<Search>")
        self._search.setClearButtonEnabled(True)
        self._search.setStyleSheet(
            "QLineEdit{"
            "  border:1px solid #a0b8d0; background:#fff;"
            "  padding:2px 4px; font-size:11px; min-height:20px;"
            "}")
        self._search.textChanged.connect(self._filter)

        self._btn_search_dd = self._make_toolbar_btn("▾")
        self._btn_search_dd.setToolTip("Search Options")
        self._btn_search    = self._make_toolbar_btn("🔍")
        self._btn_search.setToolTip("Search")
        self._btn_settings  = self._make_toolbar_btn("⚙")
        self._btn_settings.setToolTip("Manage Templates")

        for w in (self._btn_view, self._btn_filter):
            toolbar.addWidget(w)
        toolbar.addWidget(self._search, 1)
        for w in (self._btn_search_dd, self._btn_search, self._btn_settings):
            toolbar.addWidget(w)
        top_lay.addLayout(toolbar)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet("background:#c0c0c0;")
        top_lay.addWidget(sep)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea{border:none;background:#fff;}")
        self._list_w = QWidget(); self._list_w.setStyleSheet("background:#fff;")
        self._list_lay = QVBoxLayout(self._list_w)
        self._list_lay.setContentsMargins(0, 0, 0, 0)
        self._list_lay.setSpacing(0)
        self._list_lay.addStretch(1)
        self._scroll.setWidget(self._list_w)
        top_lay.addWidget(self._scroll, 1)

        # ── BOTTOM: Construction Tools ────────────────────────────────
        bottom = QWidget(); bottom.setStyleSheet("background:#fff;")
        bottom_lay = QVBoxLayout(bottom)
        bottom_lay.setContentsMargins(0, 0, 0, 0)
        bottom_lay.setSpacing(0)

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
            "QToolButton{"
            "  background:#e8e8e8; padding:4px 6px;"
            "  font-weight:bold; font-size:11px; color:#111;"
            "  text-align:left;"
            "  border-top:1px solid #b8b8b8; border-bottom:1px solid #b8b8b8;"
            "  border-left:none; border-right:none;"
            "}"
            "QToolButton:hover{background:#ddd;}")
        self._tools_hdr.toggled.connect(self._toggle_tools)
        bottom_lay.addWidget(self._tools_hdr)

        self._tools_w = QWidget(); self._tools_w.setStyleSheet("background:#fff;")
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
            "QToolButton{border:none;background:transparent;font-size:12px;color:#555;padding:0;}"
            "QToolButton:hover{background:#dde6f0;}")
        return b

    # ── Events ───────────────────────────────────────────────────────

    def _on_layers_changed(self, *_):
        if self._custom_map_tool is not None:
            layer = getattr(self._custom_map_tool, "layer", None)
            alive = False
            if layer is not None:
                try:
                    alive = QgsProject.instance().mapLayer(layer.id()) is not None
                except RuntimeError:
                    alive = False
            if not alive:
                self._deactivate_custom_tool()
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
        return (1 if n.lower().endswith('_table') else 0,
                1 if n == n.upper() else 0,
                0 if '_' in n else 1, len(n), n.lower())

    @staticmethod
    def _layer_group_key(layer):
        gp = get_gdb_path(layer)
        if gp:
            return gp
        try:
            src = layer.dataProvider().dataSourceUri().split('|')[0].strip()
            if src:
                return src
        except Exception:
            pass
        try:
            return f"layer:{layer.id()}"
        except Exception:
            return f"layer:{id(layer)}"

    def _ensure_layer_editable(self, layer, action="edit this layer"):
        if layer is None:
            return False
        if layer.isEditable():
            return True
        try:
            if layer.startEditing():
                return True
        except Exception:
            pass
        self.iface.messageBar().pushMessage(
            "Create Features",
            f"\"{layer.name()}\" cannot enter edit mode, so the plugin cannot {action}.",
            level=Qgis.Warning, duration=5)
        return False

    def refresh(self):
        # Auto-register engines for any new GDB paths
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsVectorLayer):
                gp = get_gdb_path(lyr)
                if gp and gp not in self._engines:
                    self._engines[gp] = get_engine(gp)

        # If the selected layer was removed, clear selection state to avoid
        # accessing a deleted C++ QGIS object which would crash QGIS.
        if self._sel_layer is not None:
            live_ids = set(QgsProject.instance().mapLayers().keys())
            try:
                still_alive = self._sel_layer.id() in live_ids
            except RuntimeError:
                still_alive = False  # C++ object already deleted
            if not still_alive:
                self._deactivate_custom_tool()
                self._sel_layer   = None
                self._sel_field   = None
                self._sel_code    = None
                self._sel_tool_id = None

        # Clear previous widgets
        self._all_btns.clear()
        self._sections.clear()
        while self._list_lay.count() > 1:
            w = self._list_lay.takeAt(0).widget()
            if w:
                w.deleteLater()

        # Deduplicate layers by source + display name so GDB and non-GDB
        # vector layers can all appear in the panel.
        uniq = {}
        for lyr in QgsProject.instance().mapLayers().values():
            if not isinstance(lyr, QgsVectorLayer):
                continue
            if lyr.geometryType() not in (QgsWkbTypes.PointGeometry,
                                          QgsWkbTypes.LineGeometry,
                                          QgsWkbTypes.PolygonGeometry):
                continue
            gp = get_gdb_path(lyr)
            dn  = self._display_name(lyr, self._engines.get(gp))
            key = (self._layer_group_key(lyr), _panel_key(dn))
            if key not in uniq or self._rank(lyr) < self._rank(uniq[key]):
                uniq[key] = lyr

        layers = sorted(
            uniq.values(),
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
        ogr_name = get_ogr_layer_name(layer)
        dn       = self._display_name(layer, engine)
        cascade  = engine.get_cascade_data(ogr_name) if engine else None

        frame = QFrame()
        frame.setStyleSheet("QFrame{background:#fff;border:none;}")
        frame.setProperty("display_name", dn)

        lay = QVBoxLayout(frame)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Blue header + horizontal rule
        hdr = QWidget(); hdr.setStyleSheet("background:#fff;")
        hdr_lay = QHBoxLayout(hdr)
        hdr_lay.setContentsMargins(8, 5, 8, 2)
        hdr_lay.setSpacing(5)
        lbl = QLabel(dn)
        lbl.setStyleSheet(
            f"color:{self._HDR_BLUE};background:transparent;padding:0;margin:0;")
        fnt = lbl.font(); fnt.setPointSizeF(9.0); lbl.setFont(fnt)
        lbl.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        hdr_lay.addWidget(lbl, 0)
        line = QFrame(); line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Plain); line.setFixedHeight(1)
        line.setStyleSheet(f"background:{self._LINE_CLR};")
        hdr_lay.addWidget(line, 1)
        lay.addWidget(hdr)

        # Flow layout of template buttons
        flow_w = QWidget(); flow_w.setStyleSheet("background:transparent;")
        flow = _FlowLayout(); flow.setContentsMargins(12, 0, 4, 4)
        flow_w.setLayout(flow)

        if cascade and cascade.get('subtype_domain'):
            items = sorted(cascade['subtype_domain'].items(), key=lambda kv: kv[1])
            total_items = len(items)
            for idx, (code, label) in enumerate(items):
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
                    col = (cat.symbol().color() if cat.symbol()
                           else _subtype_color(layer, v, cat.label(),
                                               idx, total_cats))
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
        px  = _color_swatch(color, 13, layer.geometryType())
        btn = QToolButton()
        btn.setText(label)
        btn.setIcon(QIcon(px))
        btn.setIconSize(QSize(13, 13))
        btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        btn.setAutoRaise(True)
        btn.setCheckable(True)
        btn.setCursor(QCursor(Qt.PointingHandCursor))
        btn.setStyleSheet(
            "QToolButton{border:none;padding:1px 3px;font-size:11px;"
            "  color:#111;background:transparent;}"
            "QToolButton:hover{background:#dce8f5;}"
            "QToolButton:checked{background:#c4d8ef;border:1px solid #90b0d4;}")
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

        self.iface.setActiveLayer(layer)
        if not self._ensure_layer_editable(layer, "start digitizing on it"):
            if sender is not None:
                sender.blockSignals(True)
                sender.setChecked(False)
                sender.blockSignals(False)
            return

        self._sel_layer   = layer
        self._sel_field   = field
        self._sel_code    = code
        self._sel_tool_id = self._default_tool(layer.geometryType())

        self._set_template(layer, field, code)

        # Auto-fill Code field for layers without a dependent cascade
        gp      = get_gdb_path(layer)
        engine  = self._engines.get(gp)
        cascade = engine.get_cascade_data(
            get_ogr_layer_name(layer)) if engine else None
        has_dep_fields = bool(cascade and cascade.get('dependent_fields'))
        if not has_dep_fields and code is not None:
            skip = (field or '').lower()
            code_fields = [
                (i, f) for i, f in enumerate(layer.fields())
                if 'code' in f.name().lower() and f.name().lower() != skip
            ]
            if len(code_fields) == 1:
                i, f = code_fields[0]
                if f.isNumeric():
                    try:
                        expr = str(int(float(str(code))))
                    except (ValueError, TypeError):
                        expr = f"'{code}'"
                else:
                    expr = f"'{code}'"
                layer.setDefaultValueDefinition(i, QgsDefaultValue(expr))

        self._update_tools(layer.geometryType())
        # toggle=False — programmatic call, never deactivates
        if self._sel_tool_id:
            self._activate_tool(self._sel_tool_id, toggle=False)

    # ── Default-value template ───────────────────────────────────────

    @staticmethod
    def _set_template(layer, field_name, code):
        """Set QgsDefaultValue on the subtype field so new features inherit
        the selected template's code.

        TYPE CONSISTENCY RULE — must match how configure_layer builds the ValueMap:
          • Numeric field (Integer subtype code like 2):
              expr = str(int(code)) e.g. "2" → evaluates to int 2
              ValueMap stores int 2  →  MATCH ✓
          • String field (alphanumeric code like "A0"):
              expr = f"'{code}'"  e.g. "'A0'" → evaluates to str "A0"
              ValueMap stores str "A0"  →  MATCH ✓

        WRONG approach (always string expression):
          expr = f"'{code}'"  → str "2" → QGIS converts to int 2 when storing
          in Integer field → ValueMap has int 2 → comparison fails → "(2)" shown.
        """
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
        if fld.isNumeric():
            try:
                expr = str(int(float(str(code))))   # "2" → evaluates to int 2
            except (ValueError, TypeError):
                expr = f"'{code}'"                  # non-numeric code in numeric field
        else:
            expr = f"'{code}'"                      # "'A0'" → evaluates to str "A0"
        layer.setDefaultValueDefinition(idx, QgsDefaultValue(expr))

    # ── Digitising tools ─────────────────────────────────────────────

    def _trigger_add(self):
        """Activate the plain Add Feature tool.

        GUARD: mActionAddFeature is checkable. Triggering it when already
        checked toggles it OFF, which breaks all subsequent tool activation.
        Only trigger if not already active.
        """
        a = self.iface.mainWindow().findChild(QAction, 'mActionAddFeature')
        if a and a.isEnabled():
            if not a.isChecked():
                a.trigger()
        else:
            act = self.iface.actionAddFeature()
            if act and not act.isChecked():
                act.trigger()

    def _deactivate_stream(self):
        """Uncheck stream digitize. Only needed before entering shape mode."""
        act = self.iface.mainWindow().findChild(QAction, 'mActionStreamDigitize')
        if act and act.isChecked():
            act.trigger()   # toggle OFF
            QApplication.processEvents()

    def _deactivate_shape_mode(self):
        """Turn OFF Digitize Shape mode.

        QGIS listens to triggered() not just toggled(), so:
          • setChecked(False) alone  → internal QGIS state unchanged → still draws shapes
          • setChecked(False)+trigger() → sets False, then trigger toggles back ON → wrong
          • trigger() when checked=True → toggles to False AND fires triggered(False) → CORRECT
        """
        mw = self.iface.mainWindow()
        shape_mode = mw.findChild(QAction, 'mActionDigitizeShape')
        if shape_mode and shape_mode.isCheckable() and shape_mode.isChecked():
            shape_mode.trigger()   # toggles OFF: checked True→False + fires triggered(False)
            QApplication.processEvents()

    def _find_shape_mode_action(self):
        mw = self.iface.mainWindow()
        return mw.findChild(QAction, 'mActionDigitizeShape')

    def _on_custom_tool_deactivated(self):
        self._custom_map_tool = None

    def _deactivate_custom_tool(self):
        tool = self._custom_map_tool
        if tool is None:
            return
        self._custom_map_tool = None
        canvas = self.iface.mapCanvas()
        try:
            if canvas.mapTool() is tool:
                canvas.unsetMapTool(tool)
        except (RuntimeError, AttributeError):
            pass

    def _activate_ortho_tool(self):
        layer = self._sel_layer
        if layer is None or layer.geometryType() != QgsWkbTypes.PolygonGeometry:
            return False

        self.iface.setActiveLayer(layer)
        if not self._ensure_layer_editable(layer, "start Ortho Polygon digitizing"):
            return False

        self._deactivate_stream()
        self._deactivate_shape_mode()
        self._deactivate_custom_tool()

        try:
            from .ortho_polygon_tool import OrthogonalPolygonTool
            tool = OrthogonalPolygonTool(self.iface.mapCanvas(), layer, self.iface)
        except Exception:
            log.exception("Failed to activate Ortho Polygon tool")
            return False

        tool.deactivated.connect(self._on_custom_tool_deactivated)
        self._custom_map_tool = tool
        self.iface.mapCanvas().setMapTool(tool)
        return True

    # Map our shape keyword → substring to match inside QToolButton.toolTip()
    # Ground-truth from live QGIS console output:
    #   Index 0: '' (separator)
    #   Index 1: 'Circular string by radius'
    #   Index 2: 'Circle from 2 points'
    #   Index 3: 'Ellipse from center and 2 points'
    #   Index 4: 'Rectangle from center and a point'
    #   Index 5: 'Regular polygon from 2 points'
    _SHAPE_TOOLTIP_KW = {
        "rectangle": "rectangle",
        "circle":    "circle from",     # avoids matching 'Circular string'
        "ellipse":   "ellipse",
    }

    def _activate_shape_tool(self, shape_keyword):
        """Enter shape-digitize mode and click the correct toolbar button.

        WHAT WAS WRONG BEFORE:
          - All shape QActions have empty objectName AND empty text,
            so findChild(QAction, 'mActionDigitizeWithRectangle') always
            returned None and keyword search on action text found nothing.
          - Fell through to 'shape mode active but shape not found' path,
            leaving QGIS in shape mode with the LAST USED shape (Ellipse).

        CORRECT APPROACH (confirmed from live console output):
          1. Enter Add Feature mode.
          2. Enter Digitize Shape sub-mode (mActionDigitizeShape).
          3. processEvents() — synchronous, no timer.
          4. Find QToolButton children of mShapeDigitizeToolBar by TOOLTIP
             (the only non-empty identifying property on these buttons).
          5. animateClick() on the matching button.

        Returns True if shape mode entered, False if unavailable.
        """
        mw = self.iface.mainWindow()

        # ── 1. Enter Add Feature ─────────────────────────────────────────
        self._trigger_add()
        QApplication.processEvents()

        # ── 2. Enter Digitize Shape sub-mode ────────────────────────────
        shape_mode = self._find_shape_mode_action()
        if shape_mode is None:
            log.warning("mActionDigitizeShape not found — falling back")
            return False

        if not shape_mode.isChecked():
            shape_mode.trigger()   # toggles ON: checked False→True + fires triggered(True)
            QApplication.processEvents()

        # ── 3. Find the toolbar ──────────────────────────────────────────
        tb = mw.findChild(QToolBar, 'mShapeDigitizeToolBar')
        if not tb:
            log.warning("mShapeDigitizeToolBar not found")
            return True  # shape mode is on at least

        if not tb.isVisible():
            tb.setVisible(True)
            QApplication.processEvents()

        # ── 4. Match by tooltip (objectName & text are both empty) ───────
        kw = self._SHAPE_TOOLTIP_KW.get(shape_keyword, shape_keyword).lower()
        buttons = tb.findChildren(QToolButton)
        for btn in buttons:
            tip = (btn.toolTip() or '').lower()
            if kw in tip:
                btn.animateClick()
                log.debug("Shape '%s' activated via tooltip '%s'", shape_keyword, btn.toolTip())
                return True

        log.warning("Shape '%s' button not found by tooltip (kw='%s')", shape_keyword, kw)
        return True

    def _trigger(self, action_name):
        """Activate a construction tool by action name or sentinel.

        QGIS DIGITIZING METHOD ACTIONS are mutually exclusive (same QActionGroup):
          mActionDigitizeWithSegment → regular vertex-by-vertex
          mActionDigitizeShape       → shape sub-mode (rect/circle/ellipse)
          mActionStreamDigitize      → freehand/stream
          mActionDigitizeWithCurve   → curve digitizing

        Triggering any one of these automatically unchecks the others — QGIS
        handles this internally. We do NOT need to manually deactivate shape
        mode before triggering segment/stream tools. Trying to do so manually
        causes race conditions and double-toggling bugs.

        The only exception is shape tools (__shape_*__): we must explicitly
        enter shape mode AND then select the specific shape button.
        """
        mw = self.iface.mainWindow()

        if self._sel_layer:
            self.iface.setActiveLayer(self._sel_layer)
            if not self._ensure_layer_editable(self._sel_layer, "start digitizing on it"):
                return
            QApplication.processEvents()

        if action_name == "__ortho_polygon__":
            if not self._activate_ortho_tool():
                self._trigger_add()
            return

        self._deactivate_custom_tool()

        # ── Shape sentinel strings (__shape_*__) ────────────────────────
        _SHAPE_KW = {
            "__shape_rectangle__": "rectangle",
            "__shape_circle__":    "circle",
            "__shape_ellipse__":   "ellipse",
        }
        if action_name in _SHAPE_KW:
            if not self._activate_shape_tool(_SHAPE_KW[action_name]):
                self._trigger_add()
            return

        # ── Regular segment digitizing: Polygon / Auto Complete Polygon ──
        # Step 1: trigger mActionAddFeature (enables feature creation)
        # Step 2: trigger mActionDigitizeWithSegment (sets drawing method)
        # QGIS mutual exclusivity automatically turns shape mode OFF.
        # GUARD: if already checked, do NOT trigger again — triggering a
        # checked action in QGIS toggles it OFF, leaving no method active,
        # which causes QGIS to fall back to the previous mode (e.g. stream).
        if action_name == "mActionDigitizeWithSegment":
            self._trigger_add()
            QApplication.processEvents()
            a = mw.findChild(QAction, 'mActionDigitizeWithSegment')
            if a and a.isEnabled() and not a.isChecked():
                a.trigger()
            return

        # ── Stream / freehand ───────────────────────────────────────────
        # mActionStreamDigitize is also in the exclusive group — triggering
        # it automatically exits shape mode without any manual intervention.
        if action_name == "mActionStreamDigitize":
            self._trigger_add()
            QApplication.processEvents()
            act = mw.findChild(QAction, 'mActionStreamDigitize')
            if act and act.isEnabled():
                if not act.isChecked():
                    act.trigger()
            else:
                log.warning("mActionStreamDigitize unavailable — falling back")
                self._trigger_add()
            return

        # ── Everything else ──────────────────────────────────────────────
        a = mw.findChild(QAction, action_name)
        if a and a.isEnabled():
            a.trigger()
        else:
            log.warning("Action '%s' unavailable — falling back", action_name)
            self._trigger_add()

    def _default_tool(self, geom):
        """Return the first available tool ID for this geometry type."""
        available = _available_tools(self.iface, geom)
        return available[0][0] if available else None

    @staticmethod
    def _tool_action(geom, tid):
        for cid, _, act in _TOOLS.get(geom, []):
            if cid == tid:
                return act
        return None

    def _activate_tool(self, tid, toggle=True):
        """Activate a construction tool by ID.

        toggle=True  → clicking the already-active tool deactivates it (user click)
        toggle=False → always activate, never deactivate (programmatic call)
        """
        if toggle and self._sel_tool_id == tid:
            # User clicked the active tool — deactivate it.
            # Must exit BOTH stream AND shape mode, otherwise QGIS keeps
            # drawing in the last-used shape/stream even with no tool selected.
            self._sel_tool_id = None
            for btn in self._tool_btns.values():
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.blockSignals(False)
            self._deactivate_custom_tool()
            self._deactivate_stream()
            self._deactivate_shape_mode()
            return

        self._sel_tool_id = tid
        for name, btn in self._tool_btns.items():
            btn.blockSignals(True)
            btn.setChecked(name == tid)
            btn.blockSignals(False)

        self._deactivate_stream()

        geom = self._sel_layer.geometryType() if self._sel_layer else None
        act  = self._tool_action(geom, tid)
        if act:
            self._trigger(act)
        else:
            self._trigger_add()

    # ── Construction Tools list ──────────────────────────────────────

    def _update_tools(self, geom):
        """Rebuild the Construction Tools list for the given geometry type.
        Only shows tools that are actually available in this QGIS build."""
        while self._tools_lay.count():
            w = self._tools_lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        self._tool_btns = {}

        if geom is None:
            lbl = QLabel("  Select a feature template above")
            lbl.setStyleSheet(
                "color:#999;font-size:11px;padding:6px;background:#fff;")
            self._tools_lay.addWidget(lbl)
            self._tools_lay.addStretch(1)
            return

        # Only build buttons for tools whose actions actually exist
        tools = _available_tools(self.iface, geom)
        ids   = [t[0] for t in tools]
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
                "QToolButton{"
                "  border:1px solid transparent; padding:3px 8px;"
                "  min-height:22px; font-size:11px; text-align:left;"
                "  background:#fff; color:#111;"
                "}"
                "QToolButton:hover{background:#e5ecf4;}"
                "QToolButton:checked{background:#dce6f0;border-color:#b0c4de;}")
            btn.clicked.connect(lambda _, t=tid: self._activate_tool(t, toggle=True))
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
            nm      = str(sec.property("display_name") or '').lower()
            nm_hit  = q in nm
            any_btn = False
            for b in sec.findChildren(QToolButton):
                vis = nm_hit or q in b.text().lower()
                b.setVisible(vis)
                if vis:
                    any_btn = True
            sec.setVisible(nm_hit or any_btn)

    # ── Cleanup ──────────────────────────────────────────────────────

    def closeEvent(self, event):
        self._deactivate_custom_tool()
        try:
            QgsProject.instance().layersAdded.disconnect(self._on_layers_changed)
            QgsProject.instance().layersRemoved.disconnect(self._on_layers_changed)
        except (TypeError, RuntimeError):
            pass
        super().closeEvent(event)
