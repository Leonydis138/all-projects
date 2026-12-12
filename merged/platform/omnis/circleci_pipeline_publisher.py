"""Publisher that makes a persisted OMNIS attempt a single CircleCI pipeline.

The generic dispatch ledger remains authoritative for attempt lifecycle. This
publisher marks the attempt published before the external trigger so an early
CircleCI job cannot race the OIDC authorizer while the parent is still prepared.
It deliberately does not also publish to the generic PostgreSQL queue.
"""
from __future__ import annotations

import re
from typing import Any, Mapping
from uuid import UUID

from .circleci_pipeline_trigger import CircleCIPipelineTrigger, CircleCIPipelineTriggerError
from .validation_dispatch_publisher import (
    ValidationDispatchPublishError,
    ValidationDispatchPublisher,
)


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class CircleCIPipelineDispatchPublisher:
    """Use the generic ledger plus the CircleCI-specific one-shot trigger."""

    def __init__(
        self,
        *,
        ledger: Any,
        circleci_ledger: Any,
        trigger: CircleCIPipelineTrigger,
    ) -> None:
        for method in ("begin_publish", "mark_published", "abandon"):
            if not callable(getattr(ledger, method, None)):
                raise ValueError(f"validation dispatch ledger must provide {method}")
        if not callable(getattr(circleci_ledger, "prepare", None)):
            raise ValueError("CircleCI dispatch ledger must provide prepare")
        if not isinstance(trigger, CircleCIPipelineTrigger) or trigger.ledger is not circleci_ledger:
            raise ValueError("CircleCI trigger must use the supplied CircleCI dispatch ledger")
        self.ledger = ledger
        self.circleci_ledger = circleci_ledger
        self.trigger = trigger

    @staticmethod
    def _uuid(value: Any, field: str) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError(f"{field} must be a canonical UUID") from exc
        if normalized != value:
            raise ValueError(f"{field} must be a canonical UUID")
        return normalized

    @staticmethod
    def _abandon(ledger: Any, *, tenant: str, principal: str, attempt: str, code: str) -> None:
        ledger.abandon(
            tenant_id=tenant,
            principal_id=principal,
            attempt_id=attempt,
            failure_code=code,
        )

    def publish_prepared(
        self, *, tenant_id: str, principal_id: str, dispatch: Mapping[str, Any]
    ) -> dict[str, str]:
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        message = ValidationDispatchPublisher._message(dispatch)
        attempt = message["attempt_id"]
        if message["tenant_id"] != tenant:
            raise ValueError("dispatch tenant does not match scheduler scope")

        snapshot = dispatch.get("source_tree_sha256")
        patch = dispatch.get("patch_sha256")
        if not isinstance(snapshot, str) or not _SHA256.fullmatch(snapshot):
            raise ValueError("prepared dispatch source_tree_sha256 is invalid")
        if not isinstance(patch, str) or not _SHA256.fullmatch(patch):
            raise ValueError("prepared dispatch patch_sha256 is invalid")

        # The CircleCI mapping is persisted before the generic parent becomes
        # published. No external request is made until both records are durable.
        try:
            self.circleci_ledger.prepare(
                tenant_id=tenant,
                principal_id=principal,
                attempt_id=attempt,
                project_id=self.trigger.project_id,
                project_slug=self.trigger.project_slug,
                pipeline_definition_id=self.trigger.pipeline_definition_id,
                checkout_source=self.trigger.checkout_source,
                checkout_ref=self.trigger.checkout_ref,
                config_source=self.trigger.config_source,
                config_ref=self.trigger.config_ref,
                snapshot_sha256=snapshot,
                patch_sha256=patch,
            )
        except Exception as exc:
            try:
                self._abandon(
                    self.ledger, tenant=tenant, principal=principal,
                    attempt=attempt, code="circleci_dispatch_prepare_failed",
                )
            except Exception as abandon_exc:
                raise ValidationDispatchPublishError(
                    "CircleCI dispatch preparation failed and parent abandonment could not be confirmed",
                    attempt_id=attempt, outcome_uncertain=True,
                ) from abandon_exc
            raise ValidationDispatchPublishError(
                "CircleCI dispatch preparation failed; parent attempt was abandoned",
                attempt_id=attempt, outcome_uncertain=False,
            ) from exc

        try:
            publishing = self.ledger.begin_publish(
                tenant_id=tenant, principal_id=principal, attempt_id=attempt
            )
            if (
                not isinstance(publishing, Mapping)
                or publishing.get("state") != "publishing"
                or str(publishing.get("tenant_id")) != tenant
                or str(publishing.get("job_id")) != message["job_id"]
                or str(publishing.get("attempt_id")) != attempt
                or publishing.get("worker_id") != message["worker_id"]
                or str(publishing.get("manifest_sha256", "")).strip() != message["manifest_sha256"]
            ):
                raise ValueError("persisted parent dispatch identity mismatch")

            # A stable correlation ID is stored in the legacy broker_message_id
            # column. The authoritative CircleCI pipeline UUID is stored in the
            # CircleCI-specific dispatch ledger.
            correlation_id = "circleci-attempt:" + attempt
            published = self.ledger.mark_published(
                tenant_id=tenant,
                principal_id=principal,
                attempt_id=attempt,
                broker_message_id=correlation_id,
            )
            if (
                not isinstance(published, Mapping)
                or published.get("state") != "published"
                or str(published.get("tenant_id")) != tenant
                or str(published.get("attempt_id")) != attempt
            ):
                raise ValueError("persisted parent publication was not confirmed")
        except Exception as exc:
            try:
                self._abandon(
                    self.ledger, tenant=tenant, principal=principal,
                    attempt=attempt, code="circleci_parent_publish_failed",
                )
            except Exception as abandon_exc:
                raise ValidationDispatchPublishError(
                    "parent publication failed and abandonment could not be confirmed",
                    attempt_id=attempt, outcome_uncertain=True,
                ) from abandon_exc
            raise ValidationDispatchPublishError(
                "parent publication failed; CircleCI was not triggered and the attempt was abandoned",
                attempt_id=attempt, outcome_uncertain=False,
            ) from exc

        try:
            triggered = self.trigger.trigger_prepared(
                tenant_id=tenant, principal_id=principal, attempt_id=attempt
            )
        except CircleCIPipelineTriggerError as exc:
            try:
                self._abandon(
                    self.ledger, tenant=tenant, principal=principal,
                    attempt=attempt,
                    code=("circleci_trigger_outcome_unknown" if exc.outcome_uncertain
                          else "circleci_trigger_rejected"),
                )
            except Exception as abandon_exc:
                raise ValidationDispatchPublishError(
                    "CircleCI trigger failed and parent abandonment could not be confirmed; operator reconciliation required",
                    attempt_id=attempt, outcome_uncertain=True,
                ) from abandon_exc
            raise ValidationDispatchPublishError(
                "CircleCI trigger failed; parent attempt was abandoned and must not be reused",
                attempt_id=attempt, outcome_uncertain=exc.outcome_uncertain,
            ) from exc
        except Exception as exc:
            try:
                self._abandon(
                    self.ledger, tenant=tenant, principal=principal,
                    attempt=attempt, code="circleci_trigger_internal_failure",
                )
            except Exception as abandon_exc:
                raise ValidationDispatchPublishError(
                    "CircleCI trigger failed and parent abandonment could not be confirmed",
                    attempt_id=attempt, outcome_uncertain=True,
                ) from abandon_exc
            raise ValidationDispatchPublishError(
                "CircleCI trigger failed; parent attempt was abandoned",
                attempt_id=attempt, outcome_uncertain=True,
            ) from exc

        pipeline_id = triggered.get("pipeline_id")
        if not isinstance(pipeline_id, str):
            raise ValidationDispatchPublishError(
                "CircleCI trigger did not return a persisted pipeline identity",
                attempt_id=attempt, outcome_uncertain=True,
            )
        return {
            **message,
            "broker_message_id": "circleci-attempt:" + attempt,
            "circleci_pipeline_id": pipeline_id,
            "state": "published",
        }
