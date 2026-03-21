"""
plugin.py  --  GDB Engine main plugin class

On load:
  - Checks GDAL version (>= 3.3 recommended)
  - Auto-configures every GDB layer already in project
  - Listens for new layers added -- configures them instantly
  - Adds toolbar for Workspace Domains viewer + Re-apply + Create Features
  - Ctrl+Shift+D opens the Workspace Domains dialog
  - Ctrl+Shift+F toggles the Create Features panel (ArcGIS-style)
  - Supports multiple GDB files
"""

import os
from qgis.PyQt.QtWidgets import QAction, QMessageBox, QInputDialog
from qgis.PyQt.QtGui import QIcon, QKeySequence
from qgis.PyQt.QtCore import Qt
from qgis.core import QgsProject, QgsVectorLayer, QgsMessageLog, Qgis

from .gdb_engine import (
    get_engine, clear_engine_cache, get_gdb_path, check_gdal_version,
)
from .layer_fix import configure_layer, configure_all_layers
from .domains_dialog import WorkspaceDomainsDialog
from .create_features_panel import CreateFeaturesPanel

PLUGIN_TAG = "GDB Engine"


def _icon(name="icon.png"):
    base_dir = os.path.dirname(__file__)
    path = os.path.join(base_dir, name)
    if not os.path.exists(path) and name != "icon.png":
        fallback_path = os.path.join(base_dir, "icon.png")
        if os.path.exists(fallback_path):
            path = fallback_path
    return QIcon(path)


