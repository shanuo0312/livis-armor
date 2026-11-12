#!/usr/bin/env python3
"""Reference runner: one TaskBundle JSON in, one ActionEnvelope JSON out."""

from __future__ import annotations

import json
import sys


def main() -> None:
    task = json.loads(sys.stdin.readline())
    run_id = task["runId"]
    text = str(task["event"].get("data", {}).get("text", ""))
    resume = task.get("resume") or {}
    decision = (resume.get("decision") or {}).get("decision")

    if decision == "approved":
        result = {
            "protocolVersion": "armor.runner/v1",
            "runId": run_id,
            "status": "completed",
            "summary": "Approved diagnostic completed successfully.",
            "actions": [],
            "artifacts": [],
            "usage": {"runner": "echo", "mode": "resume"},
        }
    elif decision == "rejected":
        result = {
            "protocolVersion": "armor.runner/v1",
            "runId": run_id,
            "status": "cancelled",
            "summary": "Operation was rejected by the operator.",
            "actions": [],
            "artifacts": [],
            "usage": {"runner": "echo", "mode": "resume"},
        }
    elif "approval" in text.lower() or "审批" in text:
        result = {
            "protocolVersion": "armor.runner/v1",
            "runId": run_id,
            "status": "waiting_approval",
            "summary": "Diagnostic is ready and waiting for authorization.",
            "actions": [
                {
                    "type": "request_approval",
                    "key": "diagnostic.publish",
                    "title": "授权发布诊断结果",
                    "text": "Runner 已完成只读扫描，是否允许写入最终报告？",
                    "options": ["approved", "rejected"],
                    "effect": {
                        "kind": "report.publish",
                        "risk": "idempotent_write",
                        "idempotencyKey": f"{run_id}:publish",
                        "payload": {"target": "local-ledger"},
                    },
                }
            ],
            "artifacts": [],
            "usage": {"runner": "echo", "mode": "approval-demo"},
        }
    else:
        result = {
            "protocolVersion": "armor.runner/v1",
            "runId": run_id,
            "status": "completed",
            "summary": f"Echo runner completed: {text or 'empty task'}",
            "actions": [],
            "artifacts": [],
            "usage": {"runner": "echo", "mode": "direct"},
        }
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
