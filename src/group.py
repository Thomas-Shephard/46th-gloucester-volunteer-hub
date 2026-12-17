"""Public settings for one Scout group. Keep credentials and private IDs in Worker secrets."""

import re

NAME = "46th Gloucester Scout Group"
SHORT_NAME = "46th Gloucester"
DOMAIN = "46thgloucester.org.uk"
PRODUCTION = "https://volunteers.46thgloucester.org.uk"
VOLUNTEERS = "volunteers@" + DOMAIN
FOUNDING_YEAR = 1953
ALBUM_SECTIONS = ("Squirrels", "Beavers", "Cubs", "Scouts", "Explorers", "Network", "Band", "Volunteers")

if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", DOMAIN) or not re.fullmatch(
    r"[^@/\s]+@[^@/\s]+", VOLUNTEERS
):
    raise ValueError("Set DOMAIN and VOLUNTEERS to your Workspace domain and Google Group address.")
if not re.fullmatch(r"https://[a-z0-9-]+(?:\.[a-z0-9-]+)+", PRODUCTION):
    raise ValueError("PRODUCTION must be an HTTPS origin without a path.")
if not 1000 <= FOUNDING_YEAR <= 2100:
    raise ValueError("Set FOUNDING_YEAR to a four-digit year up to 2100.")
if (
    not isinstance(ALBUM_SECTIONS, (tuple, list))
    or not ALBUM_SECTIONS
    or len(set(ALBUM_SECTIONS)) != len(ALBUM_SECTIONS)
    or any(
        not s or s != s.strip(" .") or s == "Whole Group" or " and " in s or re.search(r'[,/\\:*?"<>|]', s)
        for s in ALBUM_SECTIONS
    )
):
    raise ValueError("Give each section a unique folder name. Whole Group is added automatically.")
if len(", ".join(ALBUM_SECTIONS)) + 3 > 120:
    raise ValueError("Combined section names must fit the 120-character album field.")
