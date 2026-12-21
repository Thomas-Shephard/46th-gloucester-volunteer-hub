from workers import asgi

from hub.app import app

Default = asgi.entrypoint(app)
