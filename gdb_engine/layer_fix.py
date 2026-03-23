


"""
layer_fix.py
Applies ValueMap / DateTime / Range widgets and injects cascading form init.
Works with ANY GDB schema -- field names are read from metadata, not hard-coded.

ROOT CAUSE OF "Cannot encode X value":
  QGIS digitizes in the project/canvas CRS (e.g. EPSG:32643 UTM).
  When the layer CRS is empty "()" QGIS does NOT reproject coordinates
  when writing — it sends raw canvas coordinates to OGR. If those do not
  match the layer's native FileGDB CRS / fixed-point XY domain, OGR rejects
  them with errors like "Cannot encode X value".

THE REAL FIX (_validate_gdb_geometry + beforeCommitChanges sweep):
  1. Read the GDB's native CRS from the engine's stored WKT.
     (GDAL's GetSpatialRef reads it correctly even when QGIS shows "()".)
  2. If geometry coords are already within the spatial domain → nothing to do.
     (Early-exit prevents double-reprojection when _commit_feature or other
      code has already corrected the geometry.)
  3. Otherwise reproject project-CRS → GDB-native-CRS explicitly.
  4. Re-check every pending added/changed geometry right before commit so
     negative-FID edit-buffer features cannot slip past the live hooks.
  5. OGR then writes native coordinates → within domain → no error.
"""

import logging
import math

from qgis.core import (
    QgsVectorLayer, QgsEditorWidgetSetup, QgsEditFormConfig,
    QgsCategorizedSymbolRenderer, QgsRendererCategory, QgsSymbol, QgsWkbTypes,
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject,
    QgsFeatureRequest, QgsGeometry, Qgis,
)
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QComboBox, QLineEdit

from .gdb_engine import get_engine, register_engine, get_gdb_path, get_ogr_layer_name

log = logging.getLogger("GDBEngine")
_GEOM_FIX_GUARD_PROP = "gdb_engine_geom_fixing"


# ---------------------------------------------------------------------------
#  CRS helpers  (public — imported by ortho_polygon_tool)
# ---------------------------------------------------------------------------

def get_gdb_native_crs(engine, *layer_names):
    """Build QgsCoordinateReferenceSystem from the engine's stored WKT.

    Uses engine WKT (from GDAL's GetSpatialRef) rather than layer.crs()
    because layer.crs() is unreliable for FileGDB (often shows as "()"
    in QGIS while GDAL reads the SRS correctly).

    This is the coordinate system the GDB file uses internally; all
    geometries must be in this CRS when handed to OGR for writing.
    """
    for name in layer_names:
        if not name:
            continue
        wkt = engine.get_layer_crs_wkt(name)
        if not wkt:
            continue
        crs = QgsCoordinateReferenceSystem()
        crs.createFromWkt(wkt)
        if crs.isValid():
            return crs
    return None


def reproject_geometry_to_gdb(geom, engine, layer):
    """Reproject *geom* from the project CRS to the GDB's native CRS.

    Returns the reprojected geometry, or the original if no reprojection
    is possible / needed.  Used by OrthogonalPolygonTool._commit_feature
    as an explicit pre-commit reproject before layer.addFeature().
    """
    if geom is None or geom.isNull() or geom.isEmpty():
        return geom

    ogr_name = get_ogr_layer_name(layer)
    gdb_crs  = get_gdb_native_crs(engine, ogr_name, layer.name())
    bounds   = engine.get_spatial_domain(ogr_name) or engine.get_spatial_domain(layer.name())
    if gdb_crs is None or not gdb_crs.isValid():
        return geom   # nothing to do
    if _geometry_looks_native_for_gdb(geom, bounds, gdb_crs):
        return geom

    reprojected, source_id = _reproject_geometry_candidates(
        geom, gdb_crs, bounds, _candidate_source_crses(layer, gdb_crs))
    if reprojected is not geom:
        log.debug("Reprojected geometry %s → %s", source_id, gdb_crs.authid())
    return reprojected


