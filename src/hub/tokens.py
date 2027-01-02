from typing import Any


class TokenError(ValueError):
    pass


async def call(operation: str, *args) -> Any:
    from js import Object  # ty: ignore[import-not-found]
    from pyodide.ffi import JsException, to_js
    from workers import import_from_javascript

    module = import_from_javascript("./tokens.mjs")
    try:
        result = await getattr(module, operation)(
            *(to_js(arg, dict_converter=Object.fromEntries) for arg in args)
        )
    except JsException as exc:
        raise TokenError(getattr(exc, "code", "Invalid token")) from None
    return result.to_py() if hasattr(result, "to_py") else result
