import os
from osgeo import ogr

def check_subtypes(gdb_path):
    print("Checking GDB:", gdb_path)
    ds = ogr.Open(gdb_path, 0)
    if not ds:
        print("Failed to open")
        return

    for i in range(ds.GetLayerCount()):
        layer = ds.GetLayerByIndex(i)
        name = layer.GetName()
        if "water" in name.lower() or "building" in name.lower() or "tree" in name.lower():
            # Check for subtypes support via executing SQL or GetMetadata
            print(f"Layer: {name}")
            try:
                md = layer.GetMetadata("json:ESRI")
                md2 = layer.GetMetadata("json:ESRI_Subtypes")
                md3 = layer.GetMetadata()
                print("  Metadata json:ESRI keys:", md.keys() if md else "None")
                print("  Metadata json:ESRI_Subtypes keys:", md2.keys() if md2 else "None")
                print("  Metadata keys:", md3.keys() if md3 else "None")
                
                # Try getting subtypes via SQL
                # SELECT * FROM GDB_Items WHERE Type = '{70737809-852C-4A03-9E22-2CECEA5B9BFA}' # subtypes?
            except Exception as e:
                print("  Error:", e)
            print("---")

if __name__ == '__main__':
    check_subtypes(r"s:\SoftWare\GDB reader\AMRUT2.0_NEW_GDB12-9-25.gdb\AMRUT2.0_NEW_GDB12-9-25.gdb")
