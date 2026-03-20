import os
import sqlite3
import warnings
from osgeo import ogr

warnings.filterwarnings("ignore")

def extract_gdb_items(gdb_path):
    print("Checking GDB:", gdb_path)
    ds = ogr.Open(gdb_path, 0)
    if not ds:
        print("Failed to open")
        return

    # Check if we can read GDB_Items
    sql = "SELECT Name, Definition FROM GDB_Items WHERE Name IN ('Tree_Pnt', 'Water_Body_Pnt', 'BuildingFootprint', 'Building_Footprint')"
    try:
        layer = ds.ExecuteSQL(sql)
        if layer:
            print(f"Found {layer.GetFeatureCount()} items.")
            for i in range(layer.GetFeatureCount()):
                feat = layer.GetNextFeature()
                name = feat.GetField("Name")
                definition = feat.GetField("Definition")
                print(f"=== {name} ===")
                if definition:
                    print(definition[:1000]) # Print first 1000 chars of XML
                    print("... contains Subtype? ", "Subtype" in definition)
                else:
                    print("No definition")
            ds.ReleaseResultSet(layer)
        else:
            print("Query failed or returned NO items.")
    except Exception as e:
        print("SQL Error:", e)

if __name__ == '__main__':
    extract_gdb_items(r"s:\SoftWare\GDB reader\AMRUT2.0_NEW_GDB12-9-25.gdb\AMRUT2.0_NEW_GDB12-9-25.gdb")