def _ensure_layer_crs(layer, engine):
    """Assign the GDB's native CRS to the layer if QGIS shows it as '()'.

    Best-effort: even if this doesn't take effect mid-session (layer already
    in edit mode), _validate_gdb_geometry handles the write-time fix.
    """
    if layer is None:
        return False
    ogr_name = get_ogr_layer_name(layer)
    crs = get_gdb_native_crs(engine, ogr_name, layer.name())
    existing = layer.crs()

    if crs is None:
        if existing.isValid() and existing.authid():
            return True
        log.warning(
            "_ensure_layer_crs: no CRS found for '%s'. "
            "_validate_gdb_geometry will still reproject on write.", ogr_name)
        return False

    if existing.isValid() and existing.authid() and existing == crs:
        return True

    if existing.isValid() and existing.authid() and existing != crs:
        log.info(
            "Overriding layer CRS for '%s': %s → %s",
            layer.name(), existing.authid(), crs.authid())

    layer.setCrs(crs)
    log.info("CRS assigned to layer '%s': %s", layer.name(), crs.authid())
    return True


def _set_geometry_fix_guard(layer, enabled):
    layer.setCustomProperty(_GEOM_FIX_GUARD_PROP, 1 if enabled else 0)


def _geometry_fix_guard(layer):
    return bool(layer.customProperty(_GEOM_FIX_GUARD_PROP, 0))


def _get_edit_buffer_feature(layer, fid):
    edit_buffer = None
    try:
        edit_buffer = layer.editBuffer()
    except Exception:
        edit_buffer = None

    feat = None
    try:
        feat = layer.getFeature(fid)
    except Exception:
        feat = None

    if feat is None or not feat.isValid():
        if edit_buffer is not None:
            try:
                added = edit_buffer.addedFeatures() or {}
                if fid in added:
                    feat = added[fid]
            except Exception:
                feat = None

    if feat is None or not feat.isValid():
        try:
            request = QgsFeatureRequest().setFilterFid(fid)
            for candidate in layer.getFeatures(request):
                if candidate.isValid():
                    feat = candidate
                    break
        except Exception:
            feat = None

    if feat is None or not feat.isValid():
        return None

    if edit_buffer is not None:
        try:
            changed = edit_buffer.changedGeometries() or {}
            if fid in changed and changed[fid] is not None and not changed[fid].isNull():
                feat.setGeometry(changed[fid])
        except Exception:
            pass

    return feat


def _pending_geometry_ids(layer):
    ids = set()
    try:
        edit_buffer = layer.editBuffer()
    except Exception:
        edit_buffer = None
    if edit_buffer is None:
        return ids
    try:
        ids.update(edit_buffer.addedFeatures().keys())
    except Exception:
        pass
    try:
        ids.update(edit_buffer.changedGeometries().keys())
    except Exception:
        pass
    return ids


def _candidate_source_crses(layer, gdb_crs):
    candidates = []
    project_crs = QgsProject.instance().crs()
    layer_crs = layer.crs()
    for crs in (project_crs, layer_crs):
        if crs is None or not crs.isValid() or not crs.authid():
            continue
        if gdb_crs is not None and gdb_crs.isValid() and crs == gdb_crs:
            continue
        if any(existing == crs for existing in candidates):
            continue
        candidates.append(crs)
    return candidates


def _rect_within_bounds(rect, bounds, pad=0.001):
    if bounds is None:
        return False
    if math.isnan(rect.xMinimum()) or math.isnan(rect.yMinimum()):
        return False
    return (
        rect.xMinimum() >= bounds['xmin'] - pad and
        rect.xMaximum() <= bounds['xmax'] + pad and
        rect.yMinimum() >= bounds['ymin'] - pad and
        rect.yMaximum() <= bounds['ymax'] + pad
    )


