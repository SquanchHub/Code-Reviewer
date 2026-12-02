from __future__ import annotations

from pydantic import BaseModel, ConfigDict, model_validator
from pydantic_core import PydanticCustomError


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str | None = None
    password: str | None = None
    netid: str | None = None  # dev-only fallback

    @model_validator(mode="after")
    def check_credentials(self) -> LoginRequest:
        has_password_creds = self.username and self.password
        has_netid = self.netid
        if not has_password_creds and not has_netid:
            # A fixed-text custom type, allowlisted in common/exceptions.py, so
            # the message survives redaction while the body (`input`) does not.
            raise PydanticCustomError(
                "credentials_required",
                "Provide username+password or netid (dev only)",
            )
        return self


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class TempTokenResponse(BaseModel):
    temp_token: str
    token_type: str = "bearer"


class RefreshResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
