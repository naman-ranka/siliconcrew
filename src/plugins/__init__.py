"""SiliconCrew plugins — open-source EDA tools as drop-in packages.

See docs/PLUGINS.md for the format and src/plugins/manifest.py for the schema.
Public surface:

    get_registry()        the process-wide plugin registry (loaded once)
    load_registry(...)    load from explicit roots (tests, the CLI)
    plugin_module(n, m)   import module ``m`` of plugin ``n``
    load_manifest(dir)    parse + validate one plugin directory
"""
from src.plugins.loader import (  # noqa: F401
    BUNDLED,
    BUNDLED_ROOT,
    USER,
    LoadedPlugin,
    PluginRegistry,
    get_registry,
    load_registry,
    plugin_module,
    read_enabled,
    reset_registry,
    user_plugins_dir,
    write_enabled,
)
from src.plugins.manifest import PluginError, PluginManifest, load_manifest  # noqa: F401
