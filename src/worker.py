from workers import asgi

from app import app


class Default(asgi.entrypoint(app)):
    pass