def _geometry_looks_native_for_gdb(geom, bounds, gdb_crs):
    if geom is None or geom.isNull() or geom.isEmpty():
        return False
    rect = geom.boundingBox()
    if math.isnan(rect.xMinimum()) or math.isnan(rect.yMinimum()):
        return False
    if gdb_crs is not None and gdb_crs.isValid() and gdb_crs.isGeographic():
        # FileGDB geographic layers often have very large XY domains, so
        # bounds alone are not enough. Require plausible lon/lat values.
        return (
            rect.xMinimum() >= -180.1 and rect.xMaximum() <= 180.1 and
            rect.yMinimum() >= -90.1 and rect.yMaximum() <= 90.1
        )
    return _rect_within_bounds(rect, bounds)


def _reproject_geometry_candidates(geom, gdb_crs, bounds, candidates):
    if geom is None or geom.isNull() or geom.isEmpty():
        return geom, None
    if gdb_crs is None or not gdb_crs.isValid():
        return geom, None

    for source_crs in candidates:
        try:
            xform = QgsCoordinateTransform(source_crs, gdb_crs, QgsProject.instance())
            result = QgsGeometry(geom)
            result.transform(xform)
            if result.isNull() or result.isEmpty():
                continue
            if _geometry_looks_native_for_gdb(result, bounds, gdb_crs):
                return result, source_crs.authid()
        except Exception as exc:
            log.debug(
                "Candidate reprojection failed %s → %s: %s",
                source_crs.authid(), gdb_crs.authid(), exc)

    return geom, None


def _apply_geometry_to_edit_buffer(layer, fid, geom):
    try:
        if layer.changeGeometry(fid, geom):
            return True
    except Exception:
        pass

    try:
        edit_buffer = layer.editBuffer()
    except Exception:
        edit_buffer = None
    if edit_buffer is not None:
        try:
            result = edit_buffer.changeGeometry(fid, geom)
            if result is not False:
                return True
        except Exception:
            pass

    feat = _get_edit_buffer_feature(layer, fid)
    if feat is not None and feat.isValid():
        try:
            feat.setGeometry(geom)
            if layer.updateFeature(feat):
                return True
        except Exception:
            pass

    return False


def _remove_feature_from_edit_buffer(layer, fid):
    try:
        if layer.deleteFeature(fid):
            return True
    except Exception:
        pass

    try:
        edit_buffer = layer.editBuffer()
    except Exception:
        edit_buffer = None
    if edit_buffer is not None:
        try:
            result = edit_buffer.deleteFeature(fid)
            if result is not False:
                return True
        except Exception:
            pass

    return False


def _validate_pending_gdb_geometries(layer, engine):
    if not layer.isEditable() or _geometry_fix_guard(layer):
        return
    fids = _pending_geometry_ids(layer)
    if not fids:
        return
    _set_geometry_fix_guard(layer, True)
    try:
        for fid in sorted(fids):
            _validate_gdb_geometry(layer, engine, fid)
    finally:
        _set_geometry_fix_guard(layer, False)


# ---------------------------------------------------------------------------
#  Widget helpers
# ---------------------------------------------------------------------------

def _find(dlg, name):
    name_lower = name.lower()
    for cls in (QComboBox, QLineEdit):
        w = dlg.findChild(cls, name)
        if w:
            return w
    for cls in (QComboBox, QLineEdit):
        for c in dlg.findChildren(cls):
            if c.objectName().lower() == name_lower:
                return c
    return None


def _get_feature_value(feature, field_name):
    try:
        return feature[field_name]
    except (KeyError, Exception):
        pass
    fl = field_name.lower()
    for i in range(feature.fields().count()):
        if feature.fields().at(i).name().lower() == fl:
            return feature[i]
    return None


