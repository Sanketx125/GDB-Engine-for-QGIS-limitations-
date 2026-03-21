"""
gdb_engine.py  --  GDB Engine (Universal)

Works with ANY GDB schema. Reads SubtypeFieldName and all dependent
field-domain mappings from GDB_Items XML -- nothing is hard-coded.
"""

import copy
import hashlib
import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from osgeo import ogr, gdal

log = logging.getLogger("GDBEngine")


_ENGINE_CACHE = {}


# ---------------------------------------------------------------------------
#  Helpers
# ---------------------------------------------------------------------------

def normalize_gdb_path(path):
    """Normalize a GDB path for stable cache keys."""
    if not path:
        return None
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def get_gdb_path(layer):
    """Return the .gdb directory path for a vector layer, or None."""
    from qgis.core import QgsVectorLayer
    if not isinstance(layer, QgsVectorLayer):
        return None
    src = layer.dataProvider().dataSourceUri().split('|')[0].strip()
    if '.gdb' in src.lower() and os.path.isdir(src):
        return normalize_gdb_path(src)
    return None


def get_ogr_layer_name(layer):
    """Return the OGR layer name from the data source URI."""
    uri = layer.dataProvider().dataSourceUri()
    for part in uri.split('|'):
        p = part.strip()
        if p.lower().startswith('layername='):
            return p.split('=', 1)[1].strip()
    return layer.name()


def check_gdal_version():
    """Check if GDAL >= 3.3 (needed for GDB domain support).
    Returns (ok: bool, version_string: str).
    """
    ver = gdal.VersionInfo("RELEASE_NAME")
    try:
        parts = ver.split('.')
        major, minor = int(parts[0]), int(parts[1])
        return (major > 3 or (major == 3 and minor >= 3)), ver
    except (ValueError, IndexError):
        return False, ver


def project_override_key(gdb_path):
    """Project custom-property key used to persist domain overrides."""
    norm = normalize_gdb_path(gdb_path) or ''
    digest = hashlib.sha1(norm.encode('utf-8')).hexdigest()
    return f"GDBEngine/domain_overrides/{digest}"


def _project_override_entry(gdb_path):
    """Return the settings-style scope/key pair for project overrides."""
    return "GDBEngine", f"domain_overrides/{hashlib.sha1((normalize_gdb_path(gdb_path) or '').encode('utf-8')).hexdigest()}"


def load_project_domain_overrides(gdb_path, project=None):
    """Load project-scoped domain overrides for a GDB, if any."""
    if project is not None:
        prj = project
    else:
        try:
            from qgis.core import QgsProject
        except ImportError:
            return None
        prj = QgsProject.instance()
    if prj is None:
        return None

    raw = ''
    if hasattr(prj, 'customProperty'):
        raw = prj.customProperty(project_override_key(gdb_path), '')
    elif hasattr(prj, 'readEntry'):
        scope, entry_key = _project_override_entry(gdb_path)
        try:
            raw = prj.readEntry(scope, entry_key, '')[0]
        except TypeError:
            try:
                raw = prj.readEntry(scope, entry_key)[0]
            except Exception:
                raw = ''
        except Exception:
            raw = ''

    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        log.warning("Invalid stored domain overrides for %s: %s", gdb_path, exc)
        return None
    return data if isinstance(data, list) else None


def save_project_domain_overrides(gdb_path, domains_meta, project=None):
    """Persist domain overrides into the current QGIS project."""
    if project is not None:
        prj = project
    else:
        try:
            from qgis.core import QgsProject
        except ImportError:
            return False
        prj = QgsProject.instance()
    if prj is None:
        return False

    payload = json.dumps(domains_meta, ensure_ascii=True, sort_keys=True)
    if hasattr(prj, 'setCustomProperty'):
        prj.setCustomProperty(project_override_key(gdb_path), payload)
        return True
    if hasattr(prj, 'writeEntry'):
        scope, entry_key = _project_override_entry(gdb_path)
        try:
            prj.writeEntry(scope, entry_key, payload)
            return True
        except Exception as exc:
            log.warning("Could not write project domain overrides for %s: %s",
                        gdb_path, exc)
            return False
    return False


