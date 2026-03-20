import os
import sys
# Add path to ensure we load the local module
sys.path.insert(0, os.path.dirname(__file__))

from gdb_engine.gdb_engine import GDBEngine
import warnings
warnings.filterwarnings("ignore")

def test_engine():
    gdb_path = r"s:\SoftWare\GDB reader\AMRUT2.0_NEW_GDB12-9-25.gdb\AMRUT2.0_NEW_GDB12-9-25.gdb"
    print("Loading engine for", gdb_path)
    engine = GDBEngine(gdb_path)
    
    print("\nTotal domains loaded:", len(engine.all_domains))
    print("Cascaded layers identified:", list(engine._cascade_layers.keys()))
    
    print("\nTesting layer Tree_Pnt...")
    print("is_cascaded_layer('Tree_Pnt'):", engine.is_cascaded_layer("Tree_Pnt"))
    print("get_domain_for_field('Tree_Pnt', '', 'Class'):", engine.get_domain_for_field("Tree_Pnt", "", "Class"))
    
    print("\nTesting layer BuildingFootprint...")
    print("is_cascaded_layer('BuildingFootprint'):", engine.is_cascaded_layer("BuildingFootprint"))
    cascade = engine.get_cascade_data("BuildingFootprint") or {}
    print("Subtype field:", cascade.get("subtype_field"))
    print("Subtype labels sample:",
          dict(list((cascade.get("subtype_domain") or {}).items())[:3]))
    dep = ((cascade.get("dependent_fields") or {}).get("Sub_Class") or {})
    print("Class-to-Sub domain sample (code 1):", dict(list(dep.get('1', {}).items())[:3]))
    
if __name__ == '__main__':
    test_engine()