def _find_field(layer, field_name):
    fields = layer.fields()
    idx = fields.indexFromName(field_name)
    if idx >= 0:
        return fields.at(idx)
    wanted = field_name.lower()
    for i in range(fields.count()):
        field = fields.at(i)
        if field.name().lower() == wanted:
            return field
    return None


def _normalize_code(code):
    if code is None:
        return ''
    try:
        return str(int(float(str(code))))
    except (ValueError, TypeError):
        return str(code).strip()


def _coerce_code_for_field(field, code):
    if code is None:
        return None
    text = str(code).strip()
    if field is None:
        return text
    if not field.isNumeric():
        return text
    type_name = (field.typeName() or '').lower()
    try:
        num = float(text)
    except (ValueError, TypeError):
        return text
    if any(token in type_name for token in ('real', 'double', 'float', 'decimal')):
        return num
    return int(num)


def _build_value_map(domain_values, field):
    return [
        {label: _coerce_code_for_field(field, code)}
        for code, label in sorted(domain_values.items(), key=lambda x: x[1])
    ]


def _fill_dependent(widget, domain_map, subtype_code, field=None):
    key = _normalize_code(subtype_code)
    values = domain_map.get(key, {})
    if not isinstance(widget, QComboBox):
        return
    prev = widget.currentData()
    widget.blockSignals(True)
    widget.clear()
    widget.addItem('(NULL)', None)
    for code, label in sorted(values.items(), key=lambda x: x[1]):
        widget.addItem(label, _coerce_code_for_field(field, code))
    for i in range(widget.count()):
        if widget.itemData(i) == prev:
            widget.setCurrentIndex(i)
            break
    widget.blockSignals(False)


def _replace_lineedit_with_combo(dialog, widget, object_name):
    if not isinstance(widget, QLineEdit):
        return widget
    parent = widget.parent()
    layout = parent.layout() if parent else None
    combo = QComboBox(parent)
    combo.setObjectName(object_name)
    if layout:
        idx = layout.indexOf(widget)
        if idx >= 0:
            layout.replaceWidget(widget, combo)
            widget.hide()
            return combo
    return widget


# ---------------------------------------------------------------------------
#  Form init
# ---------------------------------------------------------------------------