def clear_project_domain_overrides(gdb_path, project=None):
    """Remove any project-scoped domain overrides for a GDB."""
    if project is not None:
        prj = project
    else:
        try:
            from qgis.core import QgsProject
        except ImportError:
            return False
        prj = QgsProject.instance()
    if prj is None:
        return False

    if hasattr(prj, 'removeCustomProperty'):
        prj.removeCustomProperty(project_override_key(gdb_path))
        return True
    if hasattr(prj, 'removeEntry'):
        scope, entry_key = _project_override_entry(gdb_path)
        try:
            prj.removeEntry(scope, entry_key)
            return True
        except Exception as exc:
            log.warning("Could not remove project domain overrides for %s: %s",
                        gdb_path, exc)
            return False
    if hasattr(prj, 'writeEntry'):
        scope, entry_key = _project_override_entry(gdb_path)
        try:
            prj.writeEntry(scope, entry_key, '')
            return True
        except Exception as exc:
            log.warning("Could not clear project domain overrides for %s: %s",
                        gdb_path, exc)
            return False
    return False


def clear_engine_cache(gdb_path=None):
    """Clear one cached engine or the whole cache."""
    if gdb_path is None:
        _ENGINE_CACHE.clear()
        return
    _ENGINE_CACHE.pop(normalize_gdb_path(gdb_path), None)


def register_engine(engine):
    """Register an engine instance in the shared cache."""
    key = normalize_gdb_path(engine.gdb_path)
    if key:
        _ENGINE_CACHE[key] = engine
    return engine


def get_engine(gdb_path, project=None, refresh=False):
    """Return a shared engine instance for the given GDB path."""
    key = normalize_gdb_path(gdb_path)
    if not key:
        return None
    if refresh or key not in _ENGINE_CACHE:
        engine = GDBEngine(key)
        overrides = load_project_domain_overrides(key, project=project)
        if overrides is not None:
            engine.set_domains_meta(overrides)
        _ENGINE_CACHE[key] = engine
    return _ENGINE_CACHE[key]


# ---------------------------------------------------------------------------
#  GDBEngine
# ---------------------------------------------------------------------------

