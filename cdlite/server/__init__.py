"""Local web server for CD Lite 2."""
from .app import create_app, serve

__all__ = ["create_app", "serve"]
