"""
plugin.py  —  GDB Engine main plugin class

On load:
  • Auto-configures every GDB layer already in project
  • Listens for new layers added — configures them instantly
  • Adds toolbar button + menu item for Workspace Domains viewer
  • Ctrl+Shift+D shortcut opens the Workspace Domains dialog
"""

import os
from qgis.PyQt.QtWidgets import QAction, QMessageBox
from qgis.PyQt.QtGui import QIcon, QKeySequence
from qgis.PyQt.QtCore import QSettings
from qgis.core import QgsProject, QgsVectorLayer, QgsMessageLog, Qgis

from .gdb_engine import GDBEngine, get_gdb_path
from .layer_fix import configure_layer, configure_all_layers
from .domains_dialog import WorkspaceDomainsDialog

PLUGIN_TAG = "GDB Engine"


def _icon(name="icon.png"):
    base_dir = os.path.dirname(__file__)
    path = os.path.join(base_dir, name)
    if not os.path.exists(path) and name != "icon.png":
        # Fallback to the default icon if a specific one is missing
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
        self._engines = {}   # gdb_path → GDBEngine

    # ── QGIS lifecycle ────────────────────────────────────────────────────────

    def initGui(self):
        # Enable macros automatically so form init runs without the popup
        s = QSettings()
        s.setValue("qgis/enableMacros", 3)   # 3 = Always enabled

        # Toolbar
        self.toolbar = self.iface.addToolBar("GDB Engine")
        self.toolbar.setObjectName("GDBEngineBar")

        # Action: Workspace Domains viewer
        self.act_domains = QAction(
            _icon("icon_domains.png"),
            "Workspace Domains…",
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
            "Re-apply Class/Sub_Class domain widgets to all loaded GDB layers")
        self.act_fix.triggered.connect(self._reapply)
        self.iface.addPluginToVectorMenu(self.menu, self.act_fix)
        self.toolbar.addAction(self.act_fix)
        self.actions.append(self.act_fix)

        # Connect to project signals
        QgsProject.instance().layersAdded.connect(self._on_layers_added)
        QgsProject.instance().cleared.connect(self._on_project_cleared)

        # Auto-configure already loaded layers
        self._reapply(silent=True)

        QgsMessageLog.logMessage("GDB Engine loaded.", PLUGIN_TAG, Qgis.Info)

    def unload(self):
        for act in self.actions:
            self.iface.removePluginVectorMenu(self.menu, act)
            self.iface.removeToolBarIcon(act)
        if self.toolbar:
            self.toolbar.deleteLater()
            self.toolbar = None
        try:
            QgsProject.instance().layersAdded.disconnect(self._on_layers_added)
            QgsProject.instance().cleared.disconnect(self._on_project_cleared)
        except Exception:
            pass

    # ── Signals ───────────────────────────────────────────────────────────────

    def _on_layers_added(self, layers):
        """Auto-configure any new GDB layer the moment it's added."""
        for layer in layers:
            if not isinstance(layer, QgsVectorLayer):
                continue
            gp = get_gdb_path(layer)
            if not gp:
                continue
            if gp not in self._engines:
                self._engines[gp] = GDBEngine(gp)
            configure_layer(layer, self._engines[gp])

    def _on_project_cleared(self):
        self._engines.clear()

    # ── Actions ───────────────────────────────────────────────────────────────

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

    def _open_domains(self):
        """Open the Workspace Domains viewer dialog."""
        # Find a loaded GDB engine
        engine = None
        if self._engines:
            engine = next(iter(self._engines.values()))
        else:
            # Try to build one from loaded layers
            for layer in QgsProject.instance().mapLayers().values():
                gp = get_gdb_path(layer)
                if gp:
                    engine = GDBEngine(gp)
                    self._engines[gp] = engine
                    break

        if not engine:
            QMessageBox.warning(
                self.iface.mainWindow(),
                "No GDB loaded",
                "No File Geodatabase layer is currently loaded in the project.\n"
                "Load your GDB layers first, then open Workspace Domains.")
            return

        if not engine.all_domains_meta:
            QMessageBox.warning(
                self.iface.mainWindow(),
                "No Domains Found",
                "No coded-value domains were found in the GDB.\n"
                "Check that GDAL ≥ 3.3 is installed.")
            return

        if not hasattr(self, '_domains_dlg') or not self._domains_dlg.isVisible():
            self._domains_dlg = WorkspaceDomainsDialog(engine, self.iface.mainWindow())
            # Ensure dialog cleans up when closed
            from qgis.PyQt.QtCore import Qt
            self._domains_dlg.setAttribute(Qt.WA_DeleteOnClose)
            self._domains_dlg.show()
        else:
            self._domains_dlg.raise_()
            self._domains_dlg.activateWindow()
