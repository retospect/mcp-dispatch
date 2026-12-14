"""Reconcile a release worker's retained inventory with the measured source."""

import argparse
import hashlib
import json
import os
import re
from collections.abc import Mapping
from typing import Any


def _prior(data: Mapping[str, Any], capabilities: list[str]) -> dict[str, Any]:
    """The worker verifies the archive and supplies its pin outside candidate files."""
    raw = os.environ["MCP_DISPATCH_BASELINE"]
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != os.environ["MCP_DISPATCH_BASELINE_SHA256"]
    ):
        raise ValueError("Unverified baseline")
    archive = json.loads(raw)
    if archive["schema"] != 1 or archive["name"] != data["name"]:
        raise ValueError("Mismatched distribution")
    if any(archive[k] != data[k] for k in ("tag", "revision")):
        raise ValueError("Mismatched previous release")
    for field in ("wheel", "inventory"):
        if not re.fullmatch("[0-9a-f]{64}", archive[field]):
            raise ValueError("Invalid archive digest")
    prior = archive["capabilities"]
    if (
        not isinstance(prior, list)
        or not all(isinstance(s, str) and s for s in prior)
        or len(set(prior)) != len(prior)
    ):
        raise ValueError("Malformed capability inventory")
    removed = sorted(set(prior) - set(capabilities))
    dispositions = archive.get("dispositions", {})
    if not all(
        isinstance(dispositions.get(k), str) and dispositions[k].strip()
        for k in removed
    ):
        raise ValueError("Missing removal decision")
    return {
        "tag": archive["tag"],
        "revision": archive["revision"],
        "wheel": archive["wheel"],
        "inventory": archive["inventory"],
        "added": sorted(set(capabilities) - set(prior)),
        "removed": removed,
        "baseline_digest": os.environ["MCP_DISPATCH_BASELINE_SHA256"],
    }


def history(
    args: argparse.Namespace, capabilities: list[str], report: Any, problems: list[str]
) -> dict[str, Any] | None:
    data = (report.evidence or {}).get("release", {})
    if args.mode == "package":
        return dict(data) if data else None
    if args.initial_release:
        if data.get("revision") or report.bump is not None or not data.get("name"):
            problems.append(
                "Use the prior promoted release for an existing distribution."
            )
        return {"initial": True, "added": capabilities}
    try:
        if not report.bump or not data.get("revision") or not report.base:
            raise ValueError("Unresolved comparison inputs")
        if data["version"] == data["tag"].removeprefix("v"):
            problems.append("Apply the required version change before release.")
        return _prior(data, capabilities)
    except (ValueError, TypeError, KeyError, AttributeError):
        problems.append(
            "Supply the worker-verified previous release and capability dispositions."
        )
    return None
