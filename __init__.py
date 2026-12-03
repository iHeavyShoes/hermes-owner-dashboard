"""owner-board: the "Owner Dashboard" Desktop pane (desktop/plugin.js) and its backend (dashboard/plugin_api.py).

The agent half registers nothing: no tools, no hooks. ``register`` exists so the package loads
cleanly through ``hermes plugins doctor`` and ``plugins.enabled`` (which gates the backend import).
"""

PLUGIN_NAME = "owner-board"
__version__ = "1.0.0"


def register(ctx) -> None:  # noqa: ARG001 - nothing to register on the agent side
    return None
