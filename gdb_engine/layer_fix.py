"""
layer_fix.py
Applies ValueMap / DateTime widgets and injects cascading form init.
"""

import json
import base64
from qgis.core import QgsVectorLayer, QgsEditorWidgetSetup, QgsEditFormConfig
from .gdb_engine import GDBEngine, get_gdb_path, get_ogr_layer_name

def make_cascade_init(class_domain, class_to_sub):
    """
    Form init only handles Sub_Class cascading.
    Class labels are handled by ValueMap widget — we do NOT touch Class here.
    """
    import json, base64
    cs_b64 = base64.b64encode(json.dumps(class_to_sub).encode()).decode()
    return f"""
from qgis.PyQt.QtWidgets import QComboBox, QLineEdit
import json as _json, base64 as _b64

_CS = _json.loads(_b64.b64decode(b'{cs_b64}'))

def _find(dlg, name):
    w = dlg.findChild(QComboBox, name)
    if w: return w
    w = dlg.findChild(QLineEdit, name)
    if w: return w
    for c in dlg.findChildren(QComboBox):
        if c.objectName().lower() == name.lower(): return c
    return None

def _fill_sub(sw, class_code):
    # Normalize code — handles int, float, str, None
    if class_code is None:
        key = ''
    else:
        try:
            key = str(int(float(str(class_code))))
        except (ValueError, TypeError):
            key = str(class_code).strip()
    m = _CS.get(key, {{}})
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

def my_form_open(dialog, layer, feature):
    cw = _find(dialog, 'Class')
    sw = _find(dialog, 'Sub_Class')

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
        _fill_sub(sw, raw_code)

        # Restore existing Sub_Class value
        existing = feature['Sub_Class']
        for i in range(sw.count()):
            if sw.itemData(i) == existing or sw.itemText(i) == str(existing or ''):
                sw.setCurrentIndex(i); break

        # When Class changes, update Sub_Class
        # Read raw value from feature field via layer after combo change
        cap = sw
        def _on_class_changed(index, sw=cap, cw=cw):
            code = cw.itemData(index)  # use index directly — more reliable than currentData()
            _fill_sub(sw, code)
    
        try: cw.currentIndexChanged.disconnect()
        except: pass
        cw.currentIndexChanged.connect(_on_class_changed)

globals()['my_form_open'] = my_form_open
"""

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
                vm = [{lbl: code} for code, lbl in sorted(all_sub_vals.items(), key=lambda x: x[1])]
                layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup('ValueMap', {'map': vm}))
            fixes += 1
            continue

        domain_name = engine.get_domain_for_field(lname, ogr_name, fname)

        if domain_name and domain_name in engine.all_domains:
            vals = engine.all_domains[domain_name]
            vm   = [{ lbl: code }
                    for code, lbl in sorted(vals.items(), key=lambda x: x[1])]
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
            cfg = layer.editFormConfig()
            cfg.setInitCode(make_cascade_init(cd, cs))
            cfg.setInitFunction('my_form_open')
            cfg.setInitCodeSource(QgsEditFormConfig.CodeSourceDialog)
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
