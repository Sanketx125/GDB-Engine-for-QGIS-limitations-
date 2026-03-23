"""
ortho_polygon_tool.py  --  Orthogonal / freehand / curve / trace polygon tool.

KEY FIX in _commit_feature:
  Old code had a spatial-domain pre-check that compared RAW canvas/project-CRS
  coordinates (e.g. UTM -34746102) against GDB geographic bounds (~68–97°E).
  This always failed and blocked every feature save.

  New code:
    1. Calls reproject_geometry_to_gdb() from layer_fix to convert the geometry
       from project CRS to GDB native CRS BEFORE calling layer.addFeature().
    2. The featureAdded → _validate_gdb_geometry hook in layer_fix.py then
       sees coordinates already in GDB CRS, passes the early-exit bounds check,
       and skips double-reprojection.
    3. OGR receives correctly-projected geographic coordinates → no error.
"""

from qgis.PyQt.QtCore import Qt, QSettings
from qgis.PyQt.QtGui import (
    QColor, QCursor, QPixmap, QPainter, QPen, QKeySequence
)
from qgis.PyQt.QtWidgets import (
    QMessageBox, QMenu, QAction, QDialog, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QSizePolicy, QFrame, QScrollArea, QWidget,
    QGridLayout
)
from qgis.core import (
    QgsPoint, QgsPointXY, QgsGeometry, QgsFeature, QgsFeatureRequest,
    QgsProject, QgsRectangle, QgsWkbTypes, QgsVectorLayer,
    QgsCircularString, QgsCoordinateTransform, QgsVectorLayerUtils, Qgis,
)
from qgis.gui import QgsMapTool, QgsRubberBand, QgsVertexMarker
import logging
import math

log = logging.getLogger("GDBEngine")

# ──────────────────────────────────────────────────────────────────────────────
# Constants
# ──────────────────────────────────────────────────────────────────────────────

MODE_ORTHO    = "ortho"
MODE_FREEHAND = "freehand"
MODE_CURVE    = "curve"

_SNAP_TOLERANCE_PX       = 10.0
_TRACE_SNAP_TOLERANCE_PX = 14.0
_CLOSED_CUT_THRESHOLD    = 0.005

_MODE_COLORS = {
    MODE_ORTHO:    (QColor(255, 60,  0,  160), QColor(255, 60,  0,  230)),
    MODE_FREEHAND: (QColor(30,  120, 255, 160), QColor(30,  120, 255, 230)),
    MODE_CURVE:    (QColor(200, 0,  255, 160), QColor(200, 0,  255, 230)),
}
_CUT_MODE_COLORS = {
    MODE_ORTHO:    (QColor(255, 140, 0, 160), QColor(255, 140, 0, 230)),
    MODE_FREEHAND: (QColor(255, 165, 50, 160), QColor(255, 165, 50, 230)),
    MODE_CURVE:    (QColor(255, 120, 80, 160), QColor(255, 120, 80, 230)),
}
_TRACE_COLOR             = QColor(0, 0, 0, 220)
_DELETE_HIGHLIGHT_FILL   = QColor(220, 0,   0, 60)
_DELETE_HIGHLIGHT_STROKE = QColor(220, 0,   0, 200)
_CUT_TARGET_FILL         = QColor(255, 140, 0, 50)
_CUT_TARGET_STROKE       = QColor(255, 140, 0, 230)

_MODE_LABELS = {
    MODE_ORTHO:    "🔴 Orthogonal (90° constraint ON)",
    MODE_FREEHAND: "🔵 Freehand (no constraint)",
    MODE_CURVE:    "🟣 Curve — click 3 pts for arc  |  Shift+drag = free curve",
}
_CUT_MODE_LABELS = {
    MODE_ORTHO:    "🟠 CUT + Orthogonal",
    MODE_FREEHAND: "🟠 CUT + Freehand",
    MODE_CURVE:    "🟠 CUT + Curve",
}

_TWO_PI          = 2.0 * math.pi
_HALF_PI         = math.pi / 2.0
_MIN_POINT_DIST  = 1e-10
_MIN_CURVE_MID   = 1e-6
_MAX_ARC_VERTS   = 8

# ──────────────────────────────────────────────────────────────────────────────
# Shortcut system
# ──────────────────────────────────────────────────────────────────────────────

_SETTINGS_KEY = "OrthoPoly/shortcuts_v2"

_SHORTCUT_DEFS = {
    "toggle_freehand": ("Toggle Ortho ↔ Freehand",      Qt.NoModifier, Qt.Key_Space),
    "toggle_curve":    ("Toggle Curve Mode",             Qt.NoModifier, Qt.Key_S),
    "toggle_trace":    ("Toggle Trace Mode",             Qt.NoModifier, Qt.Key_T),
    "toggle_cut":      ("Toggle Cut Mode",               Qt.NoModifier, Qt.Key_C),
    "toggle_snap":     ("Toggle Vertex Snapping ON/OFF", Qt.NoModifier, Qt.Key_N),
    "delete_feature":  ("Delete Highlighted Feature",    Qt.NoModifier, Qt.Key_Delete),
    "finish_polygon":  ("Finish / Confirm Polygon",      Qt.NoModifier, Qt.Key_Return),
}


def _default_shortcuts():
    return {aid: (d[1], d[2]) for aid, d in _SHORTCUT_DEFS.items()}


def _load_shortcuts():
    settings = QSettings()
    if not settings.value(_SETTINGS_KEY + "/initialized", False, type=bool):
        return None
    out = {}
    for aid, (_, dm, dk) in _SHORTCUT_DEFS.items():
        m = Qt.KeyboardModifiers(settings.value(
            _SETTINGS_KEY + f"/{aid}_mod", int(dm), type=int))
        k = settings.value(_SETTINGS_KEY + f"/{aid}_key", int(dk), type=int)
        out[aid] = (m, k)
    return out


def _save_shortcuts(shortcuts):
    settings = QSettings()
    settings.setValue(_SETTINGS_KEY + "/initialized", True)
    for aid, (m, k) in shortcuts.items():
        settings.setValue(_SETTINGS_KEY + f"/{aid}_mod", int(m))
        settings.setValue(_SETTINGS_KEY + f"/{aid}_key", int(k))


def _format_shortcut(mods, key):
    if key is None:
        return "(none)"
    parts = []
    if mods & Qt.ShiftModifier: parts.append("Shift")
    if mods & Qt.AltModifier:   parts.append("Alt")
    ks = QKeySequence(key).toString()
    parts.append(ks if ks else f"0x{key:X}")
    return "+".join(parts)


# ──────────────────────────────────────────────────────────────────────────────
# Key-capture label
# ──────────────────────────────────────────────────────────────────────────────

