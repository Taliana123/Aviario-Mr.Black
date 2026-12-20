"""WSGI entry point for hosted deployments."""
import os

from werkzeug.middleware.dispatcher import DispatcherMiddleware

os.environ.setdefault("AVIARIO_HTTPS", "1")

from app import app, init_db

init_db()
prefix = os.environ.get("AVIARIO_URL_PREFIX", "").strip().rstrip("/")
if prefix:
    if not prefix.startswith("/"):
        prefix = f"/{prefix}"
    application = DispatcherMiddleware(app.wsgi_app, {prefix: app.wsgi_app})
else:
    application = app
