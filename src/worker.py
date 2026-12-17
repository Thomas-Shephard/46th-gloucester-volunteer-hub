from starlette.requests import Request
from workers import asgi

from app import app
from catchup import run_one


class Default(asgi.entrypoint(app)):
    async def scheduled(self, controller, *args):
        await run_one(Request({"type": "http", "env": self.env}))
