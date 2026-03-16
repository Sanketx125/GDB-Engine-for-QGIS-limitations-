"""gdb_engine/__init__.py"""

def classFactory(iface):
    from .plugin import GDBEnginePlugin
    return GDBEnginePlugin(iface)
