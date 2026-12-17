"""Public settings for one Scout group. Keep credentials and private IDs in Worker secrets."""

import re

NAME = "46th Gloucester Scout Group"
SHORT_NAME = "46th Gloucester"
DOMAIN = "46thgloucester.org.uk"
PRODUCTION = "https://volunteers.46thgloucester.org.uk"
VOLUNTEERS = "volunteers@" + DOMAIN
FOUNDING_YEAR = 1953
ALBUM_SECTIONS = ("Squirrels", "Beavers", "Cubs", "Scouts", "Explorers", "Network", "Band", "Volunteers")

# Each link is (label, destination, icon). Use the signed-in redirects for private links.
LINKS = {
    SHORT_NAME: [
        ("Scoutworks", "https://my.scoutworks.app/", "scoutworks"),
        ("Upload photos", "/photos/", "upload"),
        ("Photo archive", "/api/links/archive", "photos"),
    ],
    "Safety and safeguarding": [
        ("Incident form – Group", "/api/links/incident", "form"),
        (
            "Incident form – HQ",
            "https://www.scouts.org.uk/volunteers/staying-safe-and-safeguarding/incidents-and-illness/hq-safety-incident-reporting-form/",
            "form",
        ),
        (
            "Purple Card – emergencies",
            "https://www.scouts.org.uk/volunteers/staying-safe-and-safeguarding/safe-scouting-cards/safe-scouting-what-to-do-in-an-emergency/",
            "emergency",
        ),
        (
            "Yellow Card – safeguarding",
            "https://www.scouts.org.uk/volunteers/staying-safe-and-safeguarding/safe-scouting-cards/safeguarding-code-of-conduct-for-adults-yellow-card/",
            "shield",
        ),
    ],
    "Programme and activities": [
        ("Activity notification form", "/api/links/activity", "form"),
        (
            "Risk assessments",
            "https://www.scouts.org.uk/volunteers/staying-safe-and-safeguarding/risk-assessments/",
            "risk",
        ),
        (
            "Activity permits",
            "https://www.scouts.org.uk/volunteers/running-your-section/programme-guidance/information-for-volunteers/activity-permit-scheme/",
            "permit",
        ),
        ("Activity ideas", "https://www.scouts.org.uk/activities/", "ideas"),
    ],
    "Training and membership": [
        ("Scouts learning", "https://learn.scouts.org.uk/", "learning"),
        ("Scouts membership", "https://membership.scouts.org.uk/", "membership"),
        ("County training bookings", "https://bookwhen.com/gscouts", "training"),
    ],
    "Bookings and shops": [
        ("Murray Hall bookings", "https://gloscouts.org.uk/headquarters", "calendar"),
        ("Cranham Scout Centre bookings", "https://scoutcentre.org.uk/bookings/", "tent"),
        ("District shop", "https://gloscouts.org.uk/headquarters#:~:text=Scout%20Shop", "shop"),
    ],
    "Websites and contacts": [
        ("Group website", "https://46thgloucesterscoutgroup.org.uk/", "globe"),
        ("District website", "https://gloscouts.org.uk/", "globe"),
        ("County website", "https://gscouts.org.uk/", "globe"),
        ("County contacts", "https://gscouts.org.uk/contacts", "contacts"),
        ("Scouts brand centre", "https://scoutsbrand.org.uk/", "brand"),
    ],
}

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
for links in LINKS.values():
    for label, url, icon in links:
        if not url.startswith("https://") and url not in (
            "/photos/",
            "/api/links/archive",
            "/api/links/incident",
            "/api/links/activity",
        ):
            raise ValueError(f"Use an HTTPS URL or a Hub shortcut for {label}.")