def gdb_engine_form_open(dialog, layer, feature):
    """Universal cascading form-init."""
    gdb_path = get_gdb_path(layer)
    if not gdb_path:
        return
    engine = get_engine(gdb_path)
    if engine is None:
        return

    ogr_name = get_ogr_layer_name(layer)
    cascade  = engine.get_cascade_data(ogr_name)
    if not cascade:
        cascade = engine.get_cascade_data(layer.name())
    if not cascade:
        return

    subtype_field    = cascade['subtype_field']
    subtype_domain   = cascade['subtype_domain']
    dependent_fields = cascade['dependent_fields']
    if not subtype_domain or not dependent_fields:
        return

    subtype_widget = _find(dialog, subtype_field)
    if not subtype_widget:
        log.warning("Subtype widget '%s' not found for '%s'", subtype_field, ogr_name)
        return

    current_subtype = _get_feature_value(feature, subtype_field)

    dep_widgets = {}
    for dep_field, domain_map in dependent_fields.items():
        dep_w = _find(dialog, dep_field)
        if not dep_w:
            continue
        dep_w = _replace_lineedit_with_combo(dialog, dep_w, dep_field)
        if not isinstance(dep_w, QComboBox):
            continue
        dep_field_def = _find_field(layer, dep_field)
        dep_widgets[dep_field] = (dep_w, domain_map, dep_field_def)
        dep_w.blockSignals(True)
        _fill_dependent(dep_w, domain_map, current_subtype, dep_field_def)
        existing = _get_feature_value(feature, dep_field)
        if existing is not None:
            for i in range(dep_w.count()):
                if dep_w.itemData(i) == existing or dep_w.itemText(i) == str(existing):
                    dep_w.setCurrentIndex(i)
                    break
        dep_w.blockSignals(False)

    code_widget = None
    skip_lowers = {subtype_field.lower()} | {df.lower() for df in dependent_fields}
    code_candidates = []
    for f in layer.fields():
        if 'code' in f.name().lower() and f.name().lower() not in skip_lowers:
            w = _find(dialog, f.name())
            if w and isinstance(w, QLineEdit):
                code_candidates.append(w)
    if len(code_candidates) == 1:
        code_widget = code_candidates[0]

    def _set_code(dep_w):
        if code_widget is None:
            return
        val = dep_w.itemData(dep_w.currentIndex())
        code_widget.setText(str(val) if val is not None else '')

    if code_widget and dep_widgets:
        code_widget.blockSignals(True)
        first_dep_w = next(iter(dep_widgets.values()))[0]
        _set_code(first_dep_w)
        code_widget.blockSignals(False)

    if isinstance(subtype_widget, QComboBox) and dep_widgets:
        _cw   = code_widget
        _deps = dep_widgets

        def _on_subtype_changed(index, sw=subtype_widget, deps=_deps, cw=_cw):
            code = sw.itemData(index)
            for _, (dw, dm, df) in deps.items():
                _fill_dependent(dw, dm, code, df)
            if cw and deps:
                first_dw = next(iter(deps.values()))[0]
                val = first_dw.itemData(first_dw.currentIndex())
                cw.setText(str(val) if val is not None else '')

        try:
            subtype_widget.currentIndexChanged.disconnect(_on_subtype_changed)
        except (TypeError, RuntimeError):
            pass
        subtype_widget.currentIndexChanged.connect(_on_subtype_changed)

    if code_widget and dep_widgets:
        first_dep_w = next(iter(dep_widgets.values()))[0]
        _cw = code_widget

        def _on_dep_changed(index, dw=first_dep_w, cw=_cw):
            val = dw.itemData(index)
            cw.setText(str(val) if val is not None else '')

        try:
            first_dep_w.currentIndexChanged.disconnect(_on_dep_changed)
        except (TypeError, RuntimeError):
            pass
        first_dep_w.currentIndexChanged.connect(_on_dep_changed)


import __main__                                        # noqa: E402
__main__.gdb_engine_form_open = gdb_engine_form_open


# ---------------------------------------------------------------------------
#  Subtype renderer
# ---------------------------------------------------------------------------

