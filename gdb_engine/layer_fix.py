"""
layer_fix.py
Applies ValueMap / DateTime widgets and injects cascading form init.
"""

import json
import base64
from qgis.core import QgsVectorLayer, QgsEditorWidgetSetup, QgsEditFormConfig
from .gdb_engine import GDBEngine, get_gdb_path, get_ogr_layer_name

from qgis.PyQt.QtWidgets import QComboBox, QLineEdit

_ENGINE_CACHE = {}

def get_cached_engine(gdb_path):
    if gdb_path not in _ENGINE_CACHE:
        _ENGINE_CACHE[gdb_path] = GDBEngine(gdb_path)
    return _ENGINE_CACHE[gdb_path]

def _find(dlg, name):
    w = dlg.findChild(QComboBox, name)
    if w: return w
    w = dlg.findChild(QLineEdit, name)
    if w: return w
    for c in dlg.findChildren(QComboBox):
        if c.objectName().lower() == name.lower(): return c
    for c in dlg.findChildren(QLineEdit):
        if c.objectName().lower() == name.lower(): return c
    return None

def _fill_sub(sw, cs, class_code):
    # Normalize code — handles int, float, str, None
    if class_code is None:
        key = ''
    else:
        try:
            key = str(int(float(str(class_code))))
        except (ValueError, TypeError):
            key = str(class_code).strip()
    m = cs.get(key, {})
    if not isinstance(sw, QComboBox): return
    prev = sw.currentData()
    sw.blockSignals(True)
    sw.clear()
    sw.addItem('(NULL)', None)
    for c, l in sorted(m.items(), key=lambda x: x[1]):
        sw.addItem(l, c)
    for i in range(sw.count()):
        if sw.itemData(i) == prev:
            sw.setCurrentIndex(i); break
    sw.blockSignals(False)

def gdb_engine_form_open(dialog, layer, feature):
    """
    Global form init function. 
    Called natively by QGIS when a feature edit form opens, avoiding Macro warnings.
    """
    gdb_path = get_gdb_path(layer)
    if not gdb_path: return
    
    engine = get_cached_engine(gdb_path)
    lname = layer.name().lower()
    
    cd, cs = engine.get_cascade_data(lname)
    if not cd and not cs: return

    cw = _find(dialog, 'Class')
    sw = _find(dialog, 'Sub_Class')
    codew = _find(dialog, 'Code')

    # Replace Sub_Class LineEdit with ComboBox if needed
    if sw and isinstance(sw, QLineEdit):
        p  = sw.parent()
        lo = p.layout() if p else None
        cb = QComboBox(p)
        cb.setObjectName('Sub_Class')
        if lo:
            i = lo.indexOf(sw)
            if i >= 0:
                lo.replaceWidget(sw, cb)
                sw.hide()
                sw = cb

    # Populate Sub_Class based on current Class value
    if sw and isinstance(sw, QComboBox) and cw:
        # Get the raw field code from the feature directly — more reliable than widget
        raw_code = feature['Class']
        _fill_sub(sw, cs, raw_code)

        # Restore existing Sub_Class value
        existing = feature['Sub_Class']
        for i in range(sw.count()):
            if sw.itemData(i) == existing or sw.itemText(i) == str(existing or ''):
                sw.setCurrentIndex(i); break

        # When Class changes, update Sub_Class
        cap = sw
        def _on_class_changed(index, sw=cap, cw=cw, cs=cs):
            code = cw.itemData(index)  # use index directly — more reliable than currentData()
            _fill_sub(sw, cs, code)
    
        try: cw.currentIndexChanged.disconnect()
        except: pass
        cw.currentIndexChanged.connect(_on_class_changed)

        # When Sub_Class changes, update Code
        if codew:
            def _on_subclass_changed(index, sw=cap, codew=codew):
                val = sw.itemData(index)
                if val is not None:
                    codew.setText(str(val))
                else:
                    codew.setText("")
            
            try: sw.currentIndexChanged.disconnect()
            except: pass
            sw.currentIndexChanged.connect(_on_subclass_changed)
            # Init Code field
            _on_subclass_changed(sw.currentIndex())

def configure_layer(layer, engine: GDBEngine):
    """Apply all widget fixes to a single layer. Returns number of fields fixed."""
    if not isinstance(layer, QgsVectorLayer):
        return 0

    lname    = layer.name().lower()
    ogr_name = get_ogr_layer_name(layer)
    fields   = layer.fields()
    fixes    = 0
    cascaded = engine.is_cascaded_layer(lname)

    for idx, field in enumerate(fields):
        fname  = field.name()
        flower = fname.lower()

        # Sub_Class on cascaded layers — handled by form init, set plain TextEdit
        if flower == 'sub_class' and cascaded:
            cd, cs = engine.get_cascade_data(lname)
            # Collect ALL subclass values across all classes as fallback
            all_sub_vals = {}
            for sub_dict in cs.values():
                all_sub_vals.update(sub_dict)
            if all_sub_vals:
                vm = {lbl: code for code, lbl in sorted(all_sub_vals.items(), key=lambda x: x[1])}
                layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup('ValueMap', {'map': vm}))
            fixes += 1
            continue

        domain_name = engine.get_domain_for_field(lname, ogr_name, fname)

        if domain_name and domain_name in engine.all_domains:
            vals = engine.all_domains[domain_name]
            vm   = {lbl: code for code, lbl in sorted(vals.items(), key=lambda x: x[1])}
            layer.setEditorWidgetSetup(
                idx, QgsEditorWidgetSetup('ValueMap', {'map': vm}))
            fixes += 1

        elif (field.typeName().lower() in ('date', 'datetime')
              or 'date' in flower or fname == 'SVY_Date'):
            layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup('DateTime', {
                'display_format': 'dd-MM-yyyy',
                'field_format':   'yyyy-MM-dd',
                'calendar_popup': True,
                'allow_null':     True,
            }))
            fixes += 1

    # Inject cascading form init
    if cascaded:
        cd, cs = engine.get_cascade_data(lname)
        if cd:
            # Register the function into the global QGIS namespace so CodeSourceEnvironment finds it
            import __main__
            __main__.gdb_engine_form_open = gdb_engine_form_open

            cfg = layer.editFormConfig()
            cfg.setInitFunction('gdb_engine_form_open')
            cfg.setInitCodeSource(QgsEditFormConfig.CodeSourceEnvironment)
            layer.setEditFormConfig(cfg)
            fixes += 1

    return fixes


def configure_all_layers(project=None):
    """Configure every GDB layer in the project."""
    from qgis.core import QgsProject
    prj = project or QgsProject.instance()

    engines = {}  # gdb_path → GDBEngine
    total   = 0

    for layer in prj.mapLayers().values():
        if not isinstance(layer, QgsVectorLayer):
            continue
        gp = get_gdb_path(layer)
        if not gp:
            continue
        if gp not in engines:
            engines[gp] = GDBEngine(gp)
        n = configure_layer(layer, engines[gp])
        if n:
            total += 1

    return total, engines
