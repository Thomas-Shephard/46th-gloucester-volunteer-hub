from workers import asgi

from hub.app import app


class Default(asgi.entrypoint(app)):
    pass
