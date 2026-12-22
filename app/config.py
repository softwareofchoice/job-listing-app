"""Loads and checks config.yaml."""

import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

CONFIG_PATH = Path(os.environ.get("CONFIG_PATH", "config/config.yaml"))


class ConfigError(Exception):
    """A problem the user can fix by editing their config or resume."""


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# YAML reads "locations:" with nothing under it as null.
EmptyList = BeforeValidator(lambda value: [] if value is None else value)
Text = Annotated[str, Field(min_length=1)]
TextList = Annotated[list[Text], EmptyList]


class Search(Section):
    titles: Annotated[list[Text], Field(min_length=1)]
    skills: TextList = []
    min_title_match: float = Field(0.75, ge=0, le=1)
    min_skills: int = Field(1, ge=0)
    exclude_titles: TextList = []
    locations: TextList = []
    max_age_days: int | None = Field(None, gt=0)

    @model_validator(mode="after")
    def enough_skills(self):
        if self.min_skills > len(self.skills):
            raise ValueError(f"min_skills is {self.min_skills} but only {len(self.skills)} listed")
        return self


class Board(Section):
    board: str = Field(pattern=r"^[A-Za-z0-9._%-]+$")
    name: str | None = None


def as_board(value):
    return {"board": value} if isinstance(value, str) else value


BoardList = Annotated[list[Annotated[Board, BeforeValidator(as_board)]], EmptyList]


class Boards(Section):
    greenhouse: BoardList = []
    lever: BoardList = []
    ashby: BoardList = []

    @model_validator(mode="after")
    def at_least_one(self):
        if not (self.greenhouse or self.lever or self.ashby):
            raise ValueError("list at least one company board")
        return self


class LLM(Section):
    provider: Literal["anthropic", "ollama"] = "anthropic"
    model: Text = "claude-opus-5-6"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    context_tokens: int = Field(16384, ge=4096)
    max_jobs_per_scan: int = Field(25, ge=0)


class Weights(Section):
    title: float = Field(25, ge=0)
    skills: float = Field(35, ge=0)
    experience: float = Field(25, ge=0)
    preferences: float = Field(15, ge=0)

    @model_validator(mode="after")
    def not_all_zero(self):
        if not sum(self.model_dump().values()):
            raise ValueError("at least one weight must be above 0")
        return self


class Config(Section):
    resume: Text
    years_of_experience: float | None = Field(None, ge=0, le=70)
    search: Search
    preferences: str = ""
    boards: Boards
    llm: LLM = LLM()
    weights: Weights = Weights()


def load_config(path: Path = CONFIG_PATH) -> Config:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(
            f"{path} not found. Copy config/config.example.yaml to config/config.yaml and edit it."
        ) from None
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"Could not read {path}: {error}") from None
    except yaml.YAMLError as error:
        raise ConfigError(f"{path} is not valid YAML: {error}") from None
    try:
        return Config.model_validate(data)
    except ValidationError as error:
        details = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'file'}: {item['msg']}"
            for item in error.errors()
        )
        raise ConfigError(f"{path} has a problem. {details}") from None