class _KeyCaptureLabel(QLabel):
    def __init__(self, mods=Qt.NoModifier, key=None, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFrameShape(QFrame.StyledPanel)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumWidth(170); self.setMinimumHeight(28)
        self._mods = Qt.KeyboardModifiers(mods)
        self._key  = key
        self._armed = False
        self._refresh()

    def get_shortcut(self):   return (self._mods, self._key)

    def set_shortcut(self, mods, key):
        self._mods = Qt.KeyboardModifiers(int(mods))
        self._key  = key; self._armed = False; self._refresh()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._armed = True
            self.setText("▶  press key now …")
            self.setStyleSheet("background:#fff8dc;border:2px solid #f90;color:#333;padding:2px;")
            self.setFocus()

    def focusOutEvent(self, event):
        if self._armed: self._armed = False; self._refresh()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if not self._armed: super().keyPressEvent(event); return
        if event.isAutoRepeat(): return
        key = event.key(); mods = event.modifiers()
        if key in (Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Control, Qt.Key_Meta,
                   Qt.Key_Super_L, Qt.Key_Super_R):
            return
        if key == Qt.Key_Escape:
            self._armed = False; self._refresh(); event.accept(); return
        if mods & Qt.ControlModifier: return
        if (mods & Qt.ShiftModifier) and (mods & Qt.AltModifier): return
        clean = Qt.NoModifier
        if   mods & Qt.ShiftModifier: clean = Qt.ShiftModifier
        elif mods & Qt.AltModifier:   clean = Qt.AltModifier
        self._mods = clean; self._key = key; self._armed = False
        self._refresh(); event.accept()

    def _refresh(self):
        if self._key is None:
            self.setText("(click to set)")
            self.setStyleSheet("background:#f5f5f5;border:1px solid #aaa;color:#777;padding:2px;")
        else:
            self.setText(_format_shortcut(self._mods, self._key))
            self.setStyleSheet(
                "background:#e8f5e9;border:1px solid #4caf50;color:#1b5e20;"
                "padding:2px;font-weight:bold;")


# ──────────────────────────────────────────────────────────────────────────────
# Shortcut configuration dialog
# ──────────────────────────────────────────────────────────────────────────────

class ShortcutConfigDialog(QDialog):
    def __init__(self, current_shortcuts, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Configure Tool Shortcuts")
        self.setModal(True); self.setMinimumWidth(500)
        self._shortcuts = dict(current_shortcuts)
        self._captures  = {}
        root = QVBoxLayout(self); root.setSpacing(10)

        info = QLabel(
            "<b>Click a shortcut field, then press your desired key.</b><br>"
            "Allowed: single key | Shift + key | Alt + key<br>"
            "<i>Ctrl+Z=Undo · Ctrl+Y=Redo · Shift+Alt+D=reopen dialog — fixed.</i>")
        info.setWordWrap(True)
        info.setStyleSheet("background:#e3f2fd;border-radius:4px;padding:6px;")
        root.addWidget(info)

        grid = QGridLayout(); grid.setColumnStretch(0, 1); grid.setSpacing(6)
        for row, (aid, (label, *_)) in enumerate(_SHORTCUT_DEFS.items()):
            lbl = QLabel(label)
            lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            grid.addWidget(lbl, row, 0)
            mods, key = self._shortcuts.get(aid, (Qt.NoModifier, None))
            cap = _KeyCaptureLabel(mods, key)
            self._captures[aid] = cap; grid.addWidget(cap, row, 1)
        root.addLayout(grid)

        sep = QFrame(); sep.setFrameShape(QFrame.HLine); root.addWidget(sep)
        btn_row = QHBoxLayout()
        reset = QPushButton("Reset to Defaults"); reset.clicked.connect(self._reset)
        btn_row.addWidget(reset); btn_row.addStretch()
        cancel = QPushButton("Cancel"); cancel.clicked.connect(self.reject)
        btn_row.addWidget(cancel)
        ok = QPushButton("Save Shortcuts"); ok.setDefault(True)
        ok.setStyleSheet("font-weight:bold;"); ok.clicked.connect(self._save_and_accept)
        btn_row.addWidget(ok); root.addLayout(btn_row)

    def _reset(self):
        for aid, cap in self._captures.items():
            cap.set_shortcut(_SHORTCUT_DEFS[aid][1], _SHORTCUT_DEFS[aid][2])

    def _save_and_accept(self):
        seen = {}; result = {}
        for aid, cap in self._captures.items():
            m, k = cap.get_shortcut()
            if k is None:
                QMessageBox.warning(self, "Incomplete",
                    f"'{_SHORTCUT_DEFS[aid][0]}' has no shortcut assigned.")
                return
            combo = (int(m), k)
            if combo in seen:
                QMessageBox.warning(self, "Conflict",
                    f"Conflict: '{_SHORTCUT_DEFS[aid][0]}' vs '{_SHORTCUT_DEFS[seen[combo]][0]}'")
                return
            seen[combo] = aid; result[aid] = (m, k)
        self._shortcuts = result; self.accept()

    def get_shortcuts(self): return self._shortcuts


# ──────────────────────────────────────────────────────────────────────────────
# Undo record
# ──────────────────────────────────────────────────────────────────────────────

class _UndoRecord:
    __slots__ = ("points","ortho_angle","mode","prev_mode","curve_step","curve_mid",
                 "shift_drag_points","shift_dragging","trace_start_pt","trace_feature_id",
                 "trace_live_path","is_cut_mode","trace_mode","pre_trace_mode","cut_target_fid")

    def __init__(self, tool):
        self.points            = [QgsPointXY(p) for p in tool.points]
        self.ortho_angle       = tool._ortho_angle
        self.mode              = tool._mode
        self.prev_mode         = tool._prev_mode
        self.curve_step        = tool._curve_step
        self.curve_mid         = QgsPointXY(tool._curve_mid) if tool._curve_mid else None
        self.shift_drag_points = [QgsPointXY(p) for p in tool._shift_drag_points]
        self.shift_dragging    = tool._shift_dragging
        self.trace_start_pt    = QgsPointXY(tool._trace_start_pt) if tool._trace_start_pt else None
        self.trace_feature_id  = tool._trace_feature_id
        self.trace_live_path   = [QgsPointXY(p) for p in tool._trace_live_path]
        self.is_cut_mode       = tool._is_cut_mode
        self.trace_mode        = tool._trace_mode
        self.pre_trace_mode    = tool._pre_trace_mode
        self.cut_target_fid    = tool._cut_target_fid

    def restore(self, tool):
        tool.points             = [QgsPointXY(p) for p in self.points]
        tool._ortho_angle       = self.ortho_angle
        tool._mode              = self.mode
        tool._prev_mode         = self.prev_mode
        tool._curve_step        = self.curve_step
        tool._curve_mid         = QgsPointXY(self.curve_mid) if self.curve_mid else None
        tool._shift_drag_points = [QgsPointXY(p) for p in self.shift_drag_points]
        tool._shift_dragging    = self.shift_dragging
        tool._trace_start_pt    = QgsPointXY(self.trace_start_pt) if self.trace_start_pt else None
        tool._trace_feature_id  = self.trace_feature_id
        tool._trace_live_path   = [QgsPointXY(p) for p in self.trace_live_path]
        tool._is_cut_mode       = self.is_cut_mode
        tool._trace_mode        = self.trace_mode
        tool._pre_trace_mode    = self.pre_trace_mode
        tool._cut_target_fid    = self.cut_target_fid


# ──────────────────────────────────────────────────────────────────────────────
# Geometry helpers
# ──────────────────────────────────────────────────────────────────────────────

def _dist(p1, p2): return math.hypot(p2.x()-p1.x(), p2.y()-p1.y())
def _unit_vector(angle): return math.cos(angle), math.sin(angle)
def _seg_angle(p1, p2): return math.atan2(p2.y()-p1.y(), p2.x()-p1.x())

def _project_onto_ray(origin, angle, point):
    dx, dy = _unit_vector(angle)
    t = (point.x()-origin.x())*dx + (point.y()-origin.y())*dy
    return QgsPointXY(origin.x()+t*dx, origin.y()+t*dy)

def _line_intersection(p1, d1x, d1y, p2, d2x, d2y):
    denom = d1x*(-d2y) - d1y*(-d2x)
    if abs(denom) < 1e-12: return None
    dx = p2.x()-p1.x(); dy = p2.y()-p1.y()
    s  = (dx*(-d2y) - dy*(-d2x)) / denom
    return QgsPointXY(p1.x()+s*d1x, p1.y()+s*d1y)

def _make_arc(start, mid, end, max_vertices=_MAX_ARC_VERTS):
    if (_dist(start,mid)<_MIN_POINT_DIST or _dist(mid,end)<_MIN_POINT_DIST or
            _dist(start,end)<_MIN_POINT_DIST): return []
    cross = ((mid.x()-start.x())*(end.y()-start.y()) -
             (mid.y()-start.y())*(end.x()-start.x()))
    sl = _dist(start, end)
    if sl > 0 and abs(cross)/sl < _MIN_POINT_DIST*100: return [start, end]
    cs = QgsCircularString()
    cs.setPoints([QgsPoint(start.x(),start.y()), QgsPoint(mid.x(),mid.y()),
                  QgsPoint(end.x(),end.y())])
    try: line = cs.curveToLine()
    except: return [start, mid, end]
    if line is None or line.numPoints() < 2: return [start, mid, end]
    all_pts = [QgsPointXY(line.pointN(i).x(), line.pointN(i).y())
               for i in range(line.numPoints())]
    if len(all_pts) <= max_vertices: return all_pts
    indices = sorted(set(int(round(i*(len(all_pts)-1)/(max_vertices-1)))
                         for i in range(max_vertices)))
    return [all_pts[i] for i in indices]

def _make_shift_drag_curve(points, max_vertices=_MAX_ARC_VERTS):
    if len(points) < 3: return list(points)
    if len(points) > 20:
        idx = [int(round(i*(len(points)-1)/19)) for i in range(20)]
        points = [points[i] for i in sorted(set(idx))]
    result = [points[0]]; i = 0
    while i < len(points) - 2:
        arc = _make_arc(points[i], points[i+1], points[i+2], 6)
        if arc and len(arc) >= 2: result.extend(arc[1:]); i += 2
        else: result.append(points[i+1]); i += 1
    for j in range(i+1, len(points)): result.append(points[j])
    if len(result) <= max_vertices: return result
    indices = sorted(set(int(round(i*(len(result)-1)/(max_vertices-1)))
                         for i in range(max_vertices)))
    return [result[i] for i in indices]

def _make_crosshair_cursor(size=32):
    pm = QPixmap(size, size); pm.fill(Qt.transparent)
    p  = QPainter(pm); pen = QPen(QColor(0,0,0,200)); pen.setWidth(1)
    p.setPen(pen); mid = size//2
    p.drawLine(0,mid,mid-4,mid); p.drawLine(mid+4,mid,size-1,mid)
    p.drawLine(mid,0,mid,mid-4); p.drawLine(mid,mid+4,mid,size-1)
    p.drawPoint(mid,mid); p.end(); return QCursor(pm, mid, mid)

def _make_scissors_cursor(size=32):
    pm = QPixmap(size, size); pm.fill(Qt.transparent)
    p  = QPainter(pm); pen = QPen(QColor(255,100,0,230)); pen.setWidth(2)
    p.setPen(pen); mid = size//2
    p.drawLine(mid-8,mid-8,mid+2,mid+2); p.drawLine(mid-8,mid+8,mid+2,mid-2)
    p.drawLine(mid+2,mid+2,mid+8,mid-2); p.drawLine(mid+2,mid-2,mid+8,mid+2)
    p.drawEllipse(mid-10,mid-10,6,6); p.drawEllipse(mid-10,mid+4,6,6)
    p.end(); return QCursor(pm, mid, mid)


# ──────────────────────────────────────────────────────────────────────────────
# Trace helpers
# ──────────────────────────────────────────────────────────────────────────────

def _extract_rings(geom):
    rings = []; gtype = geom.type()
    if gtype == QgsWkbTypes.PolygonGeometry:
        poly_list = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
        for poly in poly_list:
            for ring in poly: rings.append([QgsPointXY(p[0],p[1]) for p in ring])
    elif gtype == QgsWkbTypes.LineGeometry:
        line_list = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
        for line in line_list: rings.append([QgsPointXY(p[0],p[1]) for p in line])
    return rings

def _project_on_ring(ring, pt):
    best_d, best_i, best_cp = float('inf'), None, None
    for i, v in enumerate(ring[:-1]):
        d = _dist(pt, v)
        if d < best_d: best_d=d; best_i=i; best_cp=QgsPointXY(v)
    for i in range(len(ring)-1):
        a, b = ring[i], ring[i+1]
        dx, dy = b.x()-a.x(), b.y()-a.y()
        sq = dx*dx + dy*dy
        if sq < 1e-20: continue
        t  = max(0.0, min(1.0, ((pt.x()-a.x())*dx+(pt.y()-a.y())*dy)/sq))
        cp = QgsPointXY(a.x()+t*dx, a.y()+t*dy); d = _dist(pt,cp)
        if d < best_d-1e-10: best_d=d; best_i=i; best_cp=cp
    return best_i, best_cp

def _trace_path_on_ring(ring, start_pt, end_pt, cursor_hint=None):
    n = len(ring)
    si, sp = _project_on_ring(ring, start_pt)
    ei, ep = _project_on_ring(ring, end_pt)
    if si is None or ei is None: return [start_pt, end_pt]

    def _walk(fi, ti, direction):
        path = [sp]; i = (fi+(1 if direction>0 else 0))%n
        limit = (ti+(1 if direction>0 else 0))%n; steps = 0
        while i != limit and steps <= n:
            path.append(ring[i]); i=(i+direction)%n; steps+=1
        path.append(ep); return path

    fwd = _walk(si,ei,1); bwd = _walk(si,ei,-1)
    direction_ref = cursor_hint if cursor_hint is not None else end_pt

    def _avg_proximity(path):
        mids = path[1:-1]
        if not mids: return float('inf')
        return sum(_dist(p, direction_ref) for p in mids) / len(mids)

    score_fwd = _avg_proximity(fwd); score_bwd = _avg_proximity(bwd)
    if abs(score_fwd-score_bwd) > 1e-10:
        return fwd if score_fwd < score_bwd else bwd

    fwd_vx=ring[(si+1)%n].x()-sp.x(); fwd_vy=ring[(si+1)%n].y()-sp.y()
    bwd_vx=ring[si].x()-sp.x();       bwd_vy=ring[si].y()-sp.y()
    cur_x=direction_ref.x()-start_pt.x(); cur_y=direction_ref.y()-start_pt.y()
    dot_fwd=fwd_vx*cur_x+fwd_vy*cur_y; dot_bwd=bwd_vx*cur_x+bwd_vy*cur_y
    return fwd if dot_fwd >= dot_bwd else bwd

def _compute_trace_path(feat_geom, start_pt, end_pt):
    rings = _extract_rings(feat_geom)
    if not rings: return [start_pt, end_pt]
    best_path, best_len = None, float('inf')
    for ring in rings:
        if len(ring) < 2: continue
        path = _trace_path_on_ring(ring, start_pt, end_pt)
        plen = sum(_dist(path[k],path[k+1]) for k in range(len(path)-1))
        if plen < best_len: best_len,best_path = plen,path
    return best_path or [start_pt, end_pt]


# ──────────────────────────────────────────────────────────────────────────────
# Map Tool
# ──────────────────────────────────────────────────────────────────────────────

class OrthogonalPolygonTool(QgsMapTool):

    def __init__(self, canvas, layer, iface, engine=None):
        super().__init__(canvas)
        self.canvas  = canvas
        self.layer   = layer
        self.iface   = iface
        self._engine = engine

        if layer is None or not isinstance(layer, QgsVectorLayer):
            raise ValueError("OrthogonalPolygonTool requires a valid QgsVectorLayer.")
        if layer.geometryType() != QgsWkbTypes.PolygonGeometry:
            iface.messageBar().pushMessage(
                "Ortho Polygon", "⚠ Layer is not polygon type.",
                level=Qgis.Warning, duration=6)

        saved = _load_shortcuts()
        if saved is None:
            self._shortcuts = _default_shortcuts()
            self._open_shortcut_dialog(first_run=True)
        else:
            self._shortcuts = saved

        self.points           = []
        self._mode            = MODE_ORTHO
        self._prev_mode       = MODE_ORTHO
        self._ortho_angle     = None
        self._is_cut_mode     = False
        self._curve_step      = 0
        self._curve_mid       = None
        self._shift_down      = False
        self._shift_dragging  = False
        self._shift_drag_points = []
        self._trace_mode      = False
        self._pre_trace_mode  = None
        self._trace_start_pt  = None
        self._trace_feature_id = None
        self._trace_live_path = []
        self._cut_target_fid  = None
        self._delete_candidate_fid = None
        self._snap_enabled    = True
        self._undo_stack      = []
        self._redo_stack      = []
        self._last_cursor_pos = None
        self._last_raw_cursor = None
        self._xf_to_layer     = None
        self._xf_to_map       = None
        self._cached_proj_crs  = None
        self._cached_layer_crs = None

        self._rb = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry); self._rb.setWidth(0)
        self._eb = QgsRubberBand(canvas, QgsWkbTypes.LineGeometry);    self._eb.setWidth(2)
        self._pb = QgsRubberBand(canvas, QgsWkbTypes.LineGeometry);    self._pb.setWidth(2)
        self._cb = QgsRubberBand(canvas, QgsWkbTypes.LineGeometry);    self._cb.setWidth(2)
        self._cb.setLineStyle(Qt.DashLine)
        self._tb = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry); self._tb.setWidth(0)

        self._trace_rb = QgsRubberBand(canvas, QgsWkbTypes.LineGeometry)
        self._trace_rb.setWidth(3); self._trace_rb.setColor(_TRACE_COLOR)
        self._trace_rb.setLineStyle(Qt.DashDotLine)

        self._cut_preview_rb = QgsRubberBand(canvas, QgsWkbTypes.LineGeometry)
        self._cut_preview_rb.setWidth(2)
        self._cut_preview_rb.setColor(QColor(255,80,0,200))
        self._cut_preview_rb.setLineStyle(Qt.DashLine)

        self._cut_target_rb = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
        self._cut_target_rb.setWidth(3)
        self._cut_target_rb.setColor(_CUT_TARGET_FILL)
        self._cut_target_rb.setStrokeColor(_CUT_TARGET_STROKE)

        self._ortho_guide_rb = QgsRubberBand(canvas, QgsWkbTypes.LineGeometry)
        self._ortho_guide_rb.setWidth(1)
        self._ortho_guide_rb.setColor(QColor(255,60,0,100))
        self._ortho_guide_rb.setLineStyle(Qt.DotLine)

        self._delete_rb = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
        self._delete_rb.setWidth(2)
        self._delete_rb.setColor(_DELETE_HIGHLIGHT_FILL)
        self._delete_rb.setStrokeColor(_DELETE_HIGHLIGHT_STROKE)

        self._vertex_markers = []

        self._snap_marker = QgsVertexMarker(canvas)
        self._snap_marker.setIconType(QgsVertexMarker.ICON_BOX)
        self._snap_marker.setIconSize(10); self._snap_marker.setPenWidth(2)
        self._snap_marker.setColor(QColor(0,200,255))
        self._snap_marker.setFillColor(QColor(0,200,255,60)); self._snap_marker.hide()

        self._trace_snap_marker = QgsVertexMarker(canvas)
        self._trace_snap_marker.setIconType(QgsVertexMarker.ICON_DOUBLE_TRIANGLE)
        self._trace_snap_marker.setIconSize(12); self._trace_snap_marker.setPenWidth(2)
        self._trace_snap_marker.setColor(_TRACE_COLOR)
        self._trace_snap_marker.setFillColor(QColor(255,200,0,80))
        self._trace_snap_marker.hide()

        self._curve_mid_marker = QgsVertexMarker(canvas)
        self._curve_mid_marker.setIconType(QgsVertexMarker.ICON_X)
        self._curve_mid_marker.setIconSize(10); self._curve_mid_marker.setPenWidth(2)
        self._curve_mid_marker.setColor(QColor(200,0,255)); self._curve_mid_marker.hide()

        self._crosshair = _make_crosshair_cursor()
        self._scissors  = _make_scissors_cursor()
        self._apply_colors()

    # ── Shortcuts ─────────────────────────────────────────────────────────────

    def _open_shortcut_dialog(self, first_run=False):
        dlg = ShortcutConfigDialog(self._shortcuts)
        dlg.setWindowTitle("Welcome — Set Your Tool Shortcuts" if first_run
                           else "Reconfigure Tool Shortcuts")
        if first_run:
            intro = QLabel("<b>First-time setup:</b> assign a key to each action, "
                           "then click <i>Save Shortcuts</i>. "
                           "Change later with <b>Shift+Alt+D</b>.")
            intro.setWordWrap(True)
            intro.setStyleSheet("background:#fff3e0;border-radius:4px;padding:6px;color:#bf360c;")
            dlg.layout().insertWidget(0, intro)
        if dlg.exec_() == QDialog.Accepted:
            self._shortcuts = dlg.get_shortcuts(); _save_shortcuts(self._shortcuts)
            self.iface.messageBar().pushMessage(
                "Ortho Polygon", "✔ Shortcuts saved.", level=Qgis.Success, duration=3)
        elif first_run:
            self._shortcuts = _default_shortcuts(); _save_shortcuts(self._shortcuts)

    def _matches(self, event, action_id):
        if action_id not in self._shortcuts: return False
        sc_mods, sc_key = self._shortcuts[action_id]
        if event.key() != sc_key: return False
        return (event.modifiers() & (Qt.ShiftModifier|Qt.AltModifier)) == sc_mods

    # ── Layer / CRS ───────────────────────────────────────────────────────────

    def _is_layer_valid(self):
        try:
            return (self.layer is not None and self.layer.isValid() and
                    QgsProject.instance().mapLayer(self.layer.id()) is not None)
        except Exception:
            return False

    def _ensure_tool_ready(self, notify=False):
        if self._is_layer_valid(): return True
        if notify:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon", "Active layer is no longer available.",
                level=Qgis.Warning, duration=4)
        try:
            if self.canvas.mapTool() is self: self.canvas.unsetMapTool(self)
        except Exception:
            pass
        return False

    def _ensure_transforms(self):
        if not self._is_layer_valid(): return False
        try:
            proj = QgsProject.instance().crs(); lay = self.layer.crs()
            if (self._xf_to_layer is not None and
                    self._cached_proj_crs == proj and self._cached_layer_crs == lay):
                return True
            self._xf_to_layer = QgsCoordinateTransform(proj, lay, QgsProject.instance())
            self._xf_to_map   = QgsCoordinateTransform(lay, proj, QgsProject.instance())
            self._cached_proj_crs = proj; self._cached_layer_crs = lay
            return True
        except Exception:
            return False

    def _map_to_layer(self, pt):
        if not self._ensure_transforms(): return pt
        try: return self._xf_to_layer.transform(pt)
        except: return pt

    def _layer_to_map(self, pt):
        if not self._ensure_transforms(): return pt
        try: return self._xf_to_map.transform(pt)
        except: return pt

    def _screen_to_layer(self, screen_pt):
        return self._map_to_layer(self.toMapCoordinates(screen_pt))

    # ── Snap ──────────────────────────────────────────────────────────────────

    def _resolve_snap(self, screen_pos):
        if self._trace_mode:
            pt, feat, hit = self._snap_to_feature_edge(screen_pos)
            if hit: return pt, True, feat
        raw = self._screen_to_layer(screen_pos)
        if not self._snap_enabled: return raw, False, None
        try: match = self.canvas.snappingUtils().snapToMap(screen_pos)
        except: match = None
        if match is not None and match.isValid():
            return self._map_to_layer(QgsPointXY(match.point())), True, None
        if len(self.points) >= 3:
            tol = self.canvas.mapUnitsPerPixel() * _SNAP_TOLERANCE_PX
            if _dist(raw, self.points[0]) < tol:
                return QgsPointXY(self.points[0]), True, None
        return raw, False, None

    def _snap_to_feature_edge(self, screen_pos):
        if not self._is_layer_valid(): return None, None, False
        raw = self._screen_to_layer(screen_pos)
        tol = self.canvas.mapUnitsPerPixel() * _TRACE_SNAP_TOLERANCE_PX
        bbox = QgsRectangle(raw.x()-tol, raw.y()-tol, raw.x()+tol, raw.y()+tol)
        best_vtx_pt=None; best_vtx_feat=None; best_vtx_d=tol
        best_edge_pt=None; best_edge_feat=None; best_edge_d=tol
        try:
            for feat in self.layer.getFeatures(QgsFeatureRequest().setFilterRect(bbox)):
                geom = feat.geometry()
                if geom is None or geom.isEmpty(): continue
                for ring in _extract_rings(geom):
                    for v in ring:
                        d = _dist(raw, v)
                        if d < best_vtx_d:
                            best_vtx_d=d; best_vtx_pt=QgsPointXY(v); best_vtx_feat=feat
                result = geom.closestSegmentWithContext(raw)
                d_edge = math.sqrt(max(0.0, result[0]))
                if d_edge < best_edge_d:
                    best_edge_d=d_edge; best_edge_pt=QgsPointXY(result[1]); best_edge_feat=feat
        except: return None, None, False
        if best_vtx_pt is not None: return best_vtx_pt, best_vtx_feat, True
        if best_edge_pt is not None: return best_edge_pt, best_edge_feat, True
        return None, None, False

    def _constrain(self, cursor):
        if (self._mode == MODE_ORTHO and self.points and self._ortho_angle is not None):
            return _project_onto_ray(self.points[-1], self._ortho_angle, cursor)
        return cursor

    # ── Delete helpers ────────────────────────────────────────────────────────

    def _feature_at_screen_pos(self, screen_pos):
        if not self._is_layer_valid(): return None
        layer_pt = self._screen_to_layer(screen_pos)
        tol = self.canvas.mapUnitsPerPixel() * _SNAP_TOLERANCE_PX
        bbox = QgsRectangle(layer_pt.x()-tol, layer_pt.y()-tol,
                            layer_pt.x()+tol, layer_pt.y()+tol)
        candidate, min_area = None, float('inf')
        try:
            click_geom = QgsGeometry.fromPointXY(layer_pt).buffer(tol, 4)
            for feat in self.layer.getFeatures(QgsFeatureRequest().setFilterRect(bbox)):
                geom = feat.geometry()
                if geom is None or geom.isEmpty(): continue
                if geom.intersects(click_geom):
                    area = geom.area()
                    if area < min_area: min_area,candidate = area,feat
        except: pass
        return candidate

    def _update_delete_highlight(self, screen_pos):
        if self.points: self._clear_delete_highlight(); return
        feat = self._feature_at_screen_pos(screen_pos)
        if feat is None:
            self._delete_candidate_fid = None; self._clear_delete_highlight(); return
        fid = feat.id()
        if fid == self._delete_candidate_fid: return
        self._delete_candidate_fid = fid; self._draw_delete_highlight(feat.geometry())

    def _draw_delete_highlight(self, geom):
        if self._delete_rb is None: return
        self._delete_rb.reset(QgsWkbTypes.PolygonGeometry)
        if geom is None or geom.isEmpty(): return
        try:
            polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
            for poly in polys:
                for ring in poly:
                    for i, p in enumerate(ring):
                        self._delete_rb.addPoint(
                            self._layer_to_map(QgsPointXY(p[0],p[1])), i==len(ring)-1)
        except: pass

    def _clear_delete_highlight(self):
        if self._delete_rb is not None:
            self._delete_rb.reset(QgsWkbTypes.PolygonGeometry)

    def _confirm_and_delete(self, fid):
        if not self._is_layer_valid(): return
        reply = QMessageBox.question(None, "Delete Feature",
            "Delete the highlighted feature? This cannot be undone after saving.",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if reply != QMessageBox.Yes: return
        already = self.layer.isEditable()
        if not already and not self.layer.startEditing():
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Cannot start editing.",level=Qgis.Critical,duration=5); return
        if not self.layer.deleteFeature(fid):
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Failed to delete feature.",level=Qgis.Critical,duration=5)
            if not already: self.layer.rollBack(); return
        if not already:
            if not self.layer.commitChanges():
                errs = self.layer.commitErrors()
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon", f"Delete commit failed: {'; '.join(errs)}",
                    level=Qgis.Critical, duration=8)
                self.layer.rollBack(); return
        self._delete_candidate_fid = None; self._clear_delete_highlight()
        self.iface.messageBar().pushMessage(
            "Ortho Polygon","Feature deleted.",level=Qgis.Success,duration=3)

    # ── Cut target ────────────────────────────────────────────────────────────

    def _select_cut_target(self, screen_pos):
        feat = self._feature_at_screen_pos(screen_pos)
        if feat is None:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","🟠 CUT: Click on a polygon to select it as the cut target.",
                level=Qgis.Warning,duration=3); return False
        self._cut_target_fid = feat.id()
        self._draw_cut_target_highlight(feat.geometry())
        self.iface.messageBar().pushMessage(
            "Ortho Polygon",
            "🟠 CUT target selected — now draw your cut line. Right-click to finish.",
            level=Qgis.Info,duration=4); return True

    def _draw_cut_target_highlight(self, geom):
        self._cut_target_rb.reset(QgsWkbTypes.PolygonGeometry)
        if geom is None or geom.isEmpty(): return
        try:
            polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
            for poly in polys:
                for ring in poly:
                    for i,p in enumerate(ring):
                        self._cut_target_rb.addPoint(
                            self._layer_to_map(QgsPointXY(p[0],p[1])), i==len(ring)-1)
        except: pass

    def _clear_cut_target_highlight(self):
        self._cut_target_rb.reset(QgsWkbTypes.PolygonGeometry)

    # ── Markers ───────────────────────────────────────────────────────────────

    def _update_markers(self, pt, was_snapped, is_trace_snap):
        if is_trace_snap:
            if self._trace_snap_marker is not None:
                self._trace_snap_marker.setCenter(self._layer_to_map(pt))
                self._trace_snap_marker.show()
            if self._snap_marker is not None: self._snap_marker.hide()
        elif was_snapped:
            if self._snap_marker is not None:
                self._snap_marker.setCenter(self._layer_to_map(pt))
                self._snap_marker.show()
            if self._trace_snap_marker is not None: self._trace_snap_marker.hide()
        else:
            if self._snap_marker is not None: self._snap_marker.hide()
            if self._trace_snap_marker is not None: self._trace_snap_marker.hide()

    # ── Mode / colors ─────────────────────────────────────────────────────────

    def _set_mode(self, mode):
        old = self._mode; self._mode = mode
        if old != MODE_ORTHO and mode == MODE_ORTHO: self._restore_angle()
        self._apply_colors(); self._update_cursor(); self._show_mode_message()

    def _set_cut_mode(self, is_cut):
        self._is_cut_mode = is_cut
        if not is_cut: self._cut_target_fid = None; self._clear_cut_target_highlight()
        self._apply_colors(); self._update_cursor(); self._show_mode_message()

    def _update_cursor(self):
        self.canvas.setCursor(self._scissors if self._is_cut_mode else self._crosshair)

    def _show_mode_message(self):
        if self._is_cut_mode:
            label = _CUT_MODE_LABELS[self._mode]
            if self._cut_target_fid is None: label += " — click a polygon to select cut target"
        else:
            label = _MODE_LABELS[self._mode]
        if self._trace_mode: label = "🟡 TRACE | " + label
        self.iface.messageBar().pushMessage("Ortho Polygon", label, level=Qgis.Info, duration=3)

    def _apply_colors(self):
        fill, stroke = (_CUT_MODE_COLORS if self._is_cut_mode else _MODE_COLORS)[self._mode]
        transparent = QColor(0,0,0,0)
        self._rb.setColor(transparent); self._rb.setStrokeColor(transparent)
        self._tb.setColor(fill); self._tb.setStrokeColor(transparent)
        self._eb.setColor(stroke); self._pb.setColor(stroke); self._cb.setColor(stroke)
        guide = QColor(stroke); guide.setAlpha(100); self._ortho_guide_rb.setColor(guide)
        for m in self._vertex_markers: m.setColor(stroke)

    # ── Undo / Redo ───────────────────────────────────────────────────────────

    def _push_undo(self): self._undo_stack.append(_UndoRecord(self)); self._redo_stack.clear()

    def _do_undo(self):
        if not self._undo_stack:
            self.iface.messageBar().pushMessage("Ortho Polygon","Nothing to undo.",
                level=Qgis.Warning,duration=2); return
        self._redo_stack.append(_UndoRecord(self)); self._undo_stack.pop().restore(self)
        self._cancel_all_suboperations(); self._rebuild_vertex_markers()
        self._apply_colors(); self._update_cursor()
        self._update_rubber_band(); self._refresh_preview()
        self.iface.messageBar().pushMessage(
            "Ortho Polygon",f"Undo — {len(self.points)} vertex(s).",
            level=Qgis.Info,duration=2)

    def _do_redo(self):
        if not self._redo_stack:
            self.iface.messageBar().pushMessage("Ortho Polygon","Nothing to redo.",
                level=Qgis.Warning,duration=2); return
        self._undo_stack.append(_UndoRecord(self)); self._redo_stack.pop().restore(self)
        self._cancel_all_suboperations(); self._rebuild_vertex_markers()
        self._apply_colors(); self._update_cursor()
        self._update_rubber_band(); self._refresh_preview()
        self.iface.messageBar().pushMessage(
            "Ortho Polygon",f"Redo — {len(self.points)} vertex(s).",
            level=Qgis.Info,duration=2)

    def _cancel_all_suboperations(self):
        self._shift_dragging=False; self._shift_drag_points=[]
        self._trace_live_path=[]
        for rb,gt in [(self._trace_rb,QgsWkbTypes.LineGeometry),
                      (self._cut_preview_rb,QgsWkbTypes.LineGeometry),
                      (self._cb,QgsWkbTypes.LineGeometry),
                      (self._tb,QgsWkbTypes.PolygonGeometry)]:
            if rb: rb.reset(gt)
        if self._trace_snap_marker: self._trace_snap_marker.hide()
        if self._curve_mid_marker:  self._curve_mid_marker.hide()

    def _refresh_preview(self):
        if self._last_cursor_pos is None: return
        raw,was_snapped,feat = self._resolve_snap(self._last_cursor_pos)
        live = self._constrain(raw)
        in_trace = self._trace_mode and self._trace_start_pt is not None
        self._update_markers(live, was_snapped, in_trace and feat is not None)
        if not self.points and self._trace_start_pt is None: return
        if self._trace_mode and self._trace_start_pt is not None:
            self._update_trace_preview(live)
        else:
            self._update_preview(live)

    def _restore_angle(self):
        if len(self.points) >= 2:
            self._ortho_angle = (_seg_angle(self.points[-2],self.points[-1]) + _HALF_PI) % _TWO_PI
        else:
            self._ortho_angle = None

    # ── Vertex markers ────────────────────────────────────────────────────────

    def _add_marker(self, pt):
        _,stroke = (_CUT_MODE_COLORS if self._is_cut_mode else _MODE_COLORS)[self._mode]
        m = QgsVertexMarker(self.canvas)
        m.setIconType(QgsVertexMarker.ICON_CIRCLE); m.setIconSize(6)
        m.setPenWidth(2); m.setColor(stroke)
        m.setCenter(self._layer_to_map(pt)); m.show()
        self._vertex_markers.append(m)

    def _rebuild_vertex_markers(self):
        self._clear_markers()
        for pt in self.points: self._add_marker(pt)
        if self._curve_step == 1 and self._curve_mid:
            self._curve_mid_marker.setCenter(self._layer_to_map(self._curve_mid))
            self._curve_mid_marker.show()

    def _clear_markers(self):
        for m in self._vertex_markers:
            try: self.canvas.scene().removeItem(m)
            except: pass
        self._vertex_markers = []

    def activate(self): super().activate(); self._update_cursor()

    # ── Sub-operation management ──────────────────────────────────────────────

    def _cancel_current_suboperation(self):
        if self._shift_dragging:
            self._shift_dragging=False; self._shift_drag_points=[]; self._clear_preview_bands()
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Shift-drag cancelled.",level=Qgis.Info,duration=2)
            return True
        if self._mode == MODE_CURVE and self._curve_step > 0:
            self._reset_curve()
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Arc cancelled.",level=Qgis.Info,duration=2)
            self._refresh_preview(); return True
        if self._trace_mode and self._trace_start_pt is not None:
            self._trace_start_pt=None; self._trace_feature_id=None; self._trace_live_path=[]
            if self._trace_rb: self._trace_rb.reset(QgsWkbTypes.LineGeometry)
            if self._trace_snap_marker: self._trace_snap_marker.hide()
            self._clear_preview_bands(); self._refresh_preview()
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Trace segment cancelled.",level=Qgis.Info,duration=2)
            return True
        return False

    # ── Keyboard ──────────────────────────────────────────────────────────────

    def keyPressEvent(self, event):
        if not self._ensure_tool_ready(): return
        if event.isAutoRepeat(): return
        key = event.key(); mods = event.modifiers()

        if key == Qt.Key_Shift: self._shift_down = True; return

        if key == Qt.Key_Escape:
            if self._cancel_current_suboperation(): return
            if self._is_cut_mode and self.points:
                self._reset_cut_path()
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Cut path cleared.",level=Qgis.Info,duration=2); return
            if self._is_cut_mode and self._cut_target_fid is not None:
                self._cut_target_fid=None; self._clear_cut_target_highlight()
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Cut target deselected.",level=Qgis.Info,duration=2); return
            self._cancel(); return

        if key == Qt.Key_Z and (mods & Qt.ControlModifier): self._do_undo(); return
        if key == Qt.Key_Y and (mods & Qt.ControlModifier): self._do_redo(); return
        if (key==Qt.Key_D and (mods&Qt.ShiftModifier) and (mods&Qt.AltModifier)):
            self._open_shortcut_dialog(); return

        if self._matches(event,"finish_polygon"):
            if self.points: self._finish_polygon()
            return

        if self._matches(event,"delete_feature"):
            if self.points:
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Finish or cancel the shape before deleting.",
                    level=Qgis.Warning,duration=3); return
            if self._delete_candidate_fid is not None:
                self._confirm_and_delete(self._delete_candidate_fid)
            else:
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Hover over a feature to highlight it, then press Delete.",
                    level=Qgis.Info,duration=3)
            return

        if self._matches(event,"toggle_freehand"):
            while self._cancel_current_suboperation(): pass
            if   self._mode == MODE_CURVE:    self._set_mode(self._prev_mode if self._prev_mode!=MODE_CURVE else MODE_ORTHO)
            elif self._mode == MODE_ORTHO:    self._set_mode(MODE_FREEHAND)
            else:                             self._set_mode(MODE_ORTHO)
            self._refresh_preview(); return

        if self._matches(event,"toggle_curve"):
            while self._cancel_current_suboperation(): pass
            if self._mode == MODE_CURVE:
                self._reset_curve()
                self._set_mode(self._prev_mode if self._prev_mode!=MODE_CURVE else MODE_ORTHO)
            else:
                self._prev_mode=self._mode; self._reset_curve(); self._set_mode(MODE_CURVE)
            self._refresh_preview(); return

        if self._matches(event,"toggle_trace"):
            self._trace_mode = not self._trace_mode
            if not self._trace_mode:
                self._trace_start_pt=None; self._trace_feature_id=None; self._trace_live_path=[]
                for rb,gt in [(self._trace_rb,QgsWkbTypes.LineGeometry),
                              (self._pb,QgsWkbTypes.LineGeometry),
                              (self._cb,QgsWkbTypes.LineGeometry),
                              (self._tb,QgsWkbTypes.PolygonGeometry)]:
                    rb.reset(gt)
                if self._trace_snap_marker: self._trace_snap_marker.hide()
                prev=getattr(self,'_pre_trace_mode',None); self._pre_trace_mode=None
                if prev: self._set_mode(prev)
                self._update_rubber_band(); self.canvas.refresh()
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","⬛ Trace OFF",level=Qgis.Info,duration=2)
            else:
                self._pre_trace_mode=self._mode; self._set_mode(MODE_FREEHAND)
                if self.points:
                    self._trace_start_pt=QgsPointXY(self.points[-1])
                    self._trace_feature_id=None
                    self.iface.messageBar().pushMessage(
                        "Ortho Polygon",
                        "🟡 Trace ON — anchored at last vertex. Move over a feature edge; click to commit.",
                        level=Qgis.Info,duration=5)
                elif self._last_cursor_pos is not None:
                    snap_pt,snap_feat,hit = self._snap_to_feature_edge(self._last_cursor_pos)
                    if hit:
                        self._trace_start_pt=QgsPointXY(snap_pt)
                        self._trace_feature_id=snap_feat.id()
                        self.iface.messageBar().pushMessage(
                            "Ortho Polygon","🟡 Trace ON — anchor set at cursor. Click to commit.",
                            level=Qgis.Info,duration=4)
                    else:
                        self.iface.messageBar().pushMessage(
                            "Ortho Polygon","🟡 Trace ON — move over a feature edge to auto-anchor.",
                            level=Qgis.Info,duration=5)
                else:
                    self.iface.messageBar().pushMessage(
                        "Ortho Polygon","🟡 Trace ON — move over a feature edge to auto-anchor.",
                        level=Qgis.Info,duration=5)
            return

        if self._matches(event,"toggle_cut"):
            while self._cancel_current_suboperation(): pass
            if self.points:
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Finish or cancel shape before switching Cut/Draw mode.",
                    level=Qgis.Warning,duration=3); return
            self._set_cut_mode(not self._is_cut_mode); return

        if self._matches(event,"toggle_snap"):
            self._snap_enabled = not self._snap_enabled
            self.iface.messageBar().pushMessage(
                "Ortho Polygon",
                f"Vertex snapping {'ON ✔' if self._snap_enabled else 'OFF ✖'}",
                level=Qgis.Info,duration=3)
            return

    def keyReleaseEvent(self, event):
        if not self._ensure_tool_ready(): return
        if event.isAutoRepeat(): return
        if event.key() == Qt.Key_Shift:
            self._shift_down = False
            if self._shift_dragging and self._mode == MODE_CURVE:
                self._finalize_shift_drag()

    # ── Mouse ─────────────────────────────────────────────────────────────────

    def canvasMoveEvent(self, event):
        if not self._ensure_tool_ready(): return
        self._last_cursor_pos = event.pos()
        self._last_raw_cursor = self._screen_to_layer(event.pos())

        if not self.points and not (self._is_cut_mode and self._cut_target_fid is not None):
            self._update_delete_highlight(event.pos())

        if (self._mode==MODE_CURVE and self._shift_dragging and
                self._shift_down and event.buttons()&Qt.LeftButton):
            raw,_,_ = self._resolve_snap(event.pos())
            if (not self._shift_drag_points or
                    _dist(raw,self._shift_drag_points[-1])>_MIN_POINT_DIST*10):
                self._shift_drag_points.append(QgsPointXY(raw))
            self._update_shift_drag_preview(raw); self._update_markers(raw,True,False); return

        if self._trace_mode:
            if self._trace_start_pt is None:
                _ap,_af,_ah = self._snap_to_feature_edge(event.pos())
                if _ah: self._trace_start_pt=QgsPointXY(_ap); self._trace_feature_id=_af.id()
            elif self._trace_feature_id is None:
                _,_af,_ah = self._snap_to_feature_edge(event.pos())
                if _ah: self._trace_feature_id=_af.id()

        raw,was_snapped,feat = self._resolve_snap(event.pos())
        live = self._constrain(raw)
        self._update_markers(live, was_snapped, self._trace_mode and feat is not None)

        if not self.points and self._trace_start_pt is None:
            self._ortho_guide_rb.reset(QgsWkbTypes.LineGeometry); return

        if self._trace_mode and self._trace_start_pt is not None:
            self._update_trace_preview(live)
        else:
            self._update_preview(live)

        if self._is_cut_mode and self._cut_target_fid is not None and len(self.points)>=1:
            self._update_cut_line_preview(live)
        self._update_ortho_guide(live)

    def canvasPressEvent(self, event):
        if not self._ensure_tool_ready(notify=True): return
        if event.button() == Qt.LeftButton:
            if self._mode==MODE_CURVE and self._shift_down:
                self._start_shift_drag(event.pos()); return
            self._left_click(event.pos())
        elif event.button() == Qt.RightButton:
            if self.points: self._finish_polygon()
            else:           self._right_click_delete(event.pos())

    def canvasReleaseEvent(self, event):
        if not self._ensure_tool_ready(): return
        if (event.button()==Qt.LeftButton and
                self._shift_dragging and self._mode==MODE_CURVE and not self._shift_down):
            self._finalize_shift_drag()

    def _right_click_delete(self, screen_pos):
        feat = self._feature_at_screen_pos(screen_pos)
        if feat is None: return
        fid = feat.id(); self._delete_candidate_fid=fid
        self._draw_delete_highlight(feat.geometry())
        menu=QMenu(); del_action=QAction("🗑  Delete Feature",menu)
        menu.addAction(del_action)
        chosen = menu.exec_(self.canvas.mapToGlobal(screen_pos))
        if chosen == del_action: self._confirm_and_delete(fid)

    def _update_ortho_guide(self, live_pt):
        self._ortho_guide_rb.reset(QgsWkbTypes.LineGeometry)
        if (self._mode!=MODE_ORTHO or not self.points or
                self._ortho_angle is None or self._is_cut_mode): return
        origin=self.points[-1]; dx,dy=_unit_vector(self._ortho_angle)
        ext=max(self.canvas.extent().width(),self.canvas.extent().height())*2
        p1=QgsPointXY(origin.x()-dx*ext, origin.y()-dy*ext)
        p2=QgsPointXY(origin.x()+dx*ext, origin.y()+dy*ext)
        self._ortho_guide_rb.addPoint(self._layer_to_map(p1),False)
        self._ortho_guide_rb.addPoint(self._layer_to_map(p2),True)

    def _left_click(self, screen_pos):
        raw,_,feat = self._resolve_snap(screen_pos)
        cursor = self._constrain(raw)
        if self._is_cut_mode:
            if self._cut_target_fid is None: self._select_cut_target(screen_pos); return
            self._click_add_cut_point(cursor); return
        if self._trace_mode: self._handle_trace_click(cursor,feat); return
        if self.points and _dist(cursor,self.points[-1])<_MIN_POINT_DIST: return
        if   self._mode==MODE_ORTHO:    self._click_ortho(cursor)
        elif self._mode==MODE_FREEHAND: self._click_freehand(cursor)
        elif self._mode==MODE_CURVE:    self._click_curve(cursor)

    def _click_add_cut_point(self, cursor):
        if self.points and _dist(cursor,self.points[-1])<_MIN_POINT_DIST: return
        self._push_undo()
        if   self._mode==MODE_ORTHO:    self._click_ortho(cursor)
        elif self._mode==MODE_FREEHAND:
            self.points.append(QgsPointXY(cursor)); self._add_marker(cursor)
            self._update_rubber_band()
        elif self._mode==MODE_CURVE:    self._click_curve(cursor)

    def _reset_cut_path(self):
        self.points=[]; self._ortho_angle=None; self._reset_curve()
        self._undo_stack.clear(); self._redo_stack.clear()
        self._clear_markers(); self._update_rubber_band(); self._clear_preview_bands()

    def _handle_trace_click(self, cursor, feat):
        if self._trace_start_pt is None:
            if feat is None:
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Trace: click ON an existing feature edge to start.",
                    level=Qgis.Warning,duration=3); return
            self._push_undo()
            if not self.points:
                self.points.append(QgsPointXY(cursor)); self._add_marker(cursor)
                self._update_rubber_band()
            self._trace_start_pt=QgsPointXY(cursor); self._trace_feature_id=feat.id()
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Trace anchor set — move along edge and click to commit.",
                level=Qgis.Info,duration=4); return

        self._push_undo()
        path = (self._trace_live_path if len(self._trace_live_path)>=2
                else [self._trace_start_pt,cursor])
        if path and (not self.points or _dist(self.points[-1],path[0])>_MIN_POINT_DIST):
            self.points.append(QgsPointXY(path[0])); self._add_marker(path[0])
        new_verts=path[1:]
        for pt in new_verts: self.points.append(QgsPointXY(pt))
        if new_verts: self._add_marker(new_verts[-1])
        self.iface.messageBar().pushMessage(
            "Ortho Polygon",f"Trace committed: {len(new_verts)} new vertex(s).",
            level=Qgis.Success,duration=3)
        committed_end=QgsPointXY(path[-1]) if path else QgsPointXY(cursor)
        self._trace_start_pt=committed_end; self._trace_live_path=[]
        self._trace_rb.reset(QgsWkbTypes.LineGeometry)
        self._restore_angle(); self._update_rubber_band()

    def _update_trace_preview(self, live_end):
        if self._trace_start_pt is None: return
        tol_map=self.canvas.mapUnitsPerPixel()*_TRACE_SNAP_TOLERANCE_PX*4
        raw_cur=self._last_raw_cursor
        xs=[self._trace_start_pt.x(),live_end.x()]; ys=[self._trace_start_pt.y(),live_end.y()]
        if raw_cur: xs.append(raw_cur.x()); ys.append(raw_cur.y())
        bbox=QgsRectangle(min(xs)-tol_map,min(ys)-tol_map,max(xs)+tol_map,max(ys)+tol_map)
        best_path=None; best_score=float('inf')
        if self._is_layer_valid():
            try:
                for feat in self.layer.getFeatures(QgsFeatureRequest().setFilterRect(bbox)):
                    geom=feat.geometry()
                    if geom is None or geom.isEmpty(): continue
                    for ring in _extract_rings(geom):
                        if len(ring)<2: continue
                        _,sp_proj=_project_on_ring(ring,self._trace_start_pt)
                        if _dist(sp_proj,self._trace_start_pt)>tol_map: continue
                        path=_trace_path_on_ring(ring,self._trace_start_pt,live_end,
                                                 cursor_hint=self._last_raw_cursor)
                        ref=self._last_raw_cursor if self._last_raw_cursor else live_end
                        mids=path[1:-1]
                        score=(sum(_dist(p,ref) for p in mids)/len(mids) if mids else float('inf'))
                        if score<best_score: best_score=score; best_path=path; self._trace_feature_id=feat.id()
            except: pass
        if best_path is None and self._trace_feature_id is not None:
            try:
                for f in self.layer.getFeatures(QgsFeatureRequest().setFilterFid(self._trace_feature_id)):
                    best_path=_compute_trace_path(f.geometry(),self._trace_start_pt,live_end); break
            except: pass
        if best_path is None: best_path=[self._trace_start_pt,live_end]
        self._trace_live_path=best_path
        self._trace_rb.reset(QgsWkbTypes.LineGeometry)
        for i,p in enumerate(best_path):
            self._trace_rb.addPoint(self._layer_to_map(p),i==len(best_path)-1)
        self._cb.reset(QgsWkbTypes.LineGeometry)
        if len(self.points)>=2 and not self._is_cut_mode:
            self._cb.addPoint(self._layer_to_map(live_end),False)
            self._cb.addPoint(self._layer_to_map(self.points[0]),True)
        self._tb.reset(QgsWkbTypes.PolygonGeometry)
        if not self._is_cut_mode:
            all_pts=list(self.points)+(best_path[1:] if len(best_path)>1 else [live_end])
            if len(all_pts)>=3:
                for p in all_pts: self._tb.addPoint(self._layer_to_map(p),False)
                self._tb.addPoint(self._layer_to_map(all_pts[0]),True)

    def _click_freehand(self, pt):
        self._push_undo(); self.points.append(QgsPointXY(pt))
        self._add_marker(pt); self._update_rubber_band()

    def _click_ortho(self, cursor):
        self._push_undo()
        if len(self.points)<2:
            self.points.append(QgsPointXY(cursor)); self._add_marker(cursor)
            if len(self.points)==2:
                self._ortho_angle=(_seg_angle(self.points[0],self.points[1])+_HALF_PI)%_TWO_PI
        else:
            if self._ortho_angle is None: self._restore_angle()
            if self._ortho_angle is None:
                self.points.append(QgsPointXY(cursor)); self._add_marker(cursor)
                self._update_rubber_band(); return
            constrained=_project_onto_ray(self.points[-1],self._ortho_angle,cursor)
            if _dist(constrained,self.points[-1])<_MIN_POINT_DIST:
                self._undo_stack.pop(); return
            self.points.append(QgsPointXY(constrained)); self._add_marker(constrained)
            self._ortho_angle=(self._ortho_angle+_HALF_PI)%_TWO_PI
        self._update_rubber_band()

    def _click_curve(self, cursor):
        if not self.points:
            self._push_undo(); self.points.append(QgsPointXY(cursor))
            self._add_marker(cursor); self._update_rubber_band(); return
        if self._curve_step==0:
            if _dist(cursor,self.points[-1])<_MIN_CURVE_MID:
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Mid-point too close.",level=Qgis.Warning,duration=2); return
            self._curve_mid=QgsPointXY(cursor); self._curve_step=1
            self._curve_mid_marker.setCenter(self._layer_to_map(cursor)); self._curve_mid_marker.show()
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Arc mid-point set — click end-point.",level=Qgis.Info,duration=3); return
        if self._curve_step==1:
            arc_start=self.points[-1]; arc_mid=self._curve_mid; arc_end=cursor
            if (_dist(arc_start,arc_mid)<_MIN_POINT_DIST or
                    _dist(arc_mid,arc_end)<_MIN_POINT_DIST or
                    _dist(arc_start,arc_end)<_MIN_POINT_DIST):
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Arc points too close.",level=Qgis.Warning,duration=3)
                self._reset_curve(); return
            arc_pts=_make_arc(arc_start,arc_mid,arc_end,_MAX_ARC_VERTS)
            if not arc_pts or len(arc_pts)<3:
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Could not generate valid arc.",level=Qgis.Warning,duration=3)
                self._reset_curve(); return
            self._push_undo()
            new_pts=arc_pts[1:]
            for p in new_pts: self.points.append(QgsPointXY(p))
            self._add_marker(new_pts[-1])
            self.iface.messageBar().pushMessage(
                "Ortho Polygon",f"Arc added: {len(new_pts)} new vertices.",
                level=Qgis.Success,duration=3)
            self._reset_curve(); self._restore_angle(); self._update_rubber_band()

    def _reset_curve(self):
        self._curve_step=0; self._curve_mid=None
        if self._curve_mid_marker: self._curve_mid_marker.hide()

    def _start_shift_drag(self, screen_pos):
        raw,_,_=self._resolve_snap(screen_pos)
        if not self.points:
            self._push_undo(); self.points.append(QgsPointXY(raw))
            self._add_marker(raw); self._update_rubber_band()
        self._shift_dragging=True; self._shift_drag_points=[QgsPointXY(self.points[-1]),QgsPointXY(raw)]

    def _finalize_shift_drag(self):
        if not self._shift_dragging: return
        drag_pts=self._shift_drag_points; self._shift_dragging=False; self._shift_drag_points=[]
        if len(drag_pts)<3:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Need at least 3 drag points.",level=Qgis.Warning,duration=3)
            self._clear_preview_bands(); return
        curve_pts=_make_shift_drag_curve(drag_pts,_MAX_ARC_VERTS)
        if not curve_pts or len(curve_pts)<3:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Could not generate curve.",level=Qgis.Warning,duration=3)
            self._clear_preview_bands(); return
        self._push_undo()
        new_pts=curve_pts[1:]
        for p in new_pts: self.points.append(QgsPointXY(p))
        self._add_marker(new_pts[-1])
        self.iface.messageBar().pushMessage(
            "Ortho Polygon",f"Drag curve: {len(new_pts)} vertices.",level=Qgis.Success,duration=3)
        self._restore_angle(); self._update_rubber_band()

    def _update_shift_drag_preview(self, cursor):
        if len(self._shift_drag_points)<2: return
        preview=list(self._shift_drag_points)+[cursor]
        curve_pts=(_make_shift_drag_curve(preview,_MAX_ARC_VERTS) if len(preview)>=3 else preview)
        self._pb.reset(QgsWkbTypes.LineGeometry)
        if curve_pts:
            for i,p in enumerate(curve_pts):
                self._pb.addPoint(self._layer_to_map(p), i==len(curve_pts)-1)
        self._cb.reset(QgsWkbTypes.LineGeometry)
        if len(self.points)>=2 and curve_pts and not self._is_cut_mode:
            self._cb.addPoint(self._layer_to_map(curve_pts[-1]),False)
            self._cb.addPoint(self._layer_to_map(self.points[0]),True)
        self._tb.reset(QgsWkbTypes.PolygonGeometry)
        if not self._is_cut_mode:
            all_pts=list(self.points)+(curve_pts[1:] if len(curve_pts)>1 else [])
            if len(all_pts)>=3:
                for p in all_pts: self._tb.addPoint(self._layer_to_map(p),False)
                self._tb.addPoint(self._layer_to_map(all_pts[0]),True)

    def _update_cut_line_preview(self, live_pt):
        self._cut_preview_rb.reset(QgsWkbTypes.LineGeometry)
        if not self.points: return
        all_pts=list(self.points)+[live_pt]
        for i,p in enumerate(all_pts):
            self._cut_preview_rb.addPoint(self._layer_to_map(p), i==len(all_pts)-1)

    # ── Finish ────────────────────────────────────────────────────────────────

    def _finish_polygon(self):
        if self._is_cut_mode: self._finish_cut()
        else:                 self._finish_draw()

    def _finish_draw(self):
        if len(self.points)<3:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Need at least 3 points.",level=Qgis.Warning,duration=3); return
        ring=list(self.points)
        if (self._mode==MODE_ORTHO and self._ortho_angle is not None and len(self.points)>=3):
            last=self.points[-1]; od=_unit_vector(self._ortho_angle)
            bd=_unit_vector(_seg_angle(self.points[0],self.points[1]))
            closing=_line_intersection(last,od[0],od[1],self.points[0],bd[0],bd[1])
            if closing is None:
                closing=QgsPointXY(self.points[0])
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Closing lines parallel — snapping to P1.",
                    level=Qgis.Warning,duration=3)
            ring.append(closing)
        ring.append(ring[0])
        geom=QgsGeometry.fromPolygonXY([ring])
        if geom.isEmpty():
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Generated geometry is empty.",level=Qgis.Critical,duration=5)
            self._reset(); return
        errors=geom.validateGeometry()
        if errors:
            fixed=geom.makeValid()
            if fixed and not fixed.isEmpty(): geom=fixed
        geom,should_commit=self._resolve_overlap(geom)
        if not should_commit: self._reset(); return
        if self._commit_feature(geom):
            self.iface.messageBar().pushMessage(
                "Ortho Polygon",
                f"Polygon committed — {len(ring)-1} vertices [{self._mode}].",
                level=Qgis.Success,duration=4)
        self._reset()

    def _finish_cut(self):
        if self._cut_target_fid is None:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","No cut target selected.",level=Qgis.Warning,duration=3); return
        if len(self.points)<2:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Need at least 2 cut path points.",level=Qgis.Warning,duration=3); return
        cut_pts=list(self.points)
        if self._is_closed_cut(cut_pts): self._execute_polygon_cut(cut_pts)
        else:                            self._execute_line_cut(cut_pts)
        self._reset()

    def _resolve_overlap(self, new_geom):
        if not self._is_layer_valid(): return new_geom,True
        try:
            req=QgsFeatureRequest().setFilterRect(new_geom.boundingBox()); partial=[]
            for feat in self.layer.getFeatures(req):
                ex=feat.geometry()
                if ex is None or ex.isEmpty(): continue
                inter=new_geom.intersection(ex)
                if inter is None or inter.isEmpty() or inter.area()<1e-10: continue
                if ex.contains(new_geom) or new_geom.contains(ex): continue
                partial.append(feat)
            if not partial: return new_geom,True
            msg=(f"The new polygon partially overlaps {len(partial)} existing feature(s).\n\n"
                 "  Yes    →  keep as-is (allow the overlap)\n"
                 "  No     →  remove the overlapping area from the NEW polygon\n"
                 "  Cancel →  discard the new polygon entirely")
            reply=QMessageBox.question(None,"Overlap Detected",msg,
                QMessageBox.Yes|QMessageBox.No|QMessageBox.Cancel,QMessageBox.No)
            if reply==QMessageBox.Cancel:
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Polygon discarded.",level=Qgis.Warning,duration=3)
                return new_geom,False
            if reply==QMessageBox.No:
                result=QgsGeometry(new_geom)
                for feat in partial:
                    result=result.difference(feat.geometry())
                    if result is None or result.isEmpty():
                        self.iface.messageBar().pushMessage(
                            "Ortho Polygon","Removing overlap left empty polygon — discarded.",
                            level=Qgis.Warning,duration=4)
                        return new_geom,False
                return result,True
            return new_geom,True
        except Exception as e:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon",f"Overlap check error: {e}",level=Qgis.Warning,duration=4)
            return new_geom,True

    def _commit_feature(self, geom):
        """Commit a new polygon feature to the layer.

        CRITICAL FIX: Before calling layer.addFeature() we explicitly reproject
        the geometry from the project/canvas CRS to the GDB's native CRS.

        WHY: The canvas works in project CRS (e.g. EPSG:32643 UTM). This tool
        builds geometry in that CRS.  When the layer CRS is "()" QGIS does NOT
        auto-reproject on write → OGR receives UTM values → "Cannot encode X value".

        HOW: reproject_geometry_to_gdb() (from layer_fix) reads the GDB's true
        CRS from the engine (GDAL-read WKT, reliable even when layer.crs()="()"),
        builds a QgsCoordinateTransform, and applies it.

        After addFeature() fires featureAdded → _validate_gdb_geometry in
        layer_fix.py. The early-exit bounds check there sees coordinates already
        in GDB CRS and skips double-reprojection.
        """
        if not self._is_layer_valid():
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Layer is not valid.",level=Qgis.Critical,duration=5)
            return False

        # ── Reproject geometry from project CRS → GDB native CRS ─────────
        # Must happen BEFORE addFeature(), not after, because the edit buffer
        # sends whatever geometry we add directly to OGR on commitChanges().
        if self._engine is not None:
            try:
                from .layer_fix import reproject_geometry_to_gdb
                geom = reproject_geometry_to_gdb(geom, self._engine, self.layer)
            except Exception as e:
                log.warning("_commit_feature: reproject failed: %s", e)

        already=self.layer.isEditable()
        if not already and not self.layer.startEditing():
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Cannot start editing.",level=Qgis.Critical,duration=5)
            return False

        feat=self._create_feature_with_defaults(geom)
        accepted=self._open_feature_form(feat)
        if not accepted:
            if not already: self.layer.rollBack()
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Feature creation cancelled.",level=Qgis.Info,duration=3)
            return False

        if not self.layer.addFeature(feat):
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Failed to add feature.",level=Qgis.Critical,duration=5)
            if not already: self.layer.rollBack()
            return False

        if not already:
            if not self.layer.commitChanges():
                errs=self.layer.commitErrors()
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon",f"Commit failed: {'; '.join(errs)}",
                    level=Qgis.Critical,duration=8)
                self.layer.rollBack(); return False
        return True

    def _create_feature_with_defaults(self, geom):
        feat=None
        try: feat=QgsVectorLayerUtils.createFeature(self.layer, geometry=geom)
        except TypeError:
            try: feat=QgsVectorLayerUtils.createFeature(self.layer)
            except: feat=None
        except: feat=None
        if feat is None or not feat.isValid():
            feat=QgsFeature(self.layer.fields())
            for idx in range(len(self.layer.fields())):
                try: feat.setAttribute(idx, self.layer.defaultValue(idx))
                except: continue
        feat.setGeometry(geom); return feat

    def _open_feature_form(self, feat):
        try: return bool(self.iface.openFeatureForm(self.layer, feat, False))
        except TypeError:
            try: return bool(self.iface.openFeatureForm(self.layer, feat, False, True))
            except: pass
        except: pass
        self.iface.messageBar().pushMessage(
            "Ortho Polygon","Could not open the attribute form.",level=Qgis.Critical,duration=5)
        return False

    # ── Cut ───────────────────────────────────────────────────────────────────

    def _get_target_feature(self):
        if self._cut_target_fid is None or not self._is_layer_valid(): return None
        try:
            for f in self.layer.getFeatures(
                    QgsFeatureRequest().setFilterFid(self._cut_target_fid)): return f
        except: pass
        return None

    def _is_closed_cut(self, pts):
        if len(pts)<3: return False
        d=_dist(pts[0],pts[-1])
        xs=[p.x() for p in pts]; ys=[p.y() for p in pts]
        diag=math.hypot(max(xs)-min(xs), max(ys)-min(ys))
        return d <= max(1e-9, diag*_CLOSED_CUT_THRESHOLD)

    def _execute_line_cut(self, cut_pts):
        target=self._get_target_feature()
        if target is None:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Cut target not found — cancelled.",level=Qgis.Warning,duration=4); return
        orig=target.geometry()
        if orig is None or orig.isEmpty():
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Target has no geometry.",level=Qgis.Warning,duration=3); return
        cut_geom=QgsGeometry.fromPolylineXY(cut_pts)
        if cut_geom.isEmpty():
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Invalid cut line.",level=Qgis.Warning,duration=3); return
        if not orig.intersects(cut_geom):
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Cut line does not intersect the target polygon.",
                level=Qgis.Warning,duration=4); return
        already=self.layer.isEditable()
        if not already and not self.layer.startEditing():
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Cannot start editing.",level=Qgis.Critical,duration=5); return
        try:
            ext_pts=self._extend_cut_line(cut_pts,orig)
            work=QgsGeometry(orig); result=self._safe_split(work,ext_pts)
            if result is None or not result[1]:
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon",
                    "Split failed — ensure cut line crosses the target polygon fully.",
                    level=Qgis.Warning,duration=4)
                if not already: self.layer.rollBack(); return
            _,new_geoms=result
            if not self.layer.changeGeometry(target.id(),work):
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Failed to update target geometry.",level=Qgis.Critical,duration=5)
                if not already: self.layer.rollBack(); return
            new_count=0
            for g in new_geoms:
                if g is None or g.isEmpty(): continue
                nf=QgsFeature(self.layer.fields()); nf.setAttributes(target.attributes())
                nf.setGeometry(g)
                if self.layer.addFeature(nf): new_count+=1
            if not already:
                if not self.layer.commitChanges():
                    errs=self.layer.commitErrors()
                    self.iface.messageBar().pushMessage(
                        "Ortho Polygon",f"Cut commit failed: {'; '.join(errs)}",
                        level=Qgis.Critical,duration=5)
                    self.layer.rollBack(); return
            self.iface.messageBar().pushMessage(
                "Ortho Polygon",f"Line cut complete — {new_count+1} part(s) created.",
                level=Qgis.Success,duration=4)
        except Exception as e:
            if not already: self.layer.rollBack()
            self.iface.messageBar().pushMessage(
                "Ortho Polygon",f"Line cut error: {e}",level=Qgis.Critical,duration=5)

    def _execute_polygon_cut(self, cut_pts):
        target=self._get_target_feature()
        if target is None:
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Cut target not found — cancelled.",level=Qgis.Warning,duration=4); return
        ring=list(cut_pts)
        if _dist(ring[0],ring[-1])>_MIN_POINT_DIST: ring.append(ring[0])
        cutter=QgsGeometry.fromPolygonXY([ring])
        if cutter.isEmpty():
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Invalid cut polygon.",level=Qgis.Warning,duration=3); return
        orig=target.geometry()
        if orig is None or orig.isEmpty() or not orig.intersects(cutter):
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Cut polygon does not intersect the target.",
                level=Qgis.Warning,duration=4); return
        already=self.layer.isEditable()
        if not already and not self.layer.startEditing():
            self.iface.messageBar().pushMessage(
                "Ortho Polygon","Cannot start editing.",level=Qgis.Critical,duration=5); return
        try:
            outside=orig.difference(cutter); inside=orig.intersection(cutter)
            parts=[p for p in (self._explode(outside)+self._explode(inside))
                   if p is not None and not p.isEmpty()]
            if len(parts)<2:
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Polygon cut produced <2 parts — no change.",
                    level=Qgis.Warning,duration=4)
                if not already: self.layer.rollBack(); return
            if not self.layer.changeGeometry(target.id(),parts[0]):
                self.iface.messageBar().pushMessage(
                    "Ortho Polygon","Failed to update target geometry.",level=Qgis.Critical,duration=5)
                if not already: self.layer.rollBack(); return
            new_count=0
            for g in parts[1:]:
                nf=QgsFeature(self.layer.fields()); nf.setAttributes(target.attributes())
                nf.setGeometry(g)
                if self.layer.addFeature(nf): new_count+=1
            if not already:
                if not self.layer.commitChanges():
                    errs=self.layer.commitErrors()
                    self.iface.messageBar().pushMessage(
                        "Ortho Polygon",f"Cut commit failed: {'; '.join(errs)}",
                        level=Qgis.Critical,duration=5)
                    self.layer.rollBack(); return
            self.iface.messageBar().pushMessage(
                "Ortho Polygon",f"Polygon cut complete — {new_count+1} part(s) created.",
                level=Qgis.Success,duration=4)
        except Exception as e:
            if not already: self.layer.rollBack()
            self.iface.messageBar().pushMessage(
                "Ortho Polygon",f"Polygon cut error: {e}",level=Qgis.Critical,duration=5)

    def _safe_split(self, geom, pts):
        try: r=geom.splitGeometry(pts,False)
        except TypeError:
            try: r=geom.splitGeometry(pts,False,[])
            except: return None
        except: return None
        if r is None or not isinstance(r,tuple) or len(r)<2: return None
        ok=(r[0]==0)
        try:
            if hasattr(Qgis,'GeometryOperationResult'):
                ok=ok or (r[0]==Qgis.GeometryOperationResult.Success)
        except: pass
        return (r[0],r[1]) if ok and r[1] else None

    def _explode(self, geom):
        if geom is None or geom.isEmpty(): return []
        if geom.isMultipart():
            polys=geom.asMultiPolygon()
            return [QgsGeometry.fromPolygonXY(p) for p in polys] if polys else []
        return [QgsGeometry(geom)]

    def _extend_cut_line(self, pts, feat_geom):
        if len(pts)<2: return pts
        pts=[QgsPointXY(p) for p in pts]
        bbox=feat_geom.boundingBox()
        ext=max(1.0, math.hypot(bbox.width(),bbox.height())*2.0)
        def _extend_end(p1,p2):
            dx,dy=p1.x()-p2.x(),p1.y()-p2.y(); n=math.hypot(dx,dy)
            if n>_MIN_POINT_DIST: return QgsPointXY(p1.x()+dx/n*ext, p1.y()+dy/n*ext)
            return p1
        pts[0]=_extend_end(pts[0],pts[1]); pts[-1]=_extend_end(pts[-1],pts[-2]); return pts

    def _cancel(self):
        self.iface.messageBar().pushMessage(
            "Ortho Polygon","Cancelled.",level=Qgis.Warning,duration=2)
        self._reset()

    # ── Rubber bands ──────────────────────────────────────────────────────────

    def _update_rubber_band(self):
        self._clear_preview_bands(); self._rb.reset(QgsWkbTypes.PolygonGeometry)
        if self._is_cut_mode:
            self._eb.reset(QgsWkbTypes.LineGeometry)
            if len(self.points)>=2:
                for i,p in enumerate(self.points):
                    self._eb.addPoint(self._layer_to_map(p), i==len(self.points)-1)
            return
        self._eb.reset(QgsWkbTypes.LineGeometry)
        if len(self.points)>=2:
            for i,p in enumerate(self.points):
                self._eb.addPoint(self._layer_to_map(p), i==len(self.points)-1)

    def _update_preview(self, live_pt):
        self._pb.reset(QgsWkbTypes.LineGeometry)
        if self._mode==MODE_CURVE and self._curve_step==1 and self._curve_mid:
            arc_start=self.points[-1] if self.points else live_pt
            preview=_make_arc(arc_start,self._curve_mid,live_pt,_MAX_ARC_VERTS)
            if preview and len(preview)>=2:
                for i,p in enumerate(preview):
                    self._pb.addPoint(self._layer_to_map(p), i==len(preview)-1)
            else: self._draw_live_edge(live_pt)
        else: self._draw_live_edge(live_pt)
        self._cb.reset(QgsWkbTypes.LineGeometry)
        if len(self.points)>=2 and not self._is_cut_mode:
            self._cb.addPoint(self._layer_to_map(live_pt),False)
            self._cb.addPoint(self._layer_to_map(self.points[0]),True)
        self._tb.reset(QgsWkbTypes.PolygonGeometry)
        if len(self.points)>=2 and not self._is_cut_mode:
            all_pts=list(self.points)+[live_pt]
            for p in all_pts: self._tb.addPoint(self._layer_to_map(p),False)
            self._tb.addPoint(self._layer_to_map(all_pts[0]),True)

    def _draw_live_edge(self, live_pt):
        if self.points: self._pb.addPoint(self._layer_to_map(self.points[-1]),False)
        self._pb.addPoint(self._layer_to_map(live_pt),True)

    def _clear_preview_bands(self):
        self._pb.reset(QgsWkbTypes.LineGeometry); self._cb.reset(QgsWkbTypes.LineGeometry)
        self._tb.reset(QgsWkbTypes.PolygonGeometry); self._trace_rb.reset(QgsWkbTypes.LineGeometry)
        self._cut_preview_rb.reset(QgsWkbTypes.LineGeometry)
        self._ortho_guide_rb.reset(QgsWkbTypes.LineGeometry)

    # ── Reset / Deactivate ────────────────────────────────────────────────────

    def _reset(self):
        self.points=[]; self._mode=MODE_FREEHAND if self._trace_mode else MODE_ORTHO
        self._prev_mode=self._mode; self._ortho_angle=None
        self._shift_down=False; self._shift_dragging=False; self._shift_drag_points=[]
        self._trace_start_pt=None; self._trace_feature_id=None; self._trace_live_path=[]
        self._last_cursor_pos=None; self._last_raw_cursor=None
        self._undo_stack=[]; self._redo_stack=[]; self._cut_target_fid=None
        self._reset_curve()
        if self._snap_marker: self._snap_marker.hide()
        if self._trace_snap_marker: self._trace_snap_marker.hide()
        self._clear_markers(); self._apply_colors(); self._update_cursor()
        self._clear_cut_target_highlight()
        for band,gt in [
            (self._rb,QgsWkbTypes.PolygonGeometry),(self._eb,QgsWkbTypes.LineGeometry),
            (self._pb,QgsWkbTypes.LineGeometry),(self._cb,QgsWkbTypes.LineGeometry),
            (self._tb,QgsWkbTypes.PolygonGeometry),(self._trace_rb,QgsWkbTypes.LineGeometry),
            (self._cut_preview_rb,QgsWkbTypes.LineGeometry),
            (self._ortho_guide_rb,QgsWkbTypes.LineGeometry)]:
            band.reset(gt)

    def deactivate(self):
        self._reset(); self._trace_mode=False; self._is_cut_mode=False
        self._delete_candidate_fid=None
        rubber_bands=[self._rb,self._eb,self._pb,self._cb,self._tb,
                      self._trace_rb,self._cut_preview_rb,self._ortho_guide_rb,
                      self._delete_rb,self._cut_target_rb]
        for rb in rubber_bands:
            try:
                if rb is not None: self.canvas.scene().removeItem(rb)
            except: pass
        for m in [self._snap_marker,self._trace_snap_marker,self._curve_mid_marker]:
            try:
                if m is not None: self.canvas.scene().removeItem(m)
            except: pass
        self._clear_markers()
        self._rb=self._eb=self._pb=self._cb=self._tb=None
        self._trace_rb=self._cut_preview_rb=self._ortho_guide_rb=None
        self._delete_rb=self._cut_target_rb=None
        self._snap_marker=self._trace_snap_marker=self._curve_mid_marker=None
        super().deactivate()