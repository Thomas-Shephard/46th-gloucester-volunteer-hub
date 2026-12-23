from fastapi import HTTPException
from starlette.requests import Request
from workers import Response, WorkerEntrypoint

from tools.index_drive import scan


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        if request.headers.get("authorization") != self.env.RUN_TOKEN:
            return Response("Forbidden", status=403)
        root = self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID
        try:
            photos = await scan(Request({"type": "http", "env": self.env}), root)
        except HTTPException as exc:
            return Response(exc.detail, status=422)
        except (RuntimeError, ValueError) as exc:
            return Response(str(exc), status=422)
        return Response.from_json({"root": root, "photos": photos})
