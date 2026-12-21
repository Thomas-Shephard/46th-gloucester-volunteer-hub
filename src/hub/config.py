from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .group import group

LOCAL = "http://localhost:8787"


def binding(request: Request, name: str) -> str:
    return getattr(request.scope["env"], name, "")


class AuthSettings(BaseModel):
    model_config = ConfigDict(from_attributes=True, alias_generator=str.upper)

    google_client_id: str = Field(min_length=1)
    google_client_secret: str = Field(min_length=1, repr=False, exclude=True)
    session_secret: str = Field(min_length=32, repr=False, exclude=True)
    app_origin: str

    @field_validator("app_origin")
    @classmethod
    def validate_origin(cls, origin: str) -> str:
        if origin not in (LOCAL, group.production_origin):
            raise ValueError("Unexpected application origin")
        return origin

    @property
    def callback_url(self) -> str:
        return self.app_origin + "/api/auth/callback"

    @property
    def secure_cookies(self) -> bool:
        return self.app_origin.startswith("https://")


def settings(request: Request) -> AuthSettings:
    try:
        return AuthSettings.model_validate(request.scope["env"])
    except ValidationError:
        raise HTTPException(503, "Sign-in configuration is incomplete.") from None
