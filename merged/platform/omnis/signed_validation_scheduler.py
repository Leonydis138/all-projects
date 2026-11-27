"""Scheduler-side signed manifest issuance and durable nonce consumption."""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from uuid import UUID, uuid4

from .validation_protocol import (
    MANIFEST_SCHEMA,
    sign_document,
    validate_manifest,
    verify_manifest,
)


class ValidationDispatchError(ValueError):
    """A validation dispatch cannot be safely authorized or prepared."""


class ValidationDispatchIssuer:
    """Issue one worker-targeted manifest only after durable nonce consumption.

    This is a scheduler/control-plane component. It must not be exposed as an
    API operation that accepts arbitrary profile, repository, or worker values.
    All registries and identities are operator-owned configuration.
    """

    def __init__(
        self,
        *,
        scheduler_private_key: Any,
        nonce_registry: Any,
        allowed_profiles: Mapping[str, Mapping[str, str]],
        allowed_repositories: set[str],
        trusted_worker_ids: Mapping[str, str],
        nonce_principal_id: str,
    ) -> None:
        if not isinstance(allowed_profiles, Mapping) or not allowed_profiles:
            raise ValueError("server-owned validation profiles are required")
        if not isinstance(allowed_repositories, set) or not allowed_repositories:
            raise ValueError("server-owned repository allowlist is required")
        if not isinstance(trusted_worker_ids, Mapping) or not trusted_worker_ids:
            raise ValueError("trusted worker identity registry is required")
        if not isinstance(nonce_principal_id, str) or not nonce_principal_id.strip():
            raise ValueError("scheduler nonce principal is required")
        if not callable(getattr(nonce_registry, "register", None)) or not callable(getattr(nonce_registry, "consumer", None)):
            raise ValueError("durable nonce registry adapter is required")
        self.scheduler_private_key = scheduler_private_key
        self.nonce_registry = nonce_registry
        self.allowed_profiles = allowed_profiles
        self.allowed_repositories = frozenset(allowed_repositories)
        self.trusted_worker_ids = dict(trusted_worker_ids)
        self.nonce_principal_id = nonce_principal_id

    def issue(
        self,
        *,
        tenant_id: str,
        job_id: str,
        worker_id: str,
        repository: str,
        base_commit_sha: str,
        proposal_sha256: str,
        patch_sha256: str,
        source_tree_sha256: str,
        profile_id: str,
        lifetime_seconds: int = 300,
        attempt_id: str | None = None,
    ) -> dict[str, Any]:
        """Register nonce, sign manifest, then consume nonce before returning it."""
        if not isinstance(repository, str) or repository not in self.allowed_repositories:
            raise ValidationDispatchError("repository is not in the scheduler allowlist")
        if not isinstance(worker_id, str) or worker_id not in set(self.trusted_worker_ids.values()):
            raise ValidationDispatchError("worker identity is not registered")
        if isinstance(lifetime_seconds, bool) or not isinstance(lifetime_seconds, int) or not 1 <= lifetime_seconds <= 900:
            raise ValidationDispatchError("manifest lifetime must be between 1 and 900 seconds")
        if not isinstance(profile_id, str):
            raise ValidationDispatchError("execution profile ID is invalid")
        profile = self.allowed_profiles.get(profile_id)
        if not isinstance(profile, Mapping):
            raise ValidationDispatchError("execution profile is not allowlisted")

        issued = datetime.now(timezone.utc)
        expires = issued + timedelta(seconds=lifetime_seconds)
        if attempt_id is None:
            attempt = str(uuid4())
        else:
            if not isinstance(attempt_id, str):
                raise ValidationDispatchError("attempt_id must be a canonical UUID")
            try:
                attempt = str(UUID(attempt_id))
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValidationDispatchError("attempt_id must be a canonical UUID") from exc
            if attempt != attempt_id:
                raise ValidationDispatchError("attempt_id must be a canonical UUID")
        nonce = secrets.token_urlsafe(36)
        audience = worker_id
        manifest_payload = {
            "schema": MANIFEST_SCHEMA,
            "attempt_id": attempt,
            "tenant_id": tenant_id,
            "job_id": job_id,
            "proposal_sha256": proposal_sha256,
            "patch_sha256": patch_sha256,
            "repository": repository,
            "base_commit_sha": base_commit_sha,
            "source_tree_sha256": source_tree_sha256,
            "profile_id": profile_id,
            "profile_version": profile["profile_version"],
            "image_digest": profile["image_digest"],
            "command_sha256": profile["command_sha256"],
            "issued_at": issued.isoformat().replace("+00:00", "Z"),
            "expires_at": expires.isoformat().replace("+00:00", "Z"),
            "audience": audience,
            "nonce": nonce,
        }
        try:
            validate_manifest(manifest_payload)
            signed_manifest = sign_document(
                manifest_payload,
                self.scheduler_private_key,
                purpose="omnis-validation-manifest",
            )
            self.nonce_registry.register(
                tenant_id=tenant_id,
                principal_id=self.nonce_principal_id,
                attempt_id=attempt,
                audience=audience,
                nonce=nonce,
                expires_at=expires,
            )
            verify_manifest(
                signed_manifest,
                self._scheduler_public_keyring(),
                expected_audience=audience,
                allowed_profiles=self.allowed_profiles,
                consume_nonce=self.nonce_registry.consumer(
                    tenant_id=tenant_id,
                    principal_id=self.nonce_principal_id,
                    attempt_id=attempt_id,
                    audience=audience,
                ),
            )
        except Exception as exc:
            raise ValidationDispatchError("unable to register and consume dispatch nonce") from exc
        return signed_manifest

    def _scheduler_public_keyring(self) -> dict[str, bytes]:
        from .validation_protocol import key_id_for_public_key, public_key_bytes
        public_key = public_key_bytes(self.scheduler_private_key)
        return {key_id_for_public_key(public_key): public_key}
