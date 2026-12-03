# CircleCI Git ref validation

The per-attempt trigger accepts only fully qualified `refs/heads/...` and
`refs/tags/...` values from operator-pinned configuration. Before a ref is
included in the CircleCI pipeline-run request or compared with the persisted
dispatch fingerprint, `omnis.circleci_pipeline_trigger._ref` applies Git's
ref-format safety constraints to the suffix.

The parser rejects:

- Empty path components and repeated slashes.
- The special `@` ref, `..`, and the `@{` sequence.
- ASCII control characters, DEL, spaces, and Git-reserved metacharacters.
- Components beginning with a dot or ending with a dot.
- Components ending in `.lock`, case-insensitively.

Valid nested branch names and tags remain supported. These checks validate
syntax only; they do not resolve a ref to an immutable commit. The pipeline
workflow must still verify the source/ref and staged snapshot digests before
executing anything.

Run the focused tests:

```bash
PYTHONPATH=merged/platform python -m pytest -q merged/platform/tests/test_circleci_pipeline_trigger.py
```

Tests use the private ref parser and fake trigger transports. They never
contact CircleCI or create a pipeline.