class GDBEnginePlugin:

    def __init__(self, iface):
        self.iface   = iface
        self.actions = []
        self.toolbar = None
        self.menu    = "&GDB Engine"
        self._engines = {}   # gdb_path -> GDBEngine
        self._create_panel = None
        self._domains_dlg  = None   # tracked separately; never use WA_DeleteOnClose

    # -- QGIS lifecycle ----------------------------------------------------

    def initGui(self):
        # Check GDAL version on startup
        gdal_ok, gdal_ver = check_gdal_version()
        if not gdal_ok:
            QgsMessageLog.logMessage(
                f"GDAL {gdal_ver} detected. GDB Engine works best with "
                f"GDAL >= 3.3 for full domain support. Some features may "
                f"not work correctly.",
                PLUGIN_TAG, Qgis.Warning)

        # Toolbar
        self.toolbar = self.iface.addToolBar("GDB Engine")
        self.toolbar.setObjectName("GDBEngineBar")

        # Action: Create Features panel (ArcGIS-style)
        self.act_create = QAction(
            _icon("icon.png"),
            "Create Features Panel",
            self.iface.mainWindow())
        self.act_create.setToolTip(
            "Toggle ArcGIS-style Create Features panel  (Ctrl+Shift+F)\n"
            "Click a template or category to start digitising")
        self.act_create.setShortcut(QKeySequence("Ctrl+Shift+F"))
        self.act_create.setCheckable(True)
        self.act_create.triggered.connect(self._toggle_create_panel)
        self.iface.addPluginToVectorMenu(self.menu, self.act_create)
        self.toolbar.addAction(self.act_create)
        self.actions.append(self.act_create)

        # Action: Workspace Domains viewer
        self.act_domains = QAction(
            _icon("icon_domains.png"),
            "Workspace Domains\u2026",
            self.iface.mainWindow())
        self.act_domains.setToolTip(
            "Open Workspace Domains viewer  (Ctrl+Shift+D)\n"
            "Shows all GDB domains like ArcCatalog Workspace Domains dialog")
        self.act_domains.setShortcut(QKeySequence("Ctrl+Shift+D"))
        self.act_domains.triggered.connect(self._open_domains)
        self.iface.addPluginToVectorMenu(self.menu, self.act_domains)
        self.toolbar.addAction(self.act_domains)
        self.actions.append(self.act_domains)

        # Action: Re-apply all domain fixes
        self.act_fix = QAction(
            _icon("icon_fix.png"),
            "Re-apply GDB Domain Fixes",
            self.iface.mainWindow())
        self.act_fix.setToolTip(
            "Re-apply domain widgets to all loaded GDB layers")
        self.act_fix.triggered.connect(self._reapply)
        self.iface.addPluginToVectorMenu(self.menu, self.act_fix)
        self.toolbar.addAction(self.act_fix)
        self.actions.append(self.act_fix)

        # Connect to project signals
        QgsProject.instance().layersAdded.connect(self._on_layers_added)
        QgsProject.instance().cleared.connect(self._on_project_cleared)

        # Auto-configure already loaded layers
        self._reapply(silent=True)

        QgsMessageLog.logMessage(
            f"GDB Engine loaded (GDAL {gdal_ver}).", PLUGIN_TAG, Qgis.Info)

    def unload(self):
        # Remove Create Features panel
        if self._create_panel:
            try:
                self._create_panel.close()
            except RuntimeError:
                pass
            self.iface.removeDockWidget(self._create_panel)
            self._create_panel.deleteLater()
            self._create_panel = None

        # Close Domains dialog if open
        self._close_domains_dlg()

        for act in self.actions:
            self.iface.removePluginVectorMenu(self.menu, act)
            self.iface.removeToolBarIcon(act)
        if self.toolbar:
            self.toolbar.deleteLater()
            self.toolbar = None
        try:
            QgsProject.instance().layersAdded.disconnect(self._on_layers_added)
            QgsProject.instance().cleared.disconnect(self._on_project_cleared)
        except (TypeError, RuntimeError):
            pass
        for gp in list(self._engines):
            clear_engine_cache(gp)
        self._engines.clear()

    # -- Signals -----------------------------------------------------------

    def _on_layers_added(self, layers):
        """Auto-configure any new GDB layer the moment it is added."""
        for layer in layers:
            if not isinstance(layer, QgsVectorLayer):
                continue
            gp = get_gdb_path(layer)
            if not gp:
                continue
            if gp not in self._engines:
                self._engines[gp] = get_engine(gp)
            configure_layer(layer, self._engines[gp])

        # Update Create Features panel if open
        if self._create_panel:
            self._create_panel.set_engines(self._engines)

    def _on_project_cleared(self):
        for gp in list(self._engines):
            clear_engine_cache(gp)
        self._engines.clear()
        self._close_domains_dlg()
        if self._create_panel:
            self._create_panel.set_engines({})

    # -- Actions -----------------------------------------------------------

    def _reapply(self, checked=False, silent=False):
        """Configure every GDB layer in the current project."""
        count, engines = configure_all_layers()
        self._engines.update(engines)
        if not silent:
            self.iface.messageBar().pushMessage(
                "GDB Engine",
                f"Domain fixes applied to {count} layer(s). "
                "Open any feature to test.",
                level=Qgis.Success, duration=5)
        # Sync panel
        if self._create_panel:
            self._create_panel.set_engines(self._engines)

    def _toggle_create_panel(self, checked):
        """Show / hide the ArcGIS-style Create Features panel."""
        if self._create_panel is None:
            self._create_panel = CreateFeaturesPanel(
                self.iface, self._engines)
            self.iface.addDockWidget(Qt.RightDockWidgetArea, self._create_panel)
            self._create_panel.visibilityChanged.connect(
                lambda vis: self.act_create.setChecked(vis))
        if checked:
            self._create_panel.set_engines(self._engines)
            self._create_panel.show()
        else:
            self._create_panel.hide()

    def _domains_dlg_alive(self):
        """Return True if the domains dialog exists and hasn't been destroyed."""
        if self._domains_dlg is None:
            return False
        try:
            # Accessing any property on a deleted C++ Qt object raises RuntimeError
            _ = self._domains_dlg.isVisible()
            return True
        except RuntimeError:
            self._domains_dlg = None
            return False

    def _close_domains_dlg(self):
        """Safely close and forget the domains dialog."""
        if self._domains_dlg_alive():
            try:
                self._domains_dlg.close()
            except RuntimeError:
                pass
        self._domains_dlg = None

    def _open_domains(self):
        """Open the Workspace Domains viewer dialog.

        BUG FIXED: the old code used WA_DeleteOnClose which deleted the C++
        object while self._domains_dlg still held a Python reference. The next
        call to _open_domains then called self._domains_dlg.isVisible() on the
        deleted object → RuntimeError crash.

        Fix: do NOT use WA_DeleteOnClose. Track liveness via _domains_dlg_alive()
        which catches RuntimeError if the C++ object was somehow deleted anyway.
        """
        # Build engines for every loaded GDB if not cached
        for layer in QgsProject.instance().mapLayers().values():
            gp = get_gdb_path(layer)
            if gp and gp not in self._engines:
                self._engines[gp] = get_engine(gp)

        if not self._engines:
            QMessageBox.warning(
                self.iface.mainWindow(),
                "No GDB loaded",
                "No File Geodatabase layer is currently loaded.\n"
                "Load your GDB layers first, then open Workspace Domains.")
            return

        # Pick which GDB to show
        if len(self._engines) == 1:
            engine = next(iter(self._engines.values()))
        else:
            paths = list(self._engines.keys())
            base_counts = {}
            for p in paths:
                base = os.path.basename(p)
                base_counts[base] = base_counts.get(base, 0) + 1

            names = []
            for p in paths:
                base = os.path.basename(p)
                if base_counts[base] > 1:
                    parent = os.path.basename(os.path.dirname(p))
                    names.append(f"{base}  [{parent}]")
                else:
                    names.append(base)
            paths = list(self._engines.keys())
            chosen, ok = QInputDialog.getItem(
                self.iface.mainWindow(),
                "Select GDB",
                "Multiple GDB files loaded. Choose one:",
                names, 0, False)
            if not ok:
                return
            idx = names.index(chosen)
            engine = self._engines[paths[idx]]

        if not engine.all_domains_meta:
            gdal_ok, gdal_ver = check_gdal_version()
            msg = "No coded-value or range domains were found in this GDB."
            if not gdal_ok:
                msg += (f"\n\nGDAL {gdal_ver} detected -- upgrade to >= 3.3 "
                        "for full domain support.")
            QMessageBox.warning(
                self.iface.mainWindow(), "No Domains Found", msg)
            return

        if self._domains_dlg_alive():
            # Already open — bring to front
            self._domains_dlg.raise_()
            self._domains_dlg.activateWindow()
        else:
            self._domains_dlg = WorkspaceDomainsDialog(
                engine, self._engines, self.iface.mainWindow())
            # Do NOT set WA_DeleteOnClose — that deletes the C++ object while
            # self._domains_dlg still holds a Python reference, causing a
            # RuntimeError crash the next time _open_domains is called.
            self._domains_dlg.show()
