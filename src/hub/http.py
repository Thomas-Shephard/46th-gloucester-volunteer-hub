from typing import NamedTuple


class HttpResponse(NamedTuple):
    status: int
    body: bytes
    location: str | None = None


async def request(
    url: str,
    *,
    headers: dict[str, str],
    method: str = "GET",
    body: str | None = None,
    timeout: int = 15,
) -> HttpResponse:
    from js import AbortSignal, fetch  # pyright: ignore[reportMissingImports]  # ty: ignore[import-not-found]
    from pyodide.ffi import JsException, to_js

    signal = AbortSignal.timeout(timeout * 1000)
    try:
        response = await fetch(
            url, method=method, headers=to_js(headers), body=body, redirect="manual", signal=signal
        )
        data = bytes((await response.arrayBuffer()).to_py())
        return HttpResponse(response.status, data, response.headers.get("location"))
    except JsException:
        reason = "timeout" if signal.aborted else "fetch failed"
        print("HTTP request failed:", method, reason)
        raise OSError(f"{method} failed: {reason}") from None
