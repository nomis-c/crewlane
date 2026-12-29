"""Load .crewlane.toml from the repo root, with defaults."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any


def _is_placeholder(value: str) -> bool:
    text = value.strip()
    return not text or (text.startswith("<") and text.endswith(">"))


@dataclass
class Config:
    label: str = "agent-live"
    base: str = "main"
    branch_prefix: str = "agent/"
    gate_level: str = "file"
    require_claim: bool = True
    padding: int = 5
    stale_minutes: int = 20
    sync_interval: int = 60
    board_ttl: int = 10
    max_files: int = 50
    ignore: list[str] = field(default_factory=lambda: ["*.lock", "package-lock.json", "pnpm-lock.yaml"])
    contract: list[str] = field(default_factory=list)
    people: dict[str, str] = field(default_factory=dict)
    owners: dict[str, list[str]] = field(default_factory=dict)

    def role_for_login(self, login: str | None) -> str | None:
        if not login:
            return None
        needle = login.lower()
        for role, value in self.people.items():
            if not _is_placeholder(value) and value.lower() == needle:
                return role
        return None

    def login_for_role(self, role: str) -> str | None:
        value = self.people.get(role, "")
        return None if _is_placeholder(value) else value


def load_config(root: Path) -> Config:
    path = root / ".crewlane.toml"
    data: dict[str, Any] = {}
    if path.is_file():
        with path.open("rb") as fh:
            data = tomllib.load(fh)

    cfg = Config(**{f.name: data[f.name] for f in fields(Config) if f.name in data})
    cfg.people = {role: str(login) for role, login in cfg.people.items()}
    cfg.owners = {
        pattern: [roles] if isinstance(roles, str) else roles for pattern, roles in cfg.owners.items()
    }
    cfg.padding = int(cfg.padding)
    cfg.stale_minutes = int(cfg.stale_minutes)
    cfg.sync_interval = int(cfg.sync_interval)
    cfg.board_ttl = int(cfg.board_ttl)
    cfg.max_files = int(cfg.max_files)
    return cfg
