"""
Run in QGIS Python Console:
  Plugins → Python Console → click Editor icon → paste → Run

Fixes:
  1. Class field  → reads Building_Footprint_Class domain from GDB → proper labeled dropdown
  2. Sub_Class    → filters based on selected Class (like ArcGIS)
  3. Survey Date  → calendar date picker
"""

from qgis.core import (
    QgsProject, QgsVectorLayer,
    QgsEditorWidgetSetup, QgsEditFormConfig
)
from osgeo import ogr
import os

# ── Step 1: Find GDB path from loaded layers ──────────────────────────────────

gdb_path = None
for layer in QgsProject.instance().mapLayers().values():
    if isinstance(layer, QgsVectorLayer):
        src = layer.dataProvider().dataSourceUri().split('|')[0].strip()
        if '.gdb' in src.lower() and os.path.isdir(src):
            gdb_path = src
            break

if not gdb_path:
    print("ERROR: No GDB layer loaded in project.")
    raise SystemExit

print(f"GDB found: {gdb_path}")

# ── Step 2: Read ALL domains from GDB ────────────────────────────────────────

ds = ogr.Open(gdb_path, 0)
ALL_DOMAINS = {}  # { domain_name: { code: label } }

if hasattr(ds, 'GetFieldDomainNames'):
    for dname in (ds.GetFieldDomainNames() or []):
        dom = ds.GetFieldDomain(dname)
        if dom and dom.GetDomainType() == ogr.OFDT_CODED:
            ALL_DOMAINS[dname] = {
                str(k): str(v)
                for k, v in (dom.GetEnumeration() or {}).items()
            }
ds = None

print(f"Domains read from GDB: {len(ALL_DOMAINS)}")

# ── Step 3: Build Class → SubClass domain mapping directly from GDB domains ───
# Class code (from Building_Footprint_Class) → domain name for its sub-classes

CLASS_DOMAIN_NAME    = 'Building_Footprint_Class'   # the Class field domain
CLASS_DOMAIN         = ALL_DOMAINS.get(CLASS_DOMAIN_NAME, {})
# { '7': 'Central Govt. Property', '2': 'Commercial', ... }

# Map: class_label_keyword → subclass_domain_name
# Built by matching domain names to class labels from GDB

LABEL_TO_SUBCLASS_DOMAIN = {
    'Central Govt. Property':   'Footprint_CGP_Sub_Class',
    'Commercial':               'Footprint_Commercial_Subclass',
    'Communication':            'Footprint_Communication_Subclass',
    'Eco Sensitive Areas':      'Footprint_Eco_Senitive_Area_Sub_Class',
    'Educational':              'Footprint_Educatioal_Subclass',
    'Health Services':          'Footprint_Health_Services_Subclass',
    'Heritage':                 'Footprint_Heritage_Subclass',
    'Industrial':               'Footprint_Industrial_Subclass',
    'Mixed':                    'Footprint_Mixed_Subclass',
    'Others':                   'Footorint_Others_Subclass',
    'Public Utilities':         'Footprint_Public_Utilities_Subclass',
    'Public and Semi Public':   'Footprint_Public_Semi_Public_Subclass',
    'Railway':                  'Footprint_Railway_Subclass',
    'Recreational':             'Footprint_Recreational_Subclass',
    'Religious':                'Footprint_Religious_Subclass',
    'Residential':              'Footprint_Residential_Subclass',
    'Rural':                    'Footprint_Rural_SubClass',
    'Solid Waste Management':   'Footprint_Solid_Waste_Management_Subclass',
    'Specific Land Use':        'Footprint_Specific_Land_Area_Subclass',
    'State Govt. Property':     'Footprint_SGP_Sub_Class',
    'Traffic Related':          'Footprint_Traffic_Related_SubClass',
    'Transportation':           'Footprint_Transpotation_SubClass',
}

# Build final mapping: class_code → { subclass_code: subclass_label }
CLASS_TO_SUBCLASS = {}
for code, label in CLASS_DOMAIN.items():
    domain_name = LABEL_TO_SUBCLASS_DOMAIN.get(label)
    if domain_name and domain_name in ALL_DOMAINS:
        CLASS_TO_SUBCLASS[code] = ALL_DOMAINS[domain_name]

print(f"\nClass→SubClass mapping built for {len(CLASS_TO_SUBCLASS)} classes:")
for code, label in sorted(CLASS_DOMAIN.items(), key=lambda x: x[1]):
    sub = CLASS_TO_SUBCLASS.get(code, {})
    print(f"  [{code}] {label} → {len(sub)} sub-classes")

# ── Step 4: Apply to BuildingFootprint layer ──────────────────────────────────

target_layers = []
for layer in QgsProject.instance().mapLayers().values():
    if isinstance(layer, QgsVectorLayer):
        src = layer.dataProvider().dataSourceUri()
        if gdb_path in src and 'buildingfootprint' in src.lower():
            target_layers.append(layer)

if not target_layers:
    print("\nERROR: BuildingFootprint layer not found in project.")
    raise SystemExit

