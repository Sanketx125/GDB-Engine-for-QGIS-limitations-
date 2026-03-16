"""
build_plugin.py
Run this from the folder that CONTAINS your plugin folder.

Folder structure expected:
  your_folder/
    build_plugin.py        <- this file
    gdb_engine/
      __init__.py
      metadata.txt
      plugin.py
      gdb_engine.py
      layer_fix.py
      domains_dialog.py
      icon.png  (or any icon files)

Usage:
  python build_plugin.py

Output:
  gdb_engine.zip   <- install this in QGIS
"""

import os
import zipfile

# Config
PLUGIN_FOLDER = "gdb_engine"          # folder name = plugin name in QGIS
OUTPUT_ZIP = "gdb_engine.zip"         # output zip file name

# Files/folders to exclude
EXCLUDE_DIRS = {"__pycache__", ".git", ".idea", "venv", "env"}
EXCLUDE_EXTS = {".pyc", ".pyo", ".pyd", ".egg-info"}
EXCLUDE_FILES = {".DS_Store", "Thumbs.db", "build_plugin.py"}


def should_exclude(path):
    name = os.path.basename(path)
    if name in EXCLUDE_FILES:
        return True
    if os.path.isdir(path) and name in EXCLUDE_DIRS:
        return True
    _, ext = os.path.splitext(name)
    if ext in EXCLUDE_EXTS:
        return True
    return False


def build():
    if not os.path.isdir(PLUGIN_FOLDER):
        print(f"ERROR: Plugin folder '{PLUGIN_FOLDER}' not found.")
        print(f"Make sure build_plugin.py is in the folder that CONTAINS '{PLUGIN_FOLDER}/'")
        return

    required = ["__init__.py", "metadata.txt", "plugin.py"]
    missing = [
        filename
        for filename in required
        if not os.path.isfile(os.path.join(PLUGIN_FOLDER, filename))
    ]
    if missing:
        print(f"ERROR: Missing required files in '{PLUGIN_FOLDER}/': {missing}")
        return

    if os.path.exists(OUTPUT_ZIP):
        os.remove(OUTPUT_ZIP)
        print(f"Removed old {OUTPUT_ZIP}")

    file_count = 0
    with zipfile.ZipFile(OUTPUT_ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(PLUGIN_FOLDER):
            dirs[:] = [
                dirname
                for dirname in dirs
                if not should_exclude(os.path.join(root, dirname))
            ]

            for fname in files:
                fpath = os.path.join(root, fname)
                if should_exclude(fpath):
                    continue

                arcname = os.path.relpath(fpath, start=os.path.dirname(PLUGIN_FOLDER))
                zf.write(fpath, arcname)
                print(f"  + {arcname}")
                file_count += 1

    size_kb = os.path.getsize(OUTPUT_ZIP) / 1024
    print(f"\nDone - {file_count} files -> {OUTPUT_ZIP} ({size_kb:.1f} KB)")
    print("\nInstall in QGIS:")
    print("  Plugins -> Manage and Install Plugins -> Install from ZIP")
    print(f"  -> select {OUTPUT_ZIP}")


if __name__ == "__main__":
    build()
