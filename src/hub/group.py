from pydantic import BaseModel, Field


class Group(BaseModel):
    name: str = Field(min_length=1)
    domain: str
    volunteers_group: str
    founding_year: int
    album_sections: tuple[str, ...] = Field(min_length=1)

    @property
    def production_origin(self) -> str:
        return f"https://volunteers.{self.domain}"

    @property
    def session_issuer(self) -> str:
        return f"{self.domain}/{self.volunteers_group}"


group = Group(
    name="46th Gloucester",
    domain="46thgloucester.org.uk",
    volunteers_group="volunteers@46thgloucester.org.uk",
    founding_year=1953,
    album_sections=("Squirrels", "Beavers", "Cubs", "Scouts", "Explorers", "Network", "Band", "Volunteers"),
)


PHOTO_UPLOAD_PATH = "/photos/"
LOGIN_PATHS = {PHOTO_UPLOAD_PATH}


def volunteer_links(
    *,
    archive_url: str | None,
    incident_form_url: str | None,
    activity_form_url: str | None,
):
    directory = {
        group.name: [
            ("Scoutworks", "https://my.scoutworks.app/", "scoutworks"),
            ("Upload photos", PHOTO_UPLOAD_PATH, "upload"),
            ("Photo archive", archive_url, "photos"),
        ],
        "Safety and safeguarding": [
            ("Incident form - Group", incident_form_url, "form"),
            (
                "Purple Card - Emergencies",
                "https://www.scouts.org.uk/volunteers/staying-safe-and-safeguarding/safe-scouting-cards/safe-scouting-what-to-do-in-an-emergency/",
                "emergency",
            ),
            (
                "Yellow Card - Safeguarding",
                "https://www.scouts.org.uk/volunteers/staying-safe-and-safeguarding/safe-scouting-cards/safeguarding-code-of-conduct-for-adults-yellow-card/",
                "shield",
            ),
        ],
        "Programme and activities": [
            ("Activity notification form", activity_form_url, "form"),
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
            ("County training bookings", "https://bookwhen.com/gscouts", "calendar"),
        ],
        "Bookings and shops": [
            ("Murray Hall bookings", "https://gloscouts.org.uk/headquarters", "calendar"),
            ("Cranham Scout Centre bookings", "https://scoutcentre.org.uk/bookings/", "calendar"),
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

    visible = {}
    for heading, items in directory.items():
        for label, url, icon in items:
            if url is None:
                continue
            local = url.startswith("/") and not url.startswith(("//", "/\\"))
            if not url.isprintable() or not (local or url.startswith("https://")):
                raise ValueError(f"Invalid link for {label}")
            visible.setdefault(heading, []).append((label, url, icon))
    return visible
