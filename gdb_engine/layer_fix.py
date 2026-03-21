"""
layer_fix.py
Applies ValueMap / DateTime / Range widgets and injects cascading form init.
Works with ANY GDB schema -- field names are read from metadata, not hard-coded.

KEY: All engine lookups use the OGR layer name (e.g. "BuildingFootprint"),
     NOT the QGIS layer name (e.g. "AMRUT2.0_NEW_GDB12-9-25 -- BuildingFootprint").
"""

import logging
from qgis.core import (
    QgsVectorLayer, QgsEditorWidgetSetup, QgsEditFormConfig,
    QgsCategorizedSymbolRenderer, QgsRendererCategory, QgsSymbol, QgsWkbTypes,
)
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QComboBox, QLineEdit

from .gdb_engine import get_engine, register_engine, get_gdb_path, get_ogr_layer_name

log = logging.getLogger("GDBEngine")


# ---------------------------------------------------------------------------
#  Widget helpers
# ---------------------------------------------------------------------------

def _find(dlg, name):
    """Find a widget by object name (case-insensitive), ComboBox or LineEdit."""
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
    """Read a feature attribute with case-insensitive fallback."""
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
    """Find a QgsField by name with case-insensitive fallback."""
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
    """Normalize a subtype code to a string key for dict lookup."""
    if code is None:
        return ''
    try:
        return str(int(float(str(code))))
    except (ValueError, TypeError):
        return str(code).strip()


def _coerce_code_for_field(field, code):
    """Match ValueMap item data to the field's stored Python type."""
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
    """Build the QGIS ValueMap as a list of one-entry dicts."""
    return [
        {label: _coerce_code_for_field(field, code)}
        for code, label in sorted(domain_values.items(), key=lambda x: x[1])
    ]


def _fill_dependent(widget, domain_map, subtype_code, field=None):
    """Populate a dependent ComboBox for the given subtype code."""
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
    """Swap a QLineEdit for a QComboBox inside the same layout slot."""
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
#  Form init (called by QGIS when a feature edit form opens)
# ---------------------------------------------------------------------------