class GDBEngine:
    """
    Parses an ESRI File Geodatabase and extracts:
      - all_domains          : domain_name -> {code: label}
      - all_domains_meta     : list of rich metadata dicts
      - _field_domains       : layer_lower -> {field_name: domain_name}
      - _cascade_layers      : layer_lower -> cascade info dict
    """

    def __init__(self, gdb_path):
        self.gdb_path          = normalize_gdb_path(gdb_path) or gdb_path
        self.all_domains       = {}       # domain_name -> {code: label}
        self.all_domains_meta  = []       # [{name, description, field_type, ...}]
        self._domains_meta_by_name = {}   # domain_name -> metadata dict
        self._field_domains    = {}       # layer_lower -> {FieldName: domain_name}
        self._all_layer_fields = {}       # layer_lower -> [field_name_lower, ...]
        self._cascade_layers   = {}       # layer_lower -> cascade dict
        self._layer_display_names = {}    # layer_key -> display name
        self._load()

    # ------------------------------------------------------------------
    #  Loading
    # ------------------------------------------------------------------

    def _load(self):
        ds = ogr.Open(self.gdb_path, 0)
        if not ds:
            log.warning("Could not open GDB: %s", self.gdb_path)
            return
        try:
            self._read_basic_layer_info(ds)
            self._read_gdb_items_xml(ds)
        except Exception as e:
            log.error("Error loading GDB %s: %s", self.gdb_path, e)
        finally:
            ds = None

    def _read_basic_layer_info(self, ds):
        """Populate layer skeletons via GDAL (field names + native domains)."""
        self._all_layer_fields = {}
        self._field_domains = {}
        for i in range(ds.GetLayerCount()):
            lyr  = ds.GetLayerByIndex(i)
            key  = self._layer_key(lyr.GetName())
            self._layer_display_names.setdefault(key, lyr.GetName())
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

    # ------------------------------------------------------------------
    #  GDB_Items XML parsing
    # ------------------------------------------------------------------

    def _read_gdb_items_xml(self, ds):
        try:
            sql = (
                "SELECT Name, Definition FROM GDB_Items "
                "WHERE Definition LIKE '%CodedValueDomain%' "
                "OR Definition LIKE '%RangeDomain%' "
                "OR Definition LIKE '%FeatureClass%' "
                "OR Definition LIKE '%Table%'"
            )
            result = ds.ExecuteSQL(sql)
            if not result:
                log.info("GDB_Items query returned no results for %s", self.gdb_path)
                return
        except Exception as e:
            log.warning("Cannot query GDB_Items in %s: %s", self.gdb_path, e)
            return

        layer_xmls = []   # collected for pass-2

        for _ in range(result.GetFeatureCount()):
            feat = result.GetNextFeature()
            lname_raw  = feat.GetField("Name")
            definition = feat.GetField("Definition")
            if not definition:
                continue
            try:
                root = ET.fromstring(definition)
                if "CodedValueDomain" in root.tag or "RangeDomain" in root.tag:
                    self._parse_domain(root)
                else:
                    if lname_raw:
                        layer_xmls.append((lname_raw, root))
            except ET.ParseError as e:
                log.warning("Malformed XML for '%s': %s", lname_raw, e)
            except Exception as e:
                log.warning("Error processing GDB_Items row '%s': %s", lname_raw, e)

        ds.ReleaseResultSet(result)

        # Pass 2 -- Feature classes / tables (domains must be loaded first)
        for lname_raw, root in layer_xmls:
            try:
                self._parse_feature_class(lname_raw, root)
            except Exception as e:
                log.warning("Error parsing feature class '%s': %s", lname_raw, e)

    # ------------------------------------------------------------------

    def _parse_domain(self, root):
        """Parse a single CodedValueDomain or RangeDomain XML element."""
        dname_node = root.find(".//DomainName")
        if dname_node is None or not dname_node.text:
            return
        dname = dname_node.text.strip()

        desc_node  = root.find(".//Description")
        ftype_node = root.find(".//FieldType")
        split_node = root.find(".//SplitPolicy")
        merge_node = root.find(".//MergePolicy")

        ftype = (ftype_node.text.replace('esriFieldType', '')
                 if ftype_node is not None and ftype_node.text else 'String')
        split = (split_node.text.replace('esriSPT', '')
                 if split_node is not None and split_node.text else 'DefaultValue')
        merge = (merge_node.text.replace('esriMPT', '')
                 if merge_node is not None and merge_node.text else 'DefaultValue')

        if "RangeDomain" in root.tag:
            min_node = root.find(".//MinValue")
            max_node = root.find(".//MaxValue")
            self._upsert_domain_meta({
                'name':         dname,
                'description':  desc_node.text if (desc_node is not None and desc_node.text) else dname,
                'field_type':   ftype,
                'domain_type':  'Range',
                'split':        split,
                'merge':        merge,
                'min_value':    min_node.text if (min_node is not None and min_node.text) else None,
                'max_value':    max_node.text if (max_node is not None and max_node.text) else None,
                'coded_values': [],
            })
        else:
            enum = {}
            for cv in root.findall(".//CodedValue"):
                c_name = cv.find("Name")
                c_code = cv.find("Code")
                if c_name is not None and c_code is not None:
                    enum[c_code.text] = c_name.text
            self._upsert_domain_meta({
                'name':         dname,
                'description':  desc_node.text if (desc_node is not None and desc_node.text) else dname,
                'field_type':   ftype,
                'domain_type':  'CodedValue',
                'split':        split,
                'merge':        merge,
                'coded_values': [{'code': k, 'description': v}
                                 for k, v in sorted(enum.items())],
            })

    # ------------------------------------------------------------------

    def _parse_feature_class(self, lname_raw, root):
        """Parse a DEFeatureClassInfo / DETableInfo XML -- generic."""
        lname_lower = self._resolve_layer_storage_key(lname_raw, root)

        if lname_lower not in self._field_domains:
            self._field_domains[lname_lower] = {}
        if lname_lower not in self._all_layer_fields:
            self._all_layer_fields[lname_lower] = []

        # A. Default field -> domain mappings
        for field in root.findall(".//GPFieldInfoEx"):
            fname_node   = field.find("Name")
            fdomain_node = field.find("DomainName")
            if fname_node is None or not fname_node.text:
                continue
            fname = fname_node.text
            if fname.lower() not in self._all_layer_fields[lname_lower]:
                self._all_layer_fields[lname_lower].append(fname.lower())
            if fdomain_node is not None and fdomain_node.text:
                self._field_domains[lname_lower][fname] = fdomain_node.text.strip()

        # B. Subtypes -- fully generic
        subtype_field_node = root.find(".//SubtypeFieldName")
        subtypes = root.findall(".//Subtype")

        if not subtypes or subtype_field_node is None or not subtype_field_node.text:
            return

        subtype_field  = subtype_field_node.text.strip()   # e.g. "Class", "Type", "Category"
        subtype_domain = {}       # code -> label
        dependent_field_domains = {}  # field_name -> {subtype_code: domain_name}

        for st in subtypes:
            st_name = st.find("SubtypeName")
            st_code = st.find("SubtypeCode")
            if not (st_name is not None and st_code is not None
                    and st_name.text and st_code.text):
                continue

            code = st_code.text
            subtype_domain[code] = st_name.text

            # ALL dependent field -> domain mappings for this subtype
            for fi in st.findall(".//SubtypeFieldInfo"):
                fi_fname  = fi.find("FieldName")
                fi_domain = fi.find("DomainName")
                if not (fi_fname is not None and fi_fname.text
                        and fi_domain is not None and fi_domain.text):
                    continue

                dep_field       = fi_fname.text.strip()
                dep_domain_name = fi_domain.text.strip()

                # Skip the subtype field itself
                if dep_field.lower() == subtype_field.lower():
                    continue

                if dep_field not in dependent_field_domains:
                    dependent_field_domains[dep_field] = {}

                dependent_field_domains[dep_field][code] = dep_domain_name

        if subtype_domain:
            self._cascade_layers[lname_lower] = {
                'subtype_field':    subtype_field,
                'subtype_domain':   subtype_domain,
                'dependent_field_domains': dependent_field_domains,
            }

    # ------------------------------------------------------------------
    #  Public API
    # ------------------------------------------------------------------

    def is_cascaded_layer(self, lname):
        """Does this layer have subtype-driven cascading?"""
        return self._resolve_key(lname, self._cascade_layers) is not None

    def get_cascade_data(self, lname):
        """Return the cascade dict for *lname*, or None."""
        key = self._resolve_key(lname, self._cascade_layers)
        if not key:
            return None

        raw = self._cascade_layers[key]
        dependent_fields = {}
        for field_name, subtype_map in raw.get('dependent_field_domains', {}).items():
            dependent_fields[field_name] = {
                code: dict(self.all_domains.get(domain_name, {}))
                for code, domain_name in subtype_map.items()
            }

        return {
            'subtype_field': raw['subtype_field'],
            'subtype_domain': dict(raw['subtype_domain']),
            'dependent_fields': dependent_fields,
            'dependent_field_domains': copy.deepcopy(
                raw.get('dependent_field_domains', {})),
        }

    def get_layer_display_name(self, lname):
        """Return the best known display name for a layer."""
        key = self._resolve_key(lname, self._layer_display_names)
        if not key:
            key = self._resolve_key(lname, self._field_domains)
        if not key:
            key = self._resolve_key(lname, self._all_layer_fields)
        if not key:
            key = self._layer_key(lname)
        return self._layer_display_names.get(key, lname)

    def get_domain_for_field(self, lname, ogr_name, fname):
        """Look up the domain name for a specific field. Returns str or None."""
        fname_lower = fname.lower()
        for candidate in (ogr_name, lname):
            if not candidate:
                continue
            key = self._resolve_key(candidate, self._field_domains)
            if not key:
                continue
            fd = self._field_domains[key]
            # Direct match
            if fname in fd:
                return fd[fname]
            # Case-insensitive
            for k, v in fd.items():
                if k.lower() == fname_lower:
                    return v
        return None

    def get_domain_meta(self, domain_name):
        """Return the metadata dict for a domain, or None."""
        return self._domains_meta_by_name.get(domain_name)

    def export_domains_meta(self):
        """Return a deep copy of the unique domain metadata list."""
        return copy.deepcopy(self.all_domains_meta)

    def set_domains_meta(self, domains_meta):
        """Replace the active domain definitions with the provided metadata."""
        self.all_domains = {}
        self.all_domains_meta = []
        self._domains_meta_by_name = {}

        for meta in domains_meta:
            clean = self._clean_domain_meta(meta)
            self._upsert_domain_meta(clean)

    def rename_domain_references(self, old_name, new_name):
        """Rename a domain and update every field/subtype reference to it."""
        if not old_name or not new_name or old_name == new_name:
            return

        for field_domains in self._field_domains.values():
            for fname, dname in list(field_domains.items()):
                if dname == old_name:
                    field_domains[fname] = new_name

        for cascade in self._cascade_layers.values():
            for subtype_map in cascade.get('dependent_field_domains', {}).values():
                for subtype_code, dname in list(subtype_map.items()):
                    if dname == old_name:
                        subtype_map[subtype_code] = new_name

    def remap_domain_references(self, rename_map):
        """Apply a batch domain rename map without rename-chain side effects."""
        if not rename_map:
            return

        for field_domains in self._field_domains.values():
            for fname, dname in list(field_domains.items()):
                if dname in rename_map:
                    field_domains[fname] = rename_map[dname]

        for cascade in self._cascade_layers.values():
            for subtype_map in cascade.get('dependent_field_domains', {}).values():
                for subtype_code, dname in list(subtype_map.items()):
                    if dname in rename_map:
                        subtype_map[subtype_code] = rename_map[dname]

    def remove_domain_references(self, domain_name):
        """Remove every field/subtype reference to a deleted domain."""
        if not domain_name:
            return

        for field_domains in self._field_domains.values():
            for fname, dname in list(field_domains.items()):
                if dname == domain_name:
                    field_domains.pop(fname, None)

        for cascade in self._cascade_layers.values():
            for dep_field, subtype_map in list(
                    cascade.get('dependent_field_domains', {}).items()):
                cleaned = {
                    code: dname for code, dname in subtype_map.items()
                    if dname != domain_name
                }
                if cleaned:
                    cascade['dependent_field_domains'][dep_field] = cleaned
                else:
                    cascade['dependent_field_domains'].pop(dep_field, None)

    def domain_usage(self, domain_name):
        """Return field/subtype references that currently use a domain."""
        usage = {
            'fields': [],
            'subtypes': [],
        }
        if not domain_name:
            return usage

        for layer_key, field_domains in self._field_domains.items():
            display = self._layer_display_names.get(layer_key, layer_key)
            for field_name, dname in field_domains.items():
                if dname == domain_name:
                    usage['fields'].append((display, field_name))

        for layer_key, cascade in self._cascade_layers.items():
            display = self._layer_display_names.get(layer_key, layer_key)
            for field_name, subtype_map in cascade.get(
                    'dependent_field_domains', {}).items():
                for subtype_code, dname in subtype_map.items():
                    if dname == domain_name:
                        usage['subtypes'].append(
                            (display, field_name, subtype_code))

        return usage

    # ------------------------------------------------------------------
    #  Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_key(lname, dictionary):
        """Find the best matching key: exact, canonical, then longest substring."""
        if not lname:
            return None
        low = lname.lower()
        if low in dictionary:
            return low

        canonical = GDBEngine._layer_key(lname)
        if canonical in dictionary:
            return canonical

        variants = GDBEngine._name_variants(lname)
        for variant in variants:
            if variant in dictionary:
                return variant

        best, best_len = None, 0
        for key in dictionary:
            if key in low or (canonical and key in canonical):
                key_len = len(key)
                if key_len > best_len:
                    best, best_len = key, key_len
        return best

    @staticmethod
    def _layer_key(name):
        """Canonical key for matching feature-class names across providers."""
        if not name:
            return ''
        return re.sub(r'[^a-z0-9]+', '', name.lower())

    @staticmethod
    def _name_variants(name):
        """Common layer-name variants seen in QGIS/GDAL layer labels."""
        raw = (name or '').strip()
        if not raw:
            return []

        variants = {raw.lower(), GDBEngine._layer_key(raw)}
        normalized_path = re.sub(r'[\\/]+', '/', raw).strip('/')
        if normalized_path:
            variants.add(normalized_path.lower())
            variants.add(GDBEngine._layer_key(normalized_path))
            tail = normalized_path.split('/')[-1].strip()
            if tail:
                variants.add(tail.lower())
                variants.add(GDBEngine._layer_key(tail))

        for sep in ('--', '\u2014', '\u2013', '|'):
            if sep in raw:
                tail = raw.split(sep)[-1].strip()
                if tail:
                    variants.add(tail.lower())
                    variants.add(GDBEngine._layer_key(tail))
        return [v for v in variants if v]

    def _resolve_layer_storage_key(self, lname_raw, root=None):
        """Resolve one stable storage key for XML and GDAL layer metadata."""
        candidates = []
        if lname_raw:
            candidates.append(lname_raw)
        if root is not None:
            for path in ("./Name", "./AliasName", "./CatalogPath"):
                node = root.find(path)
                if node is None or not node.text:
                    continue
                value = node.text.strip()
                if path == "./CatalogPath":
                    normalized = re.sub(r'[\\/]+', '/', value).strip('/')
                    if normalized:
                        candidates.append(normalized)
                        tail = normalized.split('/')[-1].strip()
                        if tail:
                            candidates.append(tail)
                    continue
                if value:
                    candidates.append(value)

        for candidate in candidates:
            key = self._layer_key(candidate)
            if key in self._field_domains or key in self._all_layer_fields:
                self._layer_display_names.setdefault(key, candidate)
                return key

        for candidate in candidates:
            key = self._layer_key(candidate)
            if key:
                self._layer_display_names.setdefault(key, candidate)
                return key

        key = self._layer_key(lname_raw)
        self._layer_display_names.setdefault(key, lname_raw or key)
        return key

    @staticmethod
    def _clean_domain_meta(meta):
        """Normalize a domain metadata record."""
        clean = {
            'name': str(meta.get('name', '')).strip(),
            'description': str(meta.get('description', '') or '').strip(),
            'field_type': str(meta.get('field_type', 'String') or 'String'),
            'domain_type': str(meta.get('domain_type', 'CodedValue') or 'CodedValue'),
            'split': str(meta.get('split', 'DefaultValue') or 'DefaultValue'),
            'merge': str(meta.get('merge', 'DefaultValue') or 'DefaultValue'),
            'min_value': meta.get('min_value'),
            'max_value': meta.get('max_value'),
            'coded_values': [],
        }

        if clean['domain_type'] == 'CodedValue':
            seen_codes = {}
            for cv in meta.get('coded_values', []):
                code = str(cv.get('code', '')).strip()
                desc = str(cv.get('description', '') or '').strip()
                if code == '':
                    continue
                seen_codes[code] = desc
            clean['coded_values'] = [
                {'code': code, 'description': desc}
                for code, desc in seen_codes.items()
            ]
            clean['min_value'] = None
            clean['max_value'] = None
        else:
            clean['coded_values'] = []
            clean['min_value'] = (
                None if clean['min_value'] in ('', None) else str(clean['min_value']))
            clean['max_value'] = (
                None if clean['max_value'] in ('', None) else str(clean['max_value']))

        return clean

    def _upsert_domain_meta(self, meta):
        """Insert or replace a domain so dict/list views stay consistent."""
        clean = self._clean_domain_meta(meta)
        name = clean['name']
        if not name:
            return

        if clean['domain_type'] == 'CodedValue':
            self.all_domains[name] = {
                cv['code']: cv['description']
                for cv in clean.get('coded_values', [])
            }
        else:
            self.all_domains[name] = {}

        if name in self._domains_meta_by_name:
            for idx, existing in enumerate(self.all_domains_meta):
                if existing['name'] == name:
                    self.all_domains_meta[idx] = clean
                    break
        else:
            self.all_domains_meta.append(clean)

        self._domains_meta_by_name[name] = clean
