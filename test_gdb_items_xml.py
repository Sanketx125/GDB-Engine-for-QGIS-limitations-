import os
import sqlite3
import warnings
import xml.etree.ElementTree as ET
from osgeo import ogr

warnings.filterwarnings("ignore")

def extract_gdb_items(gdb_path):
    print("Checking GDB:", gdb_path)
    ds = ogr.Open(gdb_path, 0)
    if not ds: return

    sql = "SELECT Name, Definition FROM GDB_Items WHERE Name IN ('Tree_Pnt', 'Water_Body_Pnt', 'BuildingFootprint', 'ulu_poly', 'LULC_Pnt')"
    layer = ds.ExecuteSQL(sql)
    if not layer: return

    for i in range(layer.GetFeatureCount()):
        feat = layer.GetNextFeature()
        name = feat.GetField("Name")
        definition = feat.GetField("Definition")
        if not definition: continue
        
        print(f"\n=== {name} ===")
        # Parse XML
        try:
            root = ET.fromstring(definition)
            # Find field domains
            print("Fields with domains:")
            # XML namespace might be typens or xmlns etc, just search all
            for field in root.findall(".//GPFieldInfoEx"):
                fname = field.find("Name")
                fdomain = field.find("DomainName")
                if fdomain is not None and fdomain.text:
                    print(f"  Field: {fname.text if fname is not None else '?'} -> Domain: {fdomain.text}")
            
            # Find subtypes
            subtypes = root.findall(".//Subtype")
            if subtypes:
                print(f"Subtypes found ({len(subtypes)}):")
                for st in subtypes:
                    st_name = st.find("SubtypeName")
                    st_code = st.find("SubtypeCode")
                    print(f"  Subtype: {st_name.text if st_name is not None else '?'} (Code: {st_code.text if st_code is not None else '?'})")
                    for fi in st.findall(".//FieldInfo"):
                        f_name = fi.find("FieldName")
                        d_name = fi.find("DomainName")
                        if d_name is not None and d_name.text:
                            print(f"    Field: {f_name.text if f_name is not None else '?'} -> Domain: {d_name.text}")
            else:
                print("No subtypes found.")
        except Exception as e:
            print("XML Error:", e)

    ds.ReleaseResultSet(layer)

if __name__ == '__main__':
    extract_gdb_items(r"s:\SoftWare\GDB reader\AMRUT2.0_NEW_GDB12-9-25.gdb\AMRUT2.0_NEW_GDB12-9-25.gdb")
