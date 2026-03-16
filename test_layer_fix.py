import sys
import os

# Add plugin dir to path so we can import gdb_engine
plugin_dir = r"S:\SoftWare\GDB reader\tool\gdb_engine"
if plugin_dir not in sys.path:
    sys.path.append(plugin_dir)

import layer_fix

cd = {"1": "A"}
cs = {"1": {"1": "B"}}

print("Generating init_code...")
init_code = layer_fix.make_cascade_init(cd, cs)
print("Code generated.")

try:
    print("Executing code...")
    exec(compile(init_code, '<string>', 'exec'), globals())
    print("SUCCESS")
except Exception as e:
    import traceback
    traceback.print_exc()
