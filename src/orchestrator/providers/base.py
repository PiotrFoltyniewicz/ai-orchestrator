from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from orchestrator.budget import Usage
from orchestrator.config import Agent, Validation


class Paused(RuntimeError):
    """The provider or scheduler stopped admission to preserve the reserve."""


@dataclass(frozen=True)
class Request:
    role: str
    agent: Agent
    workspace: Path
    context: dict
    validation: Validation
    timeout_seconds: int
    on_session: Callable[[str], None] | None = None

    @property
    def writable(self) -> bool:
        return self.role == "developer"


@dataclass(frozen=True)
class Result:
    session_id: str
    output: dict


class Provider(Protocol):
    async def usage(self) -> Usage | None: ...

    async def execute(self, request: Request) -> Result:
        """Use a fresh session. On asyncio cancellation interrupt it and await shutdown."""
        ...
