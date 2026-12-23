import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .budget import Budget


@dataclass(frozen=True)
class GitHubSettings:
    owner: str
    name: str
    bot: str = ""
    authorized_reviewers: tuple[str, ...] = ()
    authentication: str = "env"
    app_id: int | None = None
    client_id: str | None = None
    private_key_path: str | None = None
    review_policy: str = "listed"
    protection: str = "native"
    decision_makers: tuple[str, ...] = ()
    request_reviews: bool = True
    allow_auto_accept: bool = False
    ready_policy: str = "repository_write"

    def __post_init__(self):
        if type(self.request_reviews) is not bool or type(self.allow_auto_accept) is not bool:
            raise ValueError("Review settings must be booleans")
        if self.allow_auto_accept and self.authentication != "app":
            raise ValueError("Automatic merging requires a GitHub App")
        if self.ready_policy not in ("decision_makers", "repository_write"):
            raise ValueError("Invalid ready label policy")
        if self.protection not in ("native", "application"):
            raise ValueError("Select native or application protection")
        if not isinstance(self.decision_makers, (tuple, list)):
            raise ValueError("Expected a list of product decision makers")
        if self.review_policy not in ("listed", "repository_write"):
            raise ValueError("Invalid human review policy")
        if self.authentication == "app":
            if self.bot:
                raise ValueError("GitHub App identity is discovered automatically")
            if self.app_id is None and not self.client_id:
                raise ValueError("Provide the GitHub App ID or Client ID")
            if self.app_id is not None and (type(self.app_id) is not int or self.app_id <= 0):
                raise ValueError("App ID must be a positive number")
            if self.client_id is not None and not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", self.client_id):
                raise ValueError("Invalid GitHub App Client ID")
            key = self.private_key_path
            if (not isinstance(key, str) or not key.lower().endswith(".pem")
                    or not Path(key).is_absolute() or key.startswith(("//", "\\\\"))
                    or any(c in key for c in ("\r", "\n", "-----BEGIN"))):
                raise ValueError("Select the absolute path of a local .pem file")
        elif self.authentication != "env" or any(
                v is not None for v in (self.app_id, self.client_id, self.private_key_path)):
            raise ValueError("Use app or env authentication with matching settings")
        if not isinstance(self.authorized_reviewers, (tuple, list)) or (
                not self.authorized_reviewers and (self.review_policy == "listed" or self.request_reviews)):
            raise ValueError("Configure authorized human reviewers")
        users = [self.owner, *self.authorized_reviewers, *self.decision_makers]
        if self.authentication == "env":
            users.append(self.bot)
        for login in users:
            if not isinstance(login, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*", login):
                raise ValueError("Invalid GitHub username")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", self.name) or self.name in (".", ".."):
            raise ValueError("Invalid repository name")
        reviewers = tuple(name.lower() for name in self.authorized_reviewers)
        makers = tuple(name.lower() for name in self.decision_makers)
        if self.bot.lower() in (*reviewers, *makers):
            raise ValueError("The bot cannot be a human reviewer")
        object.__setattr__(self, "authorized_reviewers", reviewers)
        object.__setattr__(self, "decision_makers", makers)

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
    max_retries: int = 3

    def __post_init__(self):
        if (any(type(n) is not int or n < 0 for n in vars(self).values())
                or not 1 <= self.max_parallel_workers <= 8 or not self.task_timeout_minutes
                or not self.poll_seconds):
            raise ValueError("Invalid execution settings")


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
    if github.private_key_path:
        key = Path(github.private_key_path).resolve()
        if key.is_relative_to(checkout) or key.is_relative_to(Path.cwd().resolve()):
            raise ValueError("Keep the GitHub App private key outside both repositories")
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
