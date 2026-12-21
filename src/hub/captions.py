import base64
import json
import re

from fastapi import HTTPException

from . import http
from . import upload_index as idx
from .caption_language import GUIDANCE, caption_text
from .config import binding

MODEL = "@cf/meta/llama-3.2-11b-vision-instruct"
COUNTS = {
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "hundred",
    "thousand",
    "single",
    "lone",
    "solo",
    "pair",
    "couple",
    "trio",
    "quartet",
    "dozen",
    "multiple",
    "several",
    "few",
    "many",
    "numerous",
}
PROMPT = (
    "Create a short filename label for this photo. Use 2 to 4 words, 5 only when necessary; no sentence or punctuation. "
    "Describe the visible activity or setting, not people's identities or appearance. "
    "Examples of the required format: exploring woodland plants; playing outdoor games; building stick shelters. "
    + GUIDANCE
    + "Choose words that match THIS image. Short label:"
)


def settings(request):
    return binding(request, "CLOUDFLARE_ACCOUNT_ID"), binding(request, "CLOUDFLARE_AI_TOKEN")


def words(value):
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", value.lower())


async def paused(request, root):
    return await idx.query(
        request, "SELECT 1 FROM indexed_roots WHERE root_id = ? AND captions_paused_until > unixepoch()", root
    )


async def describe(request, root, preview):
    if await paused(request, root):
        return None
    try:
        return await suggest(request, preview)
    except HTTPException as exc:
        if exc.status_code == 429:
            await idx.query(
                request,
                """
                UPDATE indexed_roots SET captions_paused_until = unixepoch('now', 'start of day', '+1 day')
                WHERE root_id = ? RETURNING root_id
            """,
                root,
            )
        return None


def image_payload(raw: bytes) -> str:
    from js import JSON, Array, Object, Uint8Array  # ty: ignore[import-not-found]
    from pyodide.ffi import to_js

    # Keep large pixel arrays out of the Python JSON encoder on Workers.
    payload = {"prompt": PROMPT, "max_tokens": 32, "temperature": 0}
    data = to_js(payload, dict_converter=Object.fromEntries)
    data.image = getattr(Array, "from")(Uint8Array.new(to_js(raw)))
    return JSON.stringify(data)


async def suggest(request, preview):
    account, token = settings(request)
    if not re.fullmatch(r"[a-f0-9]{32}", account) or not token:
        raise HTTPException(503, "Descriptions are unavailable. You can still upload photos.")
    try:
        raw = preview if isinstance(preview, bytes) else base64.b64decode(preview, validate=True)
        if not raw.startswith(b"\xff\xd8\xff") or len(raw) > 150_000:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, "Send a small JPEG preview.")
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{MODEL}"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        response = await http.request(
            url, method="POST", headers=headers, body=image_payload(raw), timeout=20
        )
        data = json.loads(response.body)
        if response.status == 429 and any(str(e.get("code")) == "3036" for e in data.get("errors", [])):
            raise HTTPException(429, "Daily description allowance exhausted.")
        if response.status != 200:
            raise ValueError()
        label = words(caption_text(data["result"]["response"]))
        if (
            not data.get("success")
            or not 2 <= len(label) <= 5
            or len(" ".join(label)) > 80
            or COUNTS.intersection(label)
            or any(character.isdigit() for word in label for character in word)
        ):
            raise ValueError()
        return " ".join(label)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "No description available. You can still upload photos.") from exc
