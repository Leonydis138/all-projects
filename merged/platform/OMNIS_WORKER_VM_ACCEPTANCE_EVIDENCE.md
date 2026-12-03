# OMNIS worker VM acceptance evidence

The CircleCI worker VM acceptance packet validates the Docker container's
runtime configuration from the preserved `docker inspect` document. The
container is expected to have no host filesystem access.

## Mount policy

The acceptance container may have only the bounded `/tmp` tmpfs declared by
the probe. The evidence validator accepts either an empty Docker
`Mounts` array or a single mount whose type is `tmpfs`, destination is
`/tmp`, and read/write flag is true. It also requires:

- `HostConfig.Binds` to be absent or empty;
- `HostConfig.Mounts` to be absent or empty;
- `HostConfig.Tmpfs` to contain exactly `/tmp`, with the expected
  `rw,noexec,nosuid,size=16m` options.

Host bind mounts, named volumes, additional tmpfs paths, malformed mount
metadata, and missing Docker `Mounts` evidence fail closed. In particular,
a host path mounted into the validation container could expose repository
credentials, runner files, or other host data even when networking and Linux
capabilities are restricted.

## Focused validation

Run the validator regression suite from the repository root:

```bash
PYTHONPATH=merged/platform python -m pytest -q merged/platform/tests/test_omnis_worker_vm_evidence.py
```

The tests use synthetic Docker inspect documents. They verify the acceptance
contract, not a live Docker daemon or deployed CircleCI machine. A passing
unit suite must not be represented as proof that the actual worker VM was
provisioned or that production credentials are inaccessible.
