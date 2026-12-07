from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from livis_armor.contracts.enums import RunStatus
from livis_armor.contracts.errors import ArmorError
from livis_armor.contracts.models import EventEnvelope
from livis_armor.core.application import ArmorApplication, _run_to_dict
from livis_armor.core.rules import RuleEngine
from livis_armor.ledger.sqlite import SQLiteStore
from livis_armor.plugins.runners import RunnerRegistry
from livis_armor.ui.desktop import serve_desktop
from livis_armor.ui.server import serve_ui


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="livis",
        description="Deterministic event-driven Agent Harness",
    )
    parser.add_argument("--data-dir", default=".livis", help="runtime data directory")
    parser.add_argument("--config", default="config/example.json", help="JSON configuration")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="initialize the SQLite event ledger")

    emit = sub.add_parser("emit", help="ingest an event envelope")
    emit.add_argument("event", help="event JSON file, or - for stdin")

    run = sub.add_parser("run", help="create a manual task")
    run.add_argument("text", help="task text")
    run.add_argument("--runner", default="echo")
    run.add_argument("--workspace")
    run.add_argument("--execute", action="store_true", help="also execute one worker cycle")

    once = sub.add_parser("once", help="execute at most one queued task")
    once.add_argument("--owner", default="cli-worker")

    worker = sub.add_parser("worker", help="continuously execute queued tasks")
    worker.add_argument("--owner", default="cli-worker")
    worker.add_argument("--poll-seconds", type=float, default=1.0)

    listing = sub.add_parser("list", help="list runs")
    listing.add_argument("--status", choices=[status.value for status in RunStatus])
    listing.add_argument("--limit", type=int, default=50)

    inspect = sub.add_parser("inspect", help="show a run and its event trace")
    inspect.add_argument("run_id")

    why = sub.add_parser("why", help="explain why and how a run was executed")
    why.add_argument("run_id")

    approve = sub.add_parser("approve", help="resolve an approval and resume its run")
    approve.add_argument("approval_id")
    approve.add_argument("decision", choices=["approved", "rejected"])
    approve.add_argument("--comment")
    approve.add_argument("--effect-hash")

    cancel = sub.add_parser("cancel", help="cancel a non-terminal run")
    cancel.add_argument("run_id")
    cancel.add_argument("--reason", default="requested from CLI")

    replay = sub.add_parser("replay", help="print the append-only event stream")
    replay.add_argument("run_id")

    rules = sub.add_parser("rules", help="inspect rules")
    rules.add_argument("action", choices=["validate", "list"])

    ui = sub.add_parser("ui", help="start the Armor Nexus web console")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=8787)

    desktop = sub.add_parser("desktop", help="start Armor Nexus as a desktop application")
    desktop.add_argument("--port", type=int, default=0)
    desktop.add_argument("--width", type=int, default=1440)
    desktop.add_argument("--height", type=int, default=920)
    return parser


def _load_json(path: str) -> dict[str, Any]:
    if path == "-":
        value = json.load(sys.stdin)
    else:
        with Path(path).open(encoding="utf-8") as handle:
            value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError("JSON root must be an object")
    return value


def _application(args: argparse.Namespace) -> ArmorApplication:
    config_path = Path(args.config)
    config = _load_json(str(config_path)) if config_path.exists() else {"rules": [], "runners": {}}
    app = ArmorApplication(
        SQLiteStore(Path(args.data_dir) / "armor.db"),
        RuleEngine.from_dict(config),
        RunnerRegistry.from_config(config),
    )
    app.initialize()
    return app


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


async def _worker(app: ArmorApplication, owner: str, poll_seconds: float) -> None:
    print(f"worker {owner} online; Ctrl-C to stop")
    while True:
        result = await app.work_once(owner=owner)
        if result:
            _print(asdict(result))
        else:
            await asyncio.sleep(poll_seconds)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        app = _application(args)
        if args.command == "init":
            _print({"status": "initialized", "database": str(Path(args.data_dir) / "armor.db")})
        elif args.command == "emit":
            _print(asdict(app.emit(EventEnvelope.from_dict(_load_json(args.event)))))
        elif args.command == "run":
            result = app.create_manual_run(args.text, runner=args.runner, workspace=args.workspace)
            _print(asdict(result))
            if args.execute:
                work = asyncio.run(app.work_once(owner="cli-run"))
                if work:
                    _print(asdict(work))
        elif args.command == "once":
            result = asyncio.run(app.work_once(owner=args.owner))
            _print(asdict(result) if result else {"status": "idle"})
        elif args.command == "worker":
            try:
                asyncio.run(_worker(app, args.owner, args.poll_seconds))
            except KeyboardInterrupt:
                print("worker stopped")
        elif args.command == "list":
            status = RunStatus(args.status) if args.status else None
            _print(
                [_run_to_dict(run) for run in app.store.list_runs(status=status, limit=args.limit)]
            )
        elif args.command == "inspect":
            _print(app.inspect(args.run_id))
        elif args.command == "why":
            print("\n".join(app.why(args.run_id)))
        elif args.command == "approve":
            run_id = app.approve(
                args.approval_id,
                args.decision,
                comment=args.comment,
                expected_effect_hash=args.effect_hash,
            )
            _print({"runId": run_id, "status": "queued"})
        elif args.command == "cancel":
            app.store.cancel_run(args.run_id, args.reason)
            _print({"runId": args.run_id, "status": "cancelled"})
        elif args.command == "replay":
            _print([asdict(event) for event in app.store.events(args.run_id)])
        elif args.command == "rules":
            _print(
                [
                    {
                        "id": rule.id,
                        "version": rule.version,
                        "enabled": rule.enabled,
                        "runner": rule.dispatch.runner,
                    }
                    for rule in app.rules.rules
                ]
            )
        elif args.command == "ui":
            serve_ui(app, host=args.host, port=args.port)
        elif args.command == "desktop":
            serve_desktop(app, port=args.port, width=args.width, height=args.height)
        return 0
    except (ArmorError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
