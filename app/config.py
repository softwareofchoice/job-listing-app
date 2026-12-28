"""Loads and checks config.yaml."""

import os
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from app.places import country_code

CONFIG_PATH = Path(os.environ.get("CONFIG_PATH", "config/config.yaml"))


class ConfigError(Exception):
    """A problem the user can fix by editing their config or resume."""


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# YAML reads "locations:" with nothing under it as null.
EmptyList = BeforeValidator(lambda value: [] if value is None else value)
Text = Annotated[str, Field(min_length=1)]
TextList = Annotated[list[Text], EmptyList]


def as_country(value: str) -> str:
    code = country_code(value)
    if not code:
        raise ValueError(f"'{value}' is not a country this app knows. Use one such as US or Canada")
    return code


class Search(Section):
    titles: Annotated[list[Text], Field(min_length=1)]
    skills: TextList = []
    min_title_match: float = Field(0.75, ge=0, le=1)
    min_skills: int = Field(1, ge=0)
    exclude_titles: TextList = []
    locations: TextList = []
    remote_in: Annotated[list[Annotated[str, AfterValidator(as_country)]], EmptyList] = []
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


class Companies(Section):
    use_built_in: bool = True
    # When left out, follows use_built_in, so that a config with only its own boards stays so.
    auto_update: bool | None = None
    exclude: TextList = []

    @model_validator(mode="after")
    def default_auto_update(self):
        if self.auto_update is None:
            self.auto_update = self.use_built_in
        return self


def as_time(value):
    """YAML reads an unquoted 18:30 as the number 1110, which is 18 * 60 + 30."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 24 * 60:
        return f"{value // 60:02}:{value % 60:02}"
    return value


TimeOfDay = Annotated[str, Field(pattern=r"^([01]?\d|2[0-3]):[0-5]\d$")]


class DailyScan(Section):
    at: Annotated[
        Annotated[str, Field(pattern=r"^([01]?\d|2[0-3]):[0-5]\d$")] | None,
        BeforeValidator(as_time),
    ] = None
    time_zone: str = "UTC"

    @model_validator(mode="after")
    def known_time_zone(self):
        try:
            ZoneInfo(self.time_zone)
        except (ValueError, OSError, KeyError):
            raise ValueError(
                f"'{self.time_zone}' is not a time zone. Use a name such as America/Chicago"
            ) from None
        return self


class JobsPipe(Section):
    sources: Annotated[list[Literal["greenhouse", "lever", "ashby"]], EmptyList] = ["lever"]
    max_jobs_per_day: int = Field(25, ge=0)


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
    # Optional: without a time, scans only start when asked for.
    # "daily_scan:" with every line commented out is null in YAML.
    daily_scan: Annotated[
        DailyScan, BeforeValidator(lambda value: {} if value is None else value)
    ] = DailyScan()
    preferences: str = ""
    companies: Companies = Companies()
    # "boards:" with every entry commented out is null in YAML.
    boards: Annotated[Boards, BeforeValidator(lambda value: {} if value is None else value)] = (
        Boards()
    )
    jobspipe: JobsPipe = JobsPipe()
    llm: LLM = LLM()
    weights: Weights = Weights()

    @model_validator(mode="before")
    @classmethod
    def ignore_removed_settings(cls, data):
        """Lets a config written for an older version keep working."""
        if isinstance(data, dict):
            return {name: value for name, value in data.items() if name != "discovery"}
        return data

    @model_validator(mode="after")
    def something_to_search(self):
        boards = self.boards
        companies = self.companies
        listed = companies.use_built_in or companies.auto_update
        if not (listed or boards.greenhouse or boards.lever or boards.ashby):
            raise ValueError("list at least one board, or set companies.use_built_in to true")
        return self


class StrictLoader(yaml.SafeLoader):
    """Reports repeated settings. YAML would otherwise keep only the last one, silently."""

    def construct_mapping(self, node, deep=False):
        names = [key.value for key, _ in node.value]
        for name in names:
            if names.count(name) > 1:
                raise yaml.YAMLError(f"'{name}' appears twice in the same section; combine them.")
        return super().construct_mapping(node, deep)


def load_config(path: Path = CONFIG_PATH) -> Config:
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=StrictLoader)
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
