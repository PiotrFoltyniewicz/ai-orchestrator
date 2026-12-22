import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .budget import Budget


@dataclass(frozen=True)
class GitHubSettings:
    owner: str
    name: str
    bot: str
    authorized_reviewers: tuple[str, ...]
    authentication: str = "env"

    def __post_init__(self):
        if self.authentication != "env":
            raise ValueError("Only env authentication is implemented")
        if not isinstance(self.authorized_reviewers, (tuple, list)) or not self.authorized_reviewers:
            raise ValueError("Configure authorized human reviewers")
        for login in (self.owner, self.bot, *self.authorized_reviewers):
            if not isinstance(login, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*", login):
                raise ValueError("Invalid GitHub username")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", self.name) or self.name in (".", ".."):
            raise ValueError("Invalid repository name")
        reviewers = tuple(name.lower() for name in self.authorized_reviewers)
        if self.bot.lower() in reviewers:
            raise ValueError("The bot cannot be a human reviewer")
        object.__setattr__(self, "authorized_reviewers", reviewers)

    @property
    def repository(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass(frozen=True)
class Agent:
    provider: str
    model: str
    reasoning: str

    def __post_init__(self):
        for value in (self.provider, self.model, self.reasoning):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Provider, model and reasoning are required")


@dataclass(frozen=True)
class Validation:
    generate_tests: bool = False
    run_tests: bool = False
    commands: tuple[tuple[str, ...], ...] = ()

    def __post_init__(self):
        if any(type(flag) is not bool for flag in (self.generate_tests, self.run_tests)):
            raise ValueError("Test flags must be booleans")
        if not isinstance(self.commands, (list, tuple)) or any(
            not isinstance(cmd, (list, tuple)) or not cmd or
            not all(isinstance(s, str) and s for s in cmd) for cmd in self.commands
        ):
            raise ValueError("Validation commands must be argument lists")
        object.__setattr__(self, "commands", tuple(tuple(cmd) for cmd in self.commands))


@dataclass(frozen=True)
class Execution:
    max_parallel_workers: int = 1
    max_review_correction_rounds: int = 3
    task_timeout_minutes: int = 30
    poll_seconds: int = 10

    def __post_init__(self):
        if (any(type(n) is not int or n < 0 for n in vars(self).values())
                or self.max_parallel_workers != 1 or not self.task_timeout_minutes
                or not self.poll_seconds):
            raise ValueError("Invalid sequential execution settings")


@dataclass(frozen=True)
class Config:
    path: Path
    base_branch: str
    github: GitHubSettings
    agents: dict[str, Agent]
    execution: Execution
    validation: Validation
    budget: Budget


def load(path: Path) -> Config:
    return parse(path.read_text(encoding="utf-8"), path)


def parse(text: str, path: Path) -> Config:
    try:
        raw = yaml.safe_load(text)
        return _parse(raw, path)
    except (yaml.YAMLError, KeyError, TypeError, AttributeError):
        # Parser diagnostics may contain snippets from the configuration file.
        raise ValueError("Invalid project YAML. Check examples/project.yaml") from None


def _parse(raw: dict, path: Path) -> Config:
    project = raw.pop("project")
    checkout = (path.parent / project.pop("path")).resolve()
    branch = project.pop("base_branch")
    if (project or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]*", branch)
            or ".." in branch or branch.startswith("ai/issue-")):
        raise ValueError("Invalid project settings or reserved base branch")
    github = GitHubSettings(**raw.pop("github"))
    agents = {name: Agent(**settings) for name, settings in raw.pop("agents").items()}
    if set(agents) != {"architect", "developer", "reviewer"}:
        raise ValueError("Configure architect, developer and reviewer")
    execution = Execution(**raw.pop("execution", {}))
    validation = Validation(**raw.pop("validation", {}))
    limits = raw.pop("budget", {})
    budget = Budget(limits.pop("reserve_percent", 20), limits.pop("safety_buffer_percent", 5))
    if raw or limits or execution.poll_seconds >= budget.max_age:
        raise ValueError("Unknown configuration option or unsafe poll interval")
    return Config(checkout, branch, github, agents, execution, validation, budget)
