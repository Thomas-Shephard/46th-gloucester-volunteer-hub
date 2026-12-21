import re

GUIDANCE = (
    "Use British English (football, colour, grey, trousers). "
    "Describe the visible action or setting, rather than naming an occasion. "
    "Prioritise activities over clothing colours. Identify uniforms only from clear visual evidence. "
    "Prefer activity-only labels; when needed, use young people or young person, not children or child. "
    "Avoid gender guesses. Omit counts, emotions, names and guessed places. "
    "When uncertain, choose a broader visible description. "
)

REPLACEMENTS = {
    "soccer": "football",
    "gray": "grey",
    "grays": "greys",
    "color": "colour",
    "colors": "colours",
    "colored": "coloured",
    "colorful": "colourful",
    "center": "centre",
    "centers": "centres",
    "favorite": "favourite",
    "sneakers": "trainers",
    "sneaker": "trainer",
    "flashlight": "torch",
    "flashlights": "torches",
    "sidewalk": "pavement",
    "sidewalks": "pavements",
    "airplane": "aeroplane",
    "fire truck": "fire engine",
    "fire trucks": "fire engines",
    "children": "young people",
    "child": "young person",
    "boys and girls": "young people",
    "girls and boys": "young people",
    "boy and girl": "young people",
    "girl and boy": "young people",
    "boys": "young people",
    "girls": "young people",
    "boy": "young person",
    "girl": "young person",
    "kids": "young people",
    "tire": "tyre",
    "tires": "tyres",
    "locker room": "changing room",
    "locker rooms": "changing rooms",
    "fireman": "firefighter",
    "policeman": "police officer",
}
PATTERN = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in sorted(REPLACEMENTS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


def british_english(text):
    def replace(match):
        old = match[0]
        new = REPLACEMENTS[old.lower()]
        if old.lower() == "kids" and re.search(r"\bgoats?\b", text, re.IGNORECASE):
            return old
        return new.upper() if old.isupper() else new.capitalize() if old[0].isupper() else new

    return re.sub(
        r"\b(?:young|little) young (person|people)\b",
        r"young \1",
        PATTERN.sub(replace, text),
        flags=re.IGNORECASE,
    )


def caption_text(text):
    text = british_english(text)
    if len(text.split()) > 5:
        if re.match(
            r"^(?:a |the )?young (?:people|person) (?:in|on|at|near|beside|with|under|behind|between)\b",
            text,
            re.IGNORECASE,
        ):
            text = re.sub(r"\byoung (people|person)\b", r"\1", text, flags=re.IGNORECASE)
        else:
            text = re.sub(r"^(?:a |the )?young (?:people|person)\s+", "", text, flags=re.IGNORECASE)
    if len(text.split()) > 5:
        text = re.sub(r"\byoung (people|person)\b", r"\1", text, flags=re.IGNORECASE)
    return text
