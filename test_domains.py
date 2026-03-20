import os
import warnings
from gdb_engine.gdb_engine import GDBEngine

warnings.filterwarnings("ignore")

def check_gdb(gdb_path):
    print("Checking GDB:", gdb_path)
    engine = GDBEngine(gdb_path)
    print("\nDomains count:", len(engine.all_domains))

    interesting = sorted(engine._field_domains.keys())[:25]
    for layer_key in interesting:
        fields_with_domains = sorted(engine._field_domains.get(layer_key, {}).items())
        if fields_with_domains or "water" in layer_key or "tree" in layer_key or "pnt" in layer_key:
            print(f"Layer: {layer_key}")
            print(f"  Fields with domains: {fields_with_domains[:10]}")
            all_fields = engine._all_layer_fields.get(layer_key, [])
            print(f"  All fields: {all_fields[:7]}...")
            print("---")

if __name__ == '__main__':
    check_gdb(r"s:\SoftWare\GDB reader\AMRUT2.0_NEW_GDB12-9-25.gdb\AMRUT2.0_NEW_GDB12-9-25.gdb")