for layer in target_layers:
    print(f"\nConfiguring: {layer.name()}")
    fields = layer.fields()

    for idx, field in enumerate(fields):
        fname       = field.name()
        fname_lower = fname.lower()

        # ── Class field: apply Building_Footprint_Class domain ────────────
        if fname_lower == 'class' and CLASS_DOMAIN:
            vm = [
                {label: code}
                for code, label in sorted(CLASS_DOMAIN.items(), key=lambda x: x[1])
            ]
            layer.setEditorWidgetSetup(
                idx, QgsEditorWidgetSetup('ValueMap', {'map': vm})
            )
            print(f"  ✓ Class → ValueMap ({len(CLASS_DOMAIN)} labels)")

        # ── Sub_Class: set to plain TextEdit for now (form init will control it) ─
        elif fname_lower == 'sub_class':
            layer.setEditorWidgetSetup(
                idx, QgsEditorWidgetSetup('TextEdit', {})
            )
            print(f"  ✓ Sub_Class → managed by form init (cascading)")

        # ── Date fields ───────────────────────────────────────────────────
        elif field.typeName().lower() in ('date', 'datetime') or \
                'date' in fname_lower or fname in ('SVY_Date',):
            layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup('DateTime', {
                'display_format': 'dd-MM-yyyy',
                'field_format':   'yyyy-MM-dd',
                'calendar_popup': True,
                'allow_null':     True,
            }))
            print(f"  ✓ {fname} → DateTime (calendar picker)")

    # ── Step 5: Inject Python form init for cascading dropdowns ──────────────
    # Serialize the data so the form function is self-contained
    import json
    class_domain_json    = json.dumps(CLASS_DOMAIN)
    class_to_sub_json    = json.dumps(CLASS_TO_SUBCLASS)

    init_code = f"""
from qgis.PyQt.QtWidgets import QComboBox, QLineEdit
from qgis.PyQt.QtCore import Qt
import json

_CLASS_DOMAIN    = json.loads('{class_domain_json.replace("'", "\\'")}')
_CLASS_TO_SUB    = json.loads('{class_to_sub_json.replace("'", "\\'")}')

def _find_widget(dialog, name):
    w = dialog.findChild(QComboBox, name)
    if w: return w
    w = dialog.findChild(QLineEdit, name)
    if w: return w
    for cb in dialog.findChildren(QComboBox):
        if cb.objectName().lower() == name.lower():
            return cb
    return None

def _rebuild_subclass(sub_widget, class_code):
    sub_map = _CLASS_TO_SUB.get(str(class_code), {{}})
    if isinstance(sub_widget, QComboBox):
        prev = sub_widget.currentData()
        sub_widget.blockSignals(True)
        sub_widget.clear()
        sub_widget.addItem("(NULL)", None)
        for code, label in sorted(sub_map.items(), key=lambda x: x[1]):
            sub_widget.addItem(label, code)
        # restore previous selection
        for i in range(sub_widget.count()):
            if sub_widget.itemData(i) == prev:
                sub_widget.setCurrentIndex(i)
                break
        sub_widget.blockSignals(False)

def my_form_open(dialog, layer, feature):
    # --- Fix Class dropdown ---
    class_w = _find_widget(dialog, "Class")
    if class_w and isinstance(class_w, QComboBox):
        current_val = feature["Class"]
        class_w.blockSignals(True)
        class_w.clear()
        class_w.addItem("(NULL)", None)
        for code, label in sorted(_CLASS_DOMAIN.items(), key=lambda x: x[1]):
            class_w.addItem(label, code)
            if str(code) == str(current_val):
                class_w.setCurrentIndex(class_w.count() - 1)
        class_w.blockSignals(False)

    # --- Build Sub_Class as ComboBox and populate it ---
    # QGIS renders Sub_Class as a plain TextEdit by default.
    # We replace it with a ComboBox via the dialog's layout.
    from qgis.PyQt.QtWidgets import QWidget
    sub_w = _find_widget(dialog, "Sub_Class")

    if sub_w and class_w:
        # If it's a LineEdit, swap it for a ComboBox in the layout
        if isinstance(sub_w, QLineEdit):
            parent  = sub_w.parent()
            layout  = parent.layout() if parent else None
            new_cb  = QComboBox(parent)
            new_cb.setObjectName("Sub_Class")
            if layout:
                idx_in_layout = layout.indexOf(sub_w)
                if idx_in_layout >= 0:
                    layout.replaceWidget(sub_w, new_cb)
                    sub_w.hide()
                    sub_w = new_cb

        if isinstance(sub_w, QComboBox):
            # Initial population based on current class
            code = class_w.currentData()
            _rebuild_subclass(sub_w, code)
            # Restore existing value
            existing = feature["Sub_Class"]
            for i in range(sub_w.count()):
                if sub_w.itemData(i) == existing or sub_w.itemText(i) == str(existing or ''):
                    sub_w.setCurrentIndex(i)
                    break

            # Connect Class change → rebuild Sub_Class
            captured_sub = sub_w
            try:
                class_w.currentIndexChanged.disconnect()
            except Exception:
                pass
            class_w.currentIndexChanged.connect(
                lambda _idx, sw=captured_sub, cw=class_w:
                    _rebuild_subclass(sw, cw.currentData())
            )
"""

    cfg = layer.editFormConfig()
    cfg.setInitCode(init_code)
    cfg.setInitFunction("my_form_open")
    cfg.setInitCodeSource(QgsEditFormConfig.CodeSourceDialog)
    layer.setEditFormConfig(cfg)
    print(f"  ✓ Form init function injected (cascading Class→Sub_Class)")

print("""
========================================
Done! Now do:
  1. Ctrl+S  to save project
  2. Double-click any building feature
     → Class shows labels (not integers)
     → Sub_Class filters by Class
========================================
""")
