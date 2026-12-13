"""Operator-only command line for the isolated OMNIS validation scheduler.

This command is intentionally not mounted in the general API process. It
requires the scheduler's dedicated database identity, signing keys, and
artifact configuration in its own environment.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Mapping, Sequence, TextIO

from .validation_scheduler_runtime import (
    ValidationSchedulerRuntimeConfigurationError,
    build_validation_scheduler_service_from_env,
)
from .validation_scheduler_service import ValidationSchedulerServiceError

_CIRCLECI_ENABLED = "OMNIS_VALIDATION_SCHEDULER_CIRCLECI_ENABLED"
_SAFE_RESULT_FIELDS = (
    "attempt_id",
    "dispatch_id",
    "state",
    "worker_id",
    "profile_id",
    "artifact_id",
    "base_ref",
    "base_commit_sha",
    "source_tree_sha256",
    "patch_sha256",
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omnis-validation-scheduler",
        description="Operator-only dispatch tool for persisted OMNIS engineering proposals.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="validate scheduler configuration without dispatching")
    dispatch = commands.add_parser("dispatch", help="dispatch a persisted proposed engineering job")
    dispatch.add_argument("--tenant-id", required=True)
    dispatch.add_argument("--principal-id", required=True)
    dispatch.add_argument("--job-id", required=True)
    dispatch.add_argument("--worker-id", required=True)
    dispatch.add_argument("--profile-id", required=True)
    dispatch.add_argument("--lifetime-seconds", type=int, default=300)
    dispatch.add_argument(
        "--confirm-dispatch",
        action="store_true",
        help="required explicit confirmation before creating a validation attempt",
    )
    dispatch.add_argument(
        "--confirm-circleci-free-credits",
        action="store_true",
        help=(
            "required when CircleCI machine execution is enabled; confirm "
            "free-credit eligibility and balance"
        ),
    )
    dispatch.add_argument(
        "--confirm-queue-consumer-available",
        action="store_true",
        help=(
            "required for PostgreSQL queue mode; confirm that the isolated "
            "queue consumer is provisioned, healthy, and reachable"
        ),
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    service_builder=None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    output = stdout or sys.stdout
    errors = stderr or sys.stderr
    args = _parser().parse_args(argv)
    env = os.environ if environ is None else environ

    if args.command == "dispatch":
        if not args.confirm_dispatch:
            print("dispatch requires --confirm-dispatch", file=errors)
            return 2
        circleci_enabled = env.get(_CIRCLECI_ENABLED, "").strip().lower() == "true"
        if circleci_enabled and not args.confirm_circleci_free_credits:
            print(
                "CircleCI machine dispatch requires --confirm-circleci-free-credits "
                "after independently confirming free-credit eligibility and balance",
                file=errors,
            )
            return 2
        if not circleci_enabled and not args.confirm_queue_consumer_available:
            print(
                "PostgreSQL queue dispatch requires --confirm-queue-consumer-available "
                "after independently confirming the isolated queue consumer is healthy",
                file=errors,
            )
            return 2

    builder = service_builder or build_validation_scheduler_service_from_env
    try:
        service = builder(env)
        if service is None:
            print(
                "validation scheduler is disabled; set OMNIS_VALIDATION_SCHEDULER_ENABLED=true "
                "only in the isolated scheduler environment",
                file=errors,
            )
            return 2
        if args.command == "check":
            print(
                json.dumps(
                    {
                        "scheduler_configured": True,
                        "circleci_enabled": (
                            env.get(_CIRCLECI_ENABLED, "").strip().lower() == "true"
                        ),
                    },
                    sort_keys=True,
                ),
                file=output,
            )
            return 0

        result = service.dispatch_job(
            tenant_id=args.tenant_id,
            principal_id=args.principal_id,
            job_id=args.job_id,
            worker_id=args.worker_id,
            profile_id=args.profile_id,
            lifetime_seconds=args.lifetime_seconds,
        )
        safe_result = {
            key: result[key]
            for key in _SAFE_RESULT_FIELDS
            if isinstance(result, dict) and key in result
        }
        print(json.dumps(safe_result, sort_keys=True), file=output)
        return 0
    except (ValidationSchedulerRuntimeConfigurationError, ValidationSchedulerServiceError) as exc:
        print(f"scheduler operation refused: {exc}", file=errors)
        return 3
    except Exception as exc:
        print(f"scheduler operation failed ({type(exc).__name__})", file=errors)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
