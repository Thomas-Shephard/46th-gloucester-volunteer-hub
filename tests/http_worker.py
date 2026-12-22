import json

from workers import Response, WorkerEntrypoint

from src.hub import http
from src.hub.photos import captions


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        payload = json.loads(captions.image_payload(bytes(range(256))))
        assert payload["image"] == list(range(256))
        base_url = self.env.STUB_URL

        upload = await http.request(
            base_url + "/upload", method="POST", headers={"X-Test": "upload"}, body="test"
        )
        assert upload.status == 201
        assert upload.location == "/session"
        assert upload.body == bytes(range(256))

        redirect = await http.request(base_url + "/redirect", headers={})
        assert redirect.status == 302
        assert redirect.location == "/unexpected"

        try:
            await http.request(base_url + "/stall?token=private-marker", headers={}, timeout=1)
        except OSError as exc:
            message = str(exc)
            assert "timeout" in message
            assert "/stall" not in message
            assert "private-marker" not in message
        else:
            raise AssertionError("Expected timeout")

        return Response("passed")