def _apply_subtype_renderer(layer, cascade, force=False):
    if isinstance(layer.renderer(), QgsCategorizedSymbolRenderer) and not force:
        return
    subtype_field  = cascade['subtype_field']
    subtype_domain = cascade['subtype_domain']
    if not subtype_field or not subtype_domain:
        return
    if layer.fields().indexFromName(subtype_field) < 0:
        return

    geom_type = layer.geometryType()
    items = sorted(subtype_domain.items(), key=lambda kv: kv[1])
    total = len(items)
    categories = []
    for idx, (code, label) in enumerate(items):
        hue = (idx * 360 // total) % 360
        color = QColor.fromHsl(hue, 120, 180)
        symbol = QgsSymbol.defaultSymbol(geom_type)
        if symbol is None:
            continue
        symbol.setColor(color)
        try:
            val = int(float(str(code)))
        except (ValueError, TypeError):
            val = str(code)
        categories.append(QgsRendererCategory(val, symbol, label))

    if not categories:
        return
    layer.setRenderer(QgsCategorizedSymbolRenderer(subtype_field, categories))
    layer.triggerRepaint()


# ---------------------------------------------------------------------------
#  THE CORE FIX
# ---------------------------------------------------------------------------

def _validate_gdb_geometry(layer, engine, fid):
    """Auto-reproject geometry from project CRS to GDB native CRS, then
    validate coordinate bounds.

    WHY THIS IS THE REAL FIX
    ─────────────────────────
    The edit buffer stores coordinates in whatever CRS the canvas was using
    when the user digitized.  If that is EPSG:32643 (UTM) and the GDB is in
    WGS84 geographic, OGR gets UTM values like 500 000 and tries to encode
    them in a domain designed for lon/lat (roughly -180 to +180) → error.

    QGIS only auto-reprojects on write when the layer has a valid CRS.
    FileGDB layers often show "()" in QGIS even though GDAL reads the SRS
    correctly.  So we must reproject manually here, before commitChanges()
    sends the geometry to OGR.

    EARLY-EXIT OPTIMISATION
    ───────────────────────
    If the geometry is ALREADY within the spatial domain bounds (e.g. because
    OrthogonalPolygonTool._commit_feature already reprojected it, or because
    the project CRS happens to match the GDB CRS), we skip reprojection and
    just apply segmentisation if needed.  This prevents double-reprojection.
    """
    try:
        if not layer.isEditable():
            return
        feat = _get_edit_buffer_feature(layer, fid)
        if feat is None or not feat.isValid():
            return
        geom = feat.geometry()
        if geom.isNull() or geom.isEmpty():
            return

        needs_update = False

        # ── Step 1: Segmentize curves (GDB cannot store true curves) ──────
        if geom.hasCurvedSegments():
            seg = QgsGeometry(geom.constGet().segmentize())
            if not seg.isNull():
                geom = seg
                needs_update = True

        ogr_name = get_ogr_layer_name(layer)

        # ── Step 2: Fetch spatial domain bounds ───────────────────────────
        bounds = engine.get_spatial_domain(ogr_name)
        if bounds is None:
            bounds = engine.get_spatial_domain(layer.name())
        gdb_crs  = get_gdb_native_crs(engine, ogr_name, layer.name())

        # ── Step 3: Early-exit if already within bounds ───────────────────
        # This handles:
        #   a) Project CRS == GDB CRS — no reprojection needed.
        #   b) OrthogonalPolygonTool already reprojected before addFeature.
        #   c) Any other path that delivered correctly-projected coordinates.
        if _geometry_looks_native_for_gdb(geom, bounds, gdb_crs):
            if needs_update:
                layer.blockSignals(True)
                try:
                    if not _apply_geometry_to_edit_buffer(layer, fid, geom):
                        log.warning(
                            "Could not write normalized geometry back for fid=%s '%s'",
                            fid, ogr_name)
                finally:
                    layer.blockSignals(False)
            return

        # ── Step 4: Auto-reproject project CRS → GDB native CRS ──────────
        # Use engine WKT, and treat the current layer CRS as the source CRS
        # whenever QGIS knows one. This covers both:
        #   - raw project-CRS geometries when layer CRS is empty, and
        #   - misreported layer CRSs (e.g. GDAL says UTM but GDB XML says 4326).
        proj_crs = QgsProject.instance().crs()
        layer_crs = layer.crs()
        source_candidates = _candidate_source_crses(layer, gdb_crs)
        reprojected, source_id = _reproject_geometry_candidates(
            geom, gdb_crs, bounds, source_candidates)
        if reprojected is not geom:
            geom = reprojected
            needs_update = True
            log.debug(
                "Auto-reprojected fid=%s '%s': %s → %s",
                fid, ogr_name, source_id, gdb_crs.authid(),
            )
        elif gdb_crs is None:
            log.debug(
                "_validate_gdb_geometry: no GDB CRS for '%s' — "
                "cannot auto-reproject. Available WKT keys: %s",
                ogr_name, list(engine._layer_crs_wkt.keys())[:10],
            )

        # ── Step 5: Final bounds check on reprojected coords ─────────────
        if gdb_crs is not None and gdb_crs.isValid() and gdb_crs.isGeographic():
            rect = geom.boundingBox()
            out_of_range = (
                math.isnan(rect.xMinimum()) or math.isnan(rect.yMinimum()) or
                rect.xMinimum() < -180.1 or rect.xMaximum() > 180.1 or
                rect.yMinimum() < -90.1 or rect.yMaximum() > 90.1
            )
        elif bounds is not None:
            rect = geom.boundingBox()
            out_of_range = not _rect_within_bounds(rect, bounds)
        else:
            rect = geom.boundingBox()
            out_of_range = False

        if out_of_range:
                proj_id = proj_crs.authid() if proj_crs.isValid() else 'unknown'
                gdb_id  = (gdb_crs.authid() if (gdb_crs and gdb_crs.isValid())
                           else 'unknown — no CRS in GDB engine')
                if gdb_crs is not None and gdb_crs.isValid() and gdb_crs.isGeographic():
                    msg = (
                        f"Feature ({rect.xMinimum():.4f}, {rect.yMinimum():.4f}) "
                        f"is not valid geographic longitude/latitude after "
                        f"reprojection ({proj_id} → {gdb_id}). "
                        f"Feature removed from edit buffer."
                    )
                else:
                    msg = (
                        f"Feature ({rect.xMinimum():.4f}, {rect.yMinimum():.4f}) "
                        f"is outside the GDB spatial domain "
                        f"(X: {bounds['xmin']:.4f}–{bounds['xmax']:.4f}, "
                        f"Y: {bounds['ymin']:.4f}–{bounds['ymax']:.4f}) "
                        f"after reprojection ({proj_id} → {gdb_id}). "
                        f"The feature may be outside the layer's valid coordinate domain. "
                        f"Feature removed from edit buffer."
                    )
                log.warning("Spatial domain violation fid=%s '%s': %s",
                            fid, ogr_name, msg)
                try:
                    import qgis.utils
                    if hasattr(qgis.utils, 'iface') and qgis.utils.iface:
                        qgis.utils.iface.messageBar().pushMessage(
                            "GDB Engine — Out of Bounds", msg,
                            level=Qgis.Critical, duration=15)
                except Exception:
                    pass
                if not _remove_feature_from_edit_buffer(layer, fid):
                    log.warning(
                        "Could not remove invalid feature fid=%s '%s' from edit buffer",
                        fid, ogr_name)
                return

        # ── Step 6: Commit reprojected geometry to the edit buffer ────────
        # Block signals so our geometryChanged handler doesn't recurse.
        if needs_update:
            layer.blockSignals(True)
            try:
                if not _apply_geometry_to_edit_buffer(layer, fid, geom):
                    log.warning(
                        "Could not update reprojected geometry fid=%s '%s'",
                        fid, ogr_name)
            finally:
                layer.blockSignals(False)

    except Exception as e:
        log.warning("_validate_gdb_geometry failed fid=%s: %s", fid, e)


# ---------------------------------------------------------------------------
#  Layer configuration
# ---------------------------------------------------------------------------

def configure_layer(layer, engine, force_renderer=False):
    """Apply all widget fixes + CRS + geometry validator to a single layer."""
    if not isinstance(layer, QgsVectorLayer):
        return 0

    register_engine(engine)
    ogr_name = get_ogr_layer_name(layer)

    # Assign CRS from GDB metadata (best-effort — see _ensure_layer_crs docstring)
    _ensure_layer_crs(layer, engine)

    # Connect geometry validator — fires for every new/modified feature
    if not layer.customProperty("gdb_engine_geom_hook"):
        layer.setCustomProperty("gdb_engine_geom_hook", True)

        def _on_feature_added(fid, l=layer, e=engine):
            if _geometry_fix_guard(l):
                return
            _validate_gdb_geometry(l, e, fid)

        def _on_geometry_changed(fid, _geom, l=layer, e=engine):
            if l.signalsBlocked() or _geometry_fix_guard(l):
                return
            _validate_gdb_geometry(l, e, fid)

        def _on_before_commit(_stop_editing=None, l=layer, e=engine):
            if l.signalsBlocked():
                return
            _validate_pending_gdb_geometries(l, e)

        layer.featureAdded.connect(_on_feature_added)
        layer.geometryChanged.connect(_on_geometry_changed)
        try:
            layer.beforeCommitChanges.connect(_on_before_commit)
        except Exception:
            log.debug("beforeCommitChanges signal not available for '%s'", layer.name())

    fields  = layer.fields()
    fixes   = 0

    cascade  = engine.get_cascade_data(ogr_name)
    if cascade is None:
        cascade = engine.get_cascade_data(layer.name())
    cascaded = cascade is not None

    subtype_field_lower = cascade['subtype_field'].lower() if cascaded else None
    subtype_domain      = cascade['subtype_domain']         if cascaded else {}

    dep_field_lowers = set()
    if cascaded:
        for df in cascade['dependent_fields']:
            dep_field_lowers.add(df.lower())

    for idx, field in enumerate(fields):
        fname  = field.name()
        flower = fname.lower()

        if cascaded and flower == subtype_field_lower and subtype_domain:
            vm = _build_value_map(subtype_domain, fields.at(idx))
            layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup('ValueMap', {'map': vm}))
            fixes += 1
            continue

        if cascaded and flower in dep_field_lowers:
            dep_key = next((df for df in cascade['dependent_fields']
                            if df.lower() == flower), None)
            if dep_key:
                domain_map = cascade['dependent_fields'][dep_key]
                all_vals = {}
                for sub_dict in domain_map.values():
                    all_vals.update(sub_dict)
                if all_vals:
                    vm = _build_value_map(all_vals, fields.at(idx))
                    layer.setEditorWidgetSetup(
                        idx, QgsEditorWidgetSetup('ValueMap', {'map': vm}))
                fixes += 1
                continue

        domain_name = engine.get_domain_for_field(layer.name(), ogr_name, fname)
        if domain_name:
            meta = engine.get_domain_meta(domain_name)
            if meta and meta['domain_type'] == 'Range':
                cfg = {'AllowNull': True, 'Style': 'SpinBox'}
                if meta.get('min_value') is not None:
                    cfg['Min'] = meta['min_value']
                if meta.get('max_value') is not None:
                    cfg['Max'] = meta['max_value']
                layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup('Range', cfg))
                fixes += 1
            elif (domain_name in engine.all_domains and
                  engine.all_domains[domain_name]):
                vals = engine.all_domains[domain_name]
                vm = _build_value_map(vals, fields.at(idx))
                layer.setEditorWidgetSetup(
                    idx, QgsEditorWidgetSetup('ValueMap', {'map': vm}))
                fixes += 1
        elif field.typeName().lower() in ('date', 'datetime'):
            layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup('DateTime', {
                'display_format': 'dd-MM-yyyy',
                'field_format':   'yyyy-MM-dd',
                'calendar_popup': True,
                'allow_null':     True,
            }))
            fixes += 1

    if cascaded and cascade['dependent_fields']:
        cfg = layer.editFormConfig()
        cfg.setInitFunction('gdb_engine_form_open')
        cfg.setInitCodeSource(QgsEditFormConfig.CodeSourceEnvironment)
        layer.setEditFormConfig(cfg)
        fixes += 1

    if cascaded and cascade.get('subtype_domain'):
        _apply_subtype_renderer(layer, cascade, force=force_renderer)

    return fixes


def configure_all_layers(project=None):
    """Configure every GDB layer in the project."""
    from qgis.core import QgsProject
    prj = project or QgsProject.instance()

    engines = {}
    total   = 0

    for layer in prj.mapLayers().values():
        if not isinstance(layer, QgsVectorLayer):
            continue
        gp = get_gdb_path(layer)
        if not gp:
            continue
        if gp not in engines:
            engines[gp] = get_engine(gp, project=prj, refresh=True)
        n = configure_layer(layer, engines[gp])
        if n:
            total += 1

    return total, engines
