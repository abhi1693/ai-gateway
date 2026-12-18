import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Profile(Strict):
    auth: Literal["chatgpt", "api"] = "chatgpt"
    api_key_file: str | None = None


class Project(Strict):
    token_file: str
    pin: Name | None = None


class Settings(Strict):
    accounts: dict[Name, Profile] = Field(min_length=1, max_length=64)
    projects: dict[Name, Project] = Field(min_length=1)
    auto_reset: bool = True
    cert: str
    key: str

    @model_validator(mode="after")
    def validate_routes(self):
        if any(p.pin and p.pin not in self.accounts for p in self.projects.values()):
            raise ValueError("Unknown pinned account")
        if any(a.auth == "api" and not a.api_key_file for a in self.accounts.values()):
            raise ValueError("API mode requires a mounted key")
        return self

    @classmethod
    def load(cls, path):
        return cls.model_validate(tomllib.loads(Path(path).read_text()))
