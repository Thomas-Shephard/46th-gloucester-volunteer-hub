import json

from workers import Response, WorkerEntrypoint

from src.hub import captions, http


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        payload = json.loads(captions.image_payload(bytes(range(256))))
        assert payload["image"] == list(range(256))
        base = self.env.STUB_URL

        result = await http.request(base + "/upload", method="POST", headers={"X-Test": "upload"}, body="test")
        assert result.status == 201
        assert result.location == "/session"
        assert result.body == bytes(range(256))

        redirect = await http.request(base + "/redirect", headers={})
        assert redirect.status == 302
        assert redirect.location == "/unexpected"

        try:
            await http.request(base + "/stall?token=private-marker", headers={}, timeout=1)
        except OSError as exc:
            assert "timeout" in str(exc)
            assert "/stall" not in str(exc)
            assert "private-marker" not in str(exc)
            return Response("passed")
        raise AssertionError("Expected timeout")