def gdb_engine_form_open(dialog, layer, feature):
    """
    Universal cascading form-init.
    Uses OGR layer name for engine lookup so it works regardless of how
    QGIS names the layer (e.g. "GDB_Name -- FeatureClass").

    Handles:
      - Subtype field (Class) dropdown from subtype_domain
      - All dependent fields (Sub_Class, etc.) cascade filtering
      - Auto-fill of any "Code" field from the first dependent field's code value
    """
    gdb_path = get_gdb_path(layer)
    if not gdb_path:
        return

    engine = get_engine(gdb_path)
    if engine is None:
        return

    # --- CRITICAL: use OGR name, not QGIS layer name ---
    ogr_name = get_ogr_layer_name(layer)
    cascade  = engine.get_cascade_data(ogr_name)
    if not cascade:
        cascade = engine.get_cascade_data(layer.name())  # fallback
    if not cascade:
        return

    subtype_field    = cascade['subtype_field']
    subtype_domain   = cascade['subtype_domain']
    dependent_fields = cascade['dependent_fields']

    if not subtype_domain or not dependent_fields:
        return

    # Find the subtype widget (Class / Type / Category / etc.)
    subtype_widget = _find(dialog, subtype_field)
    if not subtype_widget:
        log.warning("Subtype widget '%s' not found in form for '%s'",
                    subtype_field, ogr_name)
        return

    # Get the current subtype value (set by QgsDefaultValue for new features,
    # or from stored data for existing features)
    current_subtype = _get_feature_value(feature, subtype_field)

    # Set up EACH dependent field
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

        # Populate with values for the current subtype
        _fill_dependent(dep_w, domain_map, current_subtype, dep_field_def)

        # Restore the existing stored value (for editing existing features)
        existing = _get_feature_value(feature, dep_field)
        if existing is not None:
            for i in range(dep_w.count()):
                if dep_w.itemData(i) == existing or dep_w.itemText(i) == str(existing):
                    dep_w.setCurrentIndex(i)
                    break

    # -----------------------------------------------------------------------
    # Find "Code" field: any string/text field with "code" in its name that is
    # NOT the subtype field and NOT a dependent field.
    # When Sub_Class changes, Code auto-fills with the selected code value.
    # -----------------------------------------------------------------------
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
        """Write the dep_w's current itemData (raw code) into the Code field."""
        if code_widget is None:
            return
        val = dep_w.itemData(dep_w.currentIndex())
        code_widget.setText(str(val) if val is not None else '')

    # Initialise Code from the first dependent field's current selection
    if code_widget and dep_widgets:
        first_dep_w = next(iter(dep_widgets.values()))[0]
        _set_code(first_dep_w)

    # -----------------------------------------------------------------------
    # Wire signals.
    #
    # BUG FIXED: the old code called `widget.currentIndexChanged.disconnect()`
    # with no argument, which disconnects ALL slots — including any that QGIS
    # or other plugins connected internally. This silently broke other
    # functionality.
    #
    # Fix: store our handler in a local variable and disconnect ONLY our slot
    # using the two-argument form: signal.disconnect(handler).
    # -----------------------------------------------------------------------

    if isinstance(subtype_widget, QComboBox) and dep_widgets:
        _cw   = code_widget
        _deps = dep_widgets

        def _on_subtype_changed(index,
                                sw=subtype_widget, deps=_deps, cw=_cw):
            code = sw.itemData(index)
            for _, (dw, dm, df) in deps.items():
                _fill_dependent(dw, dm, code, df)
            if cw and deps:
                first_dw = next(iter(deps.values()))[0]
                val = first_dw.itemData(first_dw.currentIndex())
                cw.setText(str(val) if val is not None else '')

        # Disconnect ONLY our slot if already connected (e.g. form re-opened)
        try:
            subtype_widget.currentIndexChanged.disconnect(_on_subtype_changed)
        except (TypeError, RuntimeError):
            pass
        subtype_widget.currentIndexChanged.connect(_on_subtype_changed)

    # When the first dependent field changes manually, update Code
    if code_widget and dep_widgets:
        first_dep_w = next(iter(dep_widgets.values()))[0]
        _cw = code_widget

        def _on_dep_changed(index, dw=first_dep_w, cw=_cw):
            val = dw.itemData(index)
            cw.setText(str(val) if val is not None else '')

        # Disconnect ONLY our slot if already connected
        try:
            first_dep_w.currentIndexChanged.disconnect(_on_dep_changed)
        except (TypeError, RuntimeError):
            pass
        first_dep_w.currentIndexChanged.connect(_on_dep_changed)


# Register once so QGIS CodeSourceEnvironment finds it
import __main__                                        # noqa: E402
__main__.gdb_engine_form_open = gdb_engine_form_open


# ---------------------------------------------------------------------------
#  Subtype renderer
# ---------------------------------------------------------------------------

def _apply_subtype_renderer(layer, cascade, force=False):
    """Apply a QgsCategorizedSymbolRenderer so the canvas shows per-subtype colours.

    Uses the same HSL hue-rotation formula as the Create Features panel so the
    legend colours always match what the panel shows.

    BUG FIXED: the old code skipped if already categorized, which meant domain
    edits made via WorkspaceDomainsDialog never updated the renderer colors.
    Now accepts a `force` flag: configure_layer() passes force=True when called
    from domains_dialog._apply_changes() so colors always stay in sync.
    """
    # Already categorized AND not a forced refresh — leave it alone
    if isinstance(layer.renderer(), QgsCategorizedSymbolRenderer) and not force:
        return

    subtype_field  = cascade['subtype_field']
    subtype_domain = cascade['subtype_domain']
    if not subtype_field or not subtype_domain:
        return

    # Confirm the field actually exists in this layer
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

        # Match the field's stored type: integer if possible, else string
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
#  Layer configuration
# ---------------------------------------------------------------------------

