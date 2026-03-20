import os
import sqlite3
import warnings
from osgeo import ogr

warnings.filterwarnings("ignore")

def extract_domains(gdb_path):
    print("Checking GDB:", gdb_path)
    ds = ogr.Open(gdb_path, 0)
    if not ds: return

    # Domains are typically stored in GDB_Items with Type = {8C368B12-A12E-4C7E-9638-C9C64E69E98F}
    # Let's search by Definition containing 'CodedValueDomain' or similar
    sql = "SELECT Name, Definition FROM GDB_Items WHERE Definition LIKE '%CodedValueDomain%' OR Definition LIKE '%RangeDomain%'"
    layer = ds.ExecuteSQL(sql)
    if not layer: 
        print("No domains found!")
        return

    print(f"Found {layer.GetFeatureCount()} domains")
    for i in range(min(layer.GetFeatureCount(), 5)):
        feat = layer.GetNextFeature()
        name = feat.GetField("Name")
        definition = feat.GetField("Definition")
        print(f"=== {name} ===")
        print(definition[:2000] if definition else "No XML")
        print("---")

    ds.ReleaseResultSet(layer)

if __name__ == '__main__':
    extract_domains(r"s:\SoftWare\GDB reader\AMRUT2.0_NEW_GDB12-9-25.gdb\AMRUT2.0_NEW_GDB12-9-25.gdb")
