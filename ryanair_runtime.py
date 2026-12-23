"""Ryanair runtime bootstrap: one configured guild, one server setup implementation."""

def setup(app):
    if getattr(app, "_ryanair_runtime_applied", False):
        return
    app._ryanair_runtime_applied = True
    import server_runtime
    server_runtime.setup(app)
