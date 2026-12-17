from pydantic import BaseModel, Field


class Group(BaseModel):
    name: str = Field(min_length=1)
    domain: str
    volunteers_group: str
    founding_year: int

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
)
