"""
gdb_engine.py  —  GDB Engine  (FIXED)
"""

import os
from osgeo import ogr


_CLASS_DOMAIN_NAME      = 'Building_Footprint_Class'
_LULC_CLASS_DOMAIN_NAME = 'LULC_Class'

_BF_LABEL_TO_SUBCLASS_DOMAIN = {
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

_LULC_LABEL_TO_SUBCLASS_DOMAIN = {
    'Central Govt. Property': 'LULC_Central_Govt_Property_Subclass',
    'Commercial':             'LULC_Commercial_Subclass',
    'Communication':          'LULC_Commnication_Sub_Class',
    'Eco Sensitive Area':     'LULC_Eco_Sensitive_Areas_Sub_Class',
    'Educational':            'LULC_Educational_Subclass',
    'Green Area':             'LULC_Green_Area_Sub_Class',
    'Health Services':        'LULC_Health_Services_Subclass',
    'Heritage':               'LULC_Heritage_Sub_Class',
    'Industrial':             'LULC_Industrial_Subclass',
    'Mixed':                  'LULC_Mixed_Subclass',
    'Others':                 'LULC_Others_Sub_Class',
    'Public Utilities':       'LULC_Public_Utilities_Sub_Class',
    'Public and Semi Public': 'LULC_Public_and_Semi_Public_Sub_Class',
    'Railway':                'LULC_Railway_Sub_Class',
    'Recreational':           'LULC_Recreational_Sub_Class',
    'Religious':              'LULC_Religious_Sub_Class',
    'Residential':            'LULC_Residential_Subclass',
    'Rural':                  'LULC_Rular_SubClass',
    'Slum':                   'LULC_Slum_Sub_Class',
    'Solid Waste Management': 'LULC_Solid_Waste_Management_Subclass',
    'Specific Land Use':      'LULC_Specific_Land_Use_Sub_Class',
    'State Govt. Property':   'LULC_State_Govt_Property_Subclass',
    'Traffic related':        'LULC_Traffic_ Related_Subclass',
    'Transportation':         'LULC_Transportation_SubClass',
    'Vacant Land':            'LULC_Vacant_SubClass',
    'Wasteland':              'LULC_Wastelands_Sub_Class',
    'Wetland':                'LULC_Wetlands_Sub_Class',
}

# FIX 1: Manual overrides for fields GDAL misses (domain='' bug)
_MANUAL_FIELD_DOMAIN = {
    'buildingfootprint': {'Class': _CLASS_DOMAIN_NAME},
    'ulu_poly':          {'Class': _LULC_CLASS_DOMAIN_NAME},
}


def get_gdb_path(layer):
    from qgis.core import QgsVectorLayer
    if not isinstance(layer, QgsVectorLayer):
        return None
    src = layer.dataProvider().dataSourceUri().split('|')[0].strip()
    if '.gdb' in src.lower() and os.path.isdir(src):
        return src
    return None


def get_ogr_layer_name(layer):
    uri = layer.dataProvider().dataSourceUri()
    for part in uri.split('|'):
        p = part.strip()
        if p.lower().startswith('layername='):
            return p.split('=', 1)[1].strip()
    return layer.name()


class GDBEngine:

    def __init__(self, gdb_path):
        self.gdb_path         = gdb_path
        self.all_domains      = {}
        self.all_domains_meta = []
        self._field_domains   = {}
        self._all_layer_fields = {}
        self._cascade_layers  = {}
        self._load()

    def _load(self):
        ds = ogr.Open(self.gdb_path, 0)
        if not ds:
            return
        try:
            self._read_domains(ds)
            self._read_field_mappings(ds)
        finally:
            ds = None
        self._build_cascade_data()

    def _read_domains(self, ds):
        if not hasattr(ds, 'GetFieldDomainNames'):
            return
        for dname in (ds.GetFieldDomainNames() or []):
            dom = ds.GetFieldDomain(dname)
            if not dom or dom.GetDomainType() != ogr.OFDT_CODED:
                continue
            enum = {str(k): str(v)
                    for k, v in (dom.GetEnumeration() or {}).items()}
            self.all_domains[dname] = enum
            self.all_domains_meta.append({
                'name':         dname,
                'description':  dom.GetDescription() or dname,
                'field_type':   self._ft_name(dom.GetFieldType()),
                'domain_type':  'CodedValue',   # FIX 3: match dialog DOMAIN_TYPES list
                'split':        self._split_name(dom.GetSplitPolicy()),
                'merge':        self._merge_name(dom.GetMergePolicy()),
                'coded_values': [{'code': k, 'description': v}
                                 for k, v in sorted(enum.items())],
            })

    def _read_field_mappings(self, ds):
        self._all_layer_fields = {}
        for i in range(ds.GetLayerCount()):
            lyr  = ds.GetLayerByIndex(i)
            key  = lyr.GetName().lower()
            self._field_domains[key] = {}
            self._all_layer_fields[key] = []
            defn = lyr.GetLayerDefn()
            for j in range(defn.GetFieldCount()):
                fdefn = defn.GetFieldDefn(j)
                fname = fdefn.GetName()
                self._all_layer_fields[key].append(fname.lower())
                dname = fdefn.GetDomainName()
                if dname:
                    self._field_domains[key][fname] = dname

    def _build_cascade_data(self):
        # FIX 2: Build separate cascade maps per layer type instead of one map for all

        # BuildingFootprint cascade
        bf_class = self.all_domains.get(_CLASS_DOMAIN_NAME, {})
        bf_to_sub = {}
        for code, label in bf_class.items():
            dn = _BF_LABEL_TO_SUBCLASS_DOMAIN.get(label)
            if dn and dn in self.all_domains:
                val = self.all_domains.get(dn)
                if val is not None:
                    bf_to_sub[code] = val

        # ULU_POLY cascade
        lulc_class = self.all_domains.get(_LULC_CLASS_DOMAIN_NAME, {})
        lulc_to_sub = {}
        for code, label in lulc_class.items():
            dn = _LULC_LABEL_TO_SUBCLASS_DOMAIN.get(label)
            if dn:
                dn = dn.strip()
                if dn in self.all_domains:
                    val = self.all_domains.get(dn)
                    if val is not None:
                        lulc_to_sub[code] = val

        # Assign correct cascade per layer
        for lname, fields_lower in self._all_layer_fields.items():
            if 'class' not in fields_lower or 'sub_class' not in fields_lower:
                continue
            if 'buildingfootprint' in lname:
                self._cascade_layers[lname] = (bf_class, bf_to_sub)
            elif 'ulu_poly' in lname and 'pnt' not in lname:
                self._cascade_layers[lname] = (lulc_class, lulc_to_sub)

    def is_cascaded_layer(self, lname):
        """Return True if the layer has cascading Class -> Sub_Class fields.
        Uses substring match because QGIS display name != OGR layer name.
        e.g. 'amrut2.0_new_gdb12-9-25 — buildingfootprint' contains 'buildingfootprint'
        """
        lname_lower = lname.lower()
        for key in self._cascade_layers:
            if key in lname_lower:
                return True
        return False

    def get_domain_for_field(self, lname, ogr_name, fname):
        # FIX 1: Check manual overrides first for fields GDAL misses
        for key, overrides in _MANUAL_FIELD_DOMAIN.items():
            if key in lname.lower() or (ogr_name and key in ogr_name.lower()):
                val = overrides.get(fname)
                if val:
                    return val

        keys = []
        if ogr_name:
            keys.append(ogr_name.lower())
        if lname:
            keys.append(lname.lower())

        fname_lower = fname.lower()
        for key in keys:
            fd = self._field_domains.get(key, {})
            if fname in fd:
                return fd[fname]
            for k, v in fd.items():
                if k.lower() == fname_lower:
                    return v
        return None

    def get_cascade_data(self, lname):
        """Return (class_domain, class_to_sub) for a cascaded layer.
        Uses substring match for same reason as is_cascaded_layer.
        Returns ({}, {}) if not cascaded.
        """
        lname_lower = lname.lower()
        for key, data in self._cascade_layers.items():
            if key in lname_lower:
                return data
        return ({}, {})

    @staticmethod
    def _ft_name(ft):
        return {
            ogr.OFTString:  'Text',
            ogr.OFTInteger: 'Integer',
            ogr.OFTReal:    'Float',
        }.get(ft, 'Text')

    @staticmethod
    def _split_name(p):
        _map = {
            getattr(ogr, 'OFDSP_DEFAULT_VALUE',  0): 'DefaultValue',
            getattr(ogr, 'OFDSP_DUPLICATE',      1): 'Duplicate',
            getattr(ogr, 'OFDSP_GEOMETRY_RATIO', 2): 'GeometryRatio',
        }
        return _map.get(p, 'DefaultValue')

    @staticmethod
    def _merge_name(p):
        _map = {
            getattr(ogr, 'OFDMP_DEFAULT_VALUE', 0): 'DefaultValue',
            getattr(ogr, 'OFDMP_SUM_OF_AREAS',  1): 'SumValues',
            getattr(ogr, 'OFDMP_WEIGHTED_SUM',  2): 'AreaWeighted',
        }
        return _map.get(p, 'DefaultValue')