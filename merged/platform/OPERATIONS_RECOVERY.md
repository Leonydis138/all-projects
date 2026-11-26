# PostgreSQL backup and recovery runbook

This procedure covers the OMNIS PostgreSQL database selected by `OMNIS_DATABASE_URL`. It does not back up SQLite evidence files, Ollama model weights, host configuration, TLS private keys, or database roles. Keep those assets in their own protected backup and recovery processes.

## Preconditions

- Use PostgreSQL client tools compatible with the server major version: `pg_dump`, `pg_restore`, and `psql`.
- Install [age](https://age-encryption.org/) on the operator workstation.
- Use a dedicated backup identity with read access to every OMNIS schema/table. Do not use the application runtime role if it lacks those privileges.
- Store the age recipient public key separately from the private recovery identity. Keep the private identity offline or in an approved secrets vault.
- For remote PostgreSQL, use a hostname-verified TLS DSN (`sslmode=verify-full`) and configure `PGSSLROOTCERT` with the trusted CA certificate. Do not disable TLS verification.
- Supply DSNs and key paths through a protected environment or secret manager, not shell history, committed files, or CI logs. Keep database passwords in a mode-0600 `PGPASSFILE`; omit passwords from DSNs because command-line arguments may be visible to local process inspection.

The examples use these environment variables:

- `OMNIS_BACKUP_DATABASE_URL`: source database DSN.
- `OMNIS_BACKUP_DIR`: protected destination directory.
- `AGE_RECIPIENT`: age public recipient.
- `AGE_IDENTITY`: path to the recovery identity used to verify and decrypt archives.
- `PGPASSFILE`: path to a mode-0600 libpq password file matching the database host, port, database, and user.

## Create an encrypted backup

Run from a trusted operator workstation:

```sh
set -Eeuo pipefail
umask 077
: "${OMNIS_BACKUP_DATABASE_URL:?set the backup database DSN}"
: "${OMNIS_BACKUP_DIR:?set the protected backup directory}"
: "${AGE_RECIPIENT:?set the age public recipient}"
: "${AGE_IDENTITY:?set the recovery identity path}"
: "${PGPASSFILE:?set the protected libpq password file}"
test -f "$PGPASSFILE"
chmod 600 "$PGPASSFILE"

mkdir -p "$OMNIS_BACKUP_DIR"
chmod 700 "$OMNIS_BACKUP_DIR"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
final="$OMNIS_BACKUP_DIR/omnis-$stamp.dump.age"
temporary="$OMNIS_BACKUP_DIR/.omnis-$stamp.partial.age"
checksum_tmp="$OMNIS_BACKUP_DIR/.omnis-$stamp.sha256.partial"
trap 'rm -f "$temporary" "$checksum_tmp"' EXIT

pg_dump --no-password --format=custom --no-owner --no-acl "$OMNIS_BACKUP_DATABASE_URL" \
  | age --recipient "$AGE_RECIPIENT" --output "$temporary"

# Decrypt only into a pipe; validate the custom archive without writing plaintext to disk.
age --decrypt --identity "$AGE_IDENTITY" "$temporary" | pg_restore --list >/dev/null
printf '%s  %s\n' "$(sha256sum "$temporary" | cut -d ' ' -f1)" "$(basename "$final")" > "$checksum_tmp"
mv "$temporary" "$final"
mv "$checksum_tmp" "$final.sha256"
chmod 600 "$final" "$final.sha256"
printf 'Encrypted backup created: %s\n' "$final"
```

A backup is not considered verified unless the pipeline exits successfully, archive listing succeeds after decryption, and the checksum sidecar is retained. Copy the encrypted archive and checksum to a separate failure domain. Periodically test retrieval from that secondary location.

## Restore into an isolated database

**Never restore over the live production database as a first recovery test.** Create a new, empty PostgreSQL database on an isolated recovery instance. Recreate the required database roles and privileges using the deployment's protected role-management process and the least-privilege grants in [migrations/README.md](./migrations/README.md). PostgreSQL roles and global objects are not included in a normal `pg_dump` archive.

Set:

- `OMNIS_RESTORE_DATABASE_URL`: DSN for the empty recovery database.
- `OMNIS_BACKUP_FILE`: full path to the encrypted archive.
- `AGE_IDENTITY`: the authorized recovery identity.
- `PGPASSFILE`: path to the mode-0600 libpq password file for the restore database.

Then run:

```sh
set -Eeuo pipefail
umask 077
: "${OMNIS_RESTORE_DATABASE_URL:?set the isolated restore database DSN}"
: "${OMNIS_BACKUP_FILE:?set the encrypted backup path}"
: "${AGE_IDENTITY:?set the recovery identity path}"
: "${PGPASSFILE:?set the protected libpq password file}"
test -f "$PGPASSFILE"
chmod 600 "$PGPASSFILE"
test -s "$OMNIS_BACKUP_FILE"
(
  cd "$(dirname "$OMNIS_BACKUP_FILE")"
  sha256sum --check "$(basename "$OMNIS_BACKUP_FILE").sha256"
)
age --decrypt --identity "$AGE_IDENTITY" "$OMNIS_BACKUP_FILE" | pg_restore --list >/dev/null
age --decrypt --identity "$AGE_IDENTITY" "$OMNIS_BACKUP_FILE" \
  | pg_restore --dbname="$OMNIS_RESTORE_DATABASE_URL" --no-owner --no-acl --exit-on-error
```

The restore intentionally omits `--clean` and `--if-exists`: it expects a fresh, empty target and will not issue a blanket drop of existing objects. Do not point this command at a live database. A failed restore should be discarded with its isolated database and repeated against a newly created empty target.

The archive restores schema and data, but not the age identity, TLS keys, PostgreSQL server configuration, external secrets, or global role definitions. Recreate the non-owner runtime role and apply the exact grants in [migrations/README.md](./migrations/README.md). Keep the owner/provisioning DSN separate; it must never become `OMNIS_DATABASE_URL`.

## Verify the recovered platform

Start a recovery instance of OMNIS with `OMNIS_DATABASE_URL` pointing at the restored database and with the original `OMNIS_API_KEY_PEPPER` supplied from the secret manager. Do not expose the recovery instance publicly.

1. Confirm `GET /health` returns HTTP 200. In PostgreSQL mode this also verifies required core/tenant relations, including engineering job and validation storage, and forced tenant-scoped RLS policies. It is not a substitute for full-chain verification.
2. With the legacy global API token, call `GET /v1/evidence/verify` and `GET /v1/audit`; both responses must report a valid chain.
3. For each tenant, use a valid tenant-bound credential and its matching `X-OMNIS-Tenant` UUID to call `GET /v1/tenant/evidence/verify` and `GET /v1/tenant/audit/verify`. Every tenant chain must report valid.
4. Compare tenant counts, active owner counts, credential metadata, usage summaries, and a sample of recent records with the pre-backup operational inventory.
5. Run a controlled authenticated read and write test against a designated recovery tenant, then verify the resulting audit event and evidence chain. Do not reuse a production credential for an uncontrolled write.
6. Record backup timestamp, archive checksum, PostgreSQL version, restore duration, verification outcomes, and any discrepancies in the recovery exercise log.

Example tenant verification requests (substitute values from the secret manager; never paste credentials into logs):

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer $OMNIS_TENANT_TOKEN" \
  -H "X-OMNIS-Tenant: $OMNIS_TENANT_ID" \
  "$OMNIS_RECOVERY_URL/v1/tenant/evidence/verify"

curl --fail --silent --show-error \
  -H "Authorization: Bearer $OMNIS_TENANT_TOKEN" \
  -H "X-OMNIS-Tenant: $OMNIS_TENANT_ID" \
  "$OMNIS_RECOVERY_URL/v1/tenant/audit/verify"
```

## Recovery boundaries

- A successful `pg_restore` proves that PostgreSQL accepted the archive; it does not prove application-level integrity. Run all full-chain verification operations.
- Hash chains detect modifications within retained history, but cannot independently detect deletion of a final suffix without an independently retained checkpoint. Preserve signed/off-host checkpoints if suffix-deletion detection is required.
- The PostgreSQL archive does not contain Ollama model weights. Back up the Ollama model volume separately or document the exact model tag and re-pull it during recovery.
- If the deployment still uses SQLite, back up the SQLite database and its containing volume separately while writes are quiesced. Do not assume this PostgreSQL procedure captures it.
- A recovery exercise is complete only after all global and tenant chain checks pass and the restored service can complete a controlled end-to-end request.

Run an isolated restore exercise before relying on this procedure for production recovery. Record the result and measured recovery-point/recovery-time objectives; this document does not claim that a production restore has already been executed.
