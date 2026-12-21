import json

from starlette.requests import Request
from workers import Response, WorkerEntrypoint

from tools.index_drive import scan


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        if request.headers.get("authorization") != self.env.RUN_TOKEN:
            return Response("Forbidden", status=403)
        root = self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID
        photos = await scan(Request({"type": "http", "env": self.env}), root)
        return Response(json.dumps({"root": root, "photos": photos}))
