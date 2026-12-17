from typing import Annotated, Literal

from pydantic import BaseModel, Field


Shortcut = Literal["/photos/", "/api/links/archive", "/api/links/incident", "/api/links/activity"]
Link = tuple[str, Annotated[str, Field(pattern=r"^https://")] | Shortcut, str]


class Group(BaseModel):
    name: str = Field(min_length=1)
    domain: str
    volunteers_group: str
    founding_year: int
    album_sections: tuple[str, ...] = Field(min_length=1)
    links: dict[str, list[Link]]

    @property
    def production_origin(self) -> str:
        return f"https://volunteers.{self.domain}"

    @property
    def session_issuer(self) -> str:
        return f"{self.domain}/{self.volunteers_group}"


NAME = "46th Gloucester"
group = Group(
    name=NAME,
    domain="46thgloucester.org.uk",
    volunteers_group="volunteers@46thgloucester.org.uk",
    founding_year=1953,
    album_sections=("Squirrels", "Beavers", "Cubs", "Scouts", "Explorers", "Network", "Band", "Volunteers"),
    # Each link is (label, destination, icon). Use signed-in redirects for private links.
    links={
        NAME: [
            ("Scoutworks", "https://my.scoutworks.app/", "scoutworks"),
            ("Upload photos", "/photos/", "upload"),
            ("Photo archive", "/api/links/archive", "photos"),
        ],
        "Safety and safeguarding": [
            ("Incident form - Group", "/api/links/incident", "form"),
            (
                "Incident form - HQ",
                "https://www.scouts.org.uk/volunteers/staying-safe-and-safeguarding/incidents-and-illness/hq-safety-incident-reporting-form/",
                "form",
            ),
            (
                "Purple Card - emergencies",
                "https://www.scouts.org.uk/volunteers/staying-safe-and-safeguarding/safe-scouting-cards/safe-scouting-what-to-do-in-an-emergency/",
                "emergency",
            ),
            (
                "Yellow Card - safeguarding",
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
    },
)