def configure_layer(layer, engine, force_renderer=False):
    """Apply all widget fixes to a single layer.  Returns number of fields fixed.

    Parameters
    ----------
    layer : QgsVectorLayer
    engine : GDBEngine
    force_renderer : bool
        Pass True when called after domain edits so the subtype renderer is
        rebuilt even if the layer already has a categorized renderer.
    """
    if not isinstance(layer, QgsVectorLayer):
        return 0

    register_engine(engine)

    # --- CRITICAL: use OGR name for engine lookups ---
    ogr_name = get_ogr_layer_name(layer)

    fields  = layer.fields()
    fixes   = 0

    # --- Cascade / subtype data (looked up by OGR name) ---
    cascade  = engine.get_cascade_data(ogr_name)
    if cascade is None:
        cascade = engine.get_cascade_data(layer.name())  # fallback
    cascaded = cascade is not None

    # Subtype field name (e.g. "Class") and its domain (code -> label)
    subtype_field_lower = cascade['subtype_field'].lower() if cascaded else None
    subtype_domain      = cascade['subtype_domain']         if cascaded else {}

    # Dependent field names in lowercase (e.g. {"sub_class"})
    dep_field_lowers = set()
    if cascaded:
        for df in cascade['dependent_fields']:
            dep_field_lowers.add(df.lower())

    for idx, field in enumerate(fields):
        fname  = field.name()
        flower = fname.lower()

        # --- Subtype field (e.g. "Class"): ValueMap from subtype_domain ---
        if cascaded and flower == subtype_field_lower and subtype_domain:
            # TYPE CONSISTENCY: ValueMap codes must be the same Python type
            # as what QGIS stores in the field. If the field is Integer,
            # storing string "2" works but QGIS renders it as "(2)" because
            # it compares stored int 2 against string "2" in the map → mismatch.
            # Fix: coerce codes to int for numeric fields, keep as str otherwise.
            vm = _build_value_map(subtype_domain, fields.at(idx))
            layer.setEditorWidgetSetup(
                idx, QgsEditorWidgetSetup('ValueMap', {'map': vm}))
            fixes += 1
            continue

        # --- Dependent fields (e.g. "Sub_Class"): ValueMap of ALL values ---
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

        # --- Regular domain fields: ValueMap or Range ---
        domain_name = engine.get_domain_for_field(layer.name(), ogr_name, fname)

        if domain_name:
            meta = engine.get_domain_meta(domain_name)

            if meta and meta['domain_type'] == 'Range':
                cfg = {'AllowNull': True, 'Style': 'SpinBox'}
                if meta.get('min_value') is not None:
                    cfg['Min'] = meta['min_value']
                if meta.get('max_value') is not None:
                    cfg['Max'] = meta['max_value']
                layer.setEditorWidgetSetup(
                    idx, QgsEditorWidgetSetup('Range', cfg))
                fixes += 1

            elif domain_name in engine.all_domains and engine.all_domains[domain_name]:
                vals = engine.all_domains[domain_name]
                vm = _build_value_map(vals, fields.at(idx))
                layer.setEditorWidgetSetup(
                    idx, QgsEditorWidgetSetup('ValueMap', {'map': vm}))
                fixes += 1

        # --- Date fields (by field type only) ---
        elif field.typeName().lower() in ('date', 'datetime'):
            layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup('DateTime', {
                'display_format': 'dd-MM-yyyy',
                'field_format':   'yyyy-MM-dd',
                'calendar_popup': True,
                'allow_null':     True,
            }))
            fixes += 1

    # --- Inject cascading form init ---
    if cascaded and cascade['dependent_fields']:
        cfg = layer.editFormConfig()
        cfg.setInitFunction('gdb_engine_form_open')
        cfg.setInitCodeSource(QgsEditFormConfig.CodeSourceEnvironment)
        layer.setEditFormConfig(cfg)
        fixes += 1

    # --- Apply per-subtype colour renderer so canvas matches the panel ---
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
