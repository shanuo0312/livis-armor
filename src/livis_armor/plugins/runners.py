from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from livis_armor.contracts.errors import RunnerProtocolError, RunnerTimeout
from livis_armor.contracts.models import ActionEnvelope, JsonDict, TaskBundle


class AgentRunner(Protocol):
    async def run(self, bundle: TaskBundle) -> ActionEnvelope: ...


@dataclass(frozen=True, slots=True)
class CommandRunner:
    """Language-agnostic runner using one JSON task on stdin and one JSON result on stdout."""

    command: tuple[str, ...]
    environment: JsonDict | None = None

    async def run(self, bundle: TaskBundle) -> ActionEnvelope:
        if not self.command:
            raise RunnerProtocolError("runner command is empty")
        env = os.environ.copy()
        if self.environment:
            env.update({str(key): str(value) for key, value in self.environment.items()})
        cwd = bundle.workspace
        if cwd:
            path = Path(cwd)
            if not path.exists() or not path.is_dir():
                raise RunnerProtocolError(f"workspace does not exist: {cwd}")
        process = await asyncio.create_subprocess_exec(
            *self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
        )
        input_bytes = (json.dumps(bundle.to_dict(), ensure_ascii=False) + "\n").encode()
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(input=input_bytes),
                timeout=bundle.plan.dispatch.timeout_seconds,
            )
        except TimeoutError as exc:
            process.kill()
            await process.wait()
            raise RunnerTimeout(
                f"runner timed out after {bundle.plan.dispatch.timeout_seconds}s"
            ) from exc
        if process.returncode != 0:
            diagnostic = stderr.decode(errors="replace").strip()[-2000:]
            raise RunnerProtocolError(
                f"runner exited with {process.returncode}: {diagnostic or 'no stderr'}"
            )
        payload = _last_json_object(stdout.decode(errors="replace"))
        envelope = ActionEnvelope.from_dict(payload)
        if envelope.run_id != bundle.run_id:
            raise RunnerProtocolError(
                f"runner returned runId {envelope.run_id}, expected {bundle.run_id}"
            )
        return envelope


class RunnerRegistry:
    def __init__(self, runners: dict[str, AgentRunner] | None = None) -> None:
        self._runners = dict(runners or {})

    def register(self, name: str, runner: AgentRunner) -> None:
        if name in self._runners:
            raise ValueError(f"runner already registered: {name}")
        self._runners[name] = runner

    def get(self, name: str) -> AgentRunner:
        try:
            return self._runners[name]
        except KeyError as exc:
            raise RunnerProtocolError(f"runner is not registered: {name}") from exc

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._runners))

    @classmethod
    def from_config(cls, data: JsonDict) -> RunnerRegistry:
        registry = cls()
        runners = data.get("runners", {})
        if not isinstance(runners, dict):
            raise RunnerProtocolError("runners config must be an object")
        for name, config in runners.items():
            if not isinstance(config, dict):
                raise RunnerProtocolError(f"runner config must be an object: {name}")
            kind = config.get("kind", "command")
            if kind != "command":
                raise RunnerProtocolError(f"unsupported runner kind: {kind}")
            command = config.get("command")
            if not isinstance(command, list) or not all(isinstance(item, str) for item in command):
                raise RunnerProtocolError(f"runner command must be an array of strings: {name}")
            registry.register(
                str(name),
                CommandRunner(tuple(command), environment=config.get("environment")),
            )
        return registry


def _last_json_object(output: str) -> JsonDict:
    for line in reversed(output.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise RunnerProtocolError("runner did not emit a JSON object on stdout")
