from starlette.requests import Request
from workers import asgi

from hub.app import app
from hub.photos.captions import run_one


class Default(asgi.entrypoint(app)):  # ty: ignore[unsupported-base]
    async def scheduled(self, controller, *args):
        await run_one(Request({"type": "http", "env": self.env}))
