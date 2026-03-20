import os
import sqlite3
import warnings
from osgeo import ogr

warnings.filterwarnings("ignore")

def dump_xml(gdb_path):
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
        
        with open(f"{name}_definition.xml", "w", encoding="utf-8") as f:
            f.write(definition)
        print(f"Dumped {name}_definition.xml")

    ds.ReleaseResultSet(layer)

if __name__ == '__main__':
    dump_xml(r"s:\SoftWare\GDB reader\AMRUT2.0_NEW_GDB12-9-25.gdb\AMRUT2.0_NEW_GDB12-9-25.gdb")
