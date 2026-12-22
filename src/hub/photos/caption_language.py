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
)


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


def filename_label(text: str) -> str | None:
    text = text.lower()

    def replace(match):
        word = match[0]
        if word == "kids" and re.search(r"\bgoats?\b", text):
            return word
        return REPLACEMENTS[word]

    text = PATTERN.sub(replace, text)
    text = re.sub(r"\b(?:young|little) young (person|people)\b", r"young \1", text)
    if len(text.split()) > 5:
        text = re.sub(
            r"^(?:a |the )?young (?:people|person) (?!in |on |at |near |beside |with |under |behind |between )",
            "",
            text,
        )
    if len(text.split()) > 5:
        text = re.sub(r"\byoung (people|person)\b", r"\1", text)
    words = re.findall(r"[a-z]+", text)
    if not 2 <= len(words) <= 5 or COUNTS.intersection(words) or any(c.isdigit() for c in text):
        return None
    label = "-".join(words)
    return label if len(label) <= 80 else None
