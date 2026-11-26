# MSync Package Migration

**Goal:** Move the 12 existing generated IM modules into `pb/msync`, alongside
`pb/imfusion`, and update all repository consumers without changing wire schemas.

**Architecture:** Keep generated sibling imports relative. Change only Python
module names passed to the protobuf builder, preserving serialized descriptors.
The root `pb` package exports protocol families, not legacy module aliases.

**Tech Stack:** Python, protobuf, pytest.

- [x] Add `tests/test_msync_protocols.py` for the exact module inventory, original
  descriptor hashes, class module paths, both protobuf backends and script mode.
- [x] Run `.venv/bin/python -m pytest tests/test_msync_protocols.py -q` and confirm
  the missing `pb.msync` package fails the migration assertions.
- [x] Move the 12 generated files and existing module exports into `pb/msync`.
  Set builder module names to `pb.msync.<name>_pb2`; do not change descriptor bytes.
- [x] Update both import branches in `utils/msync_client.py`,
  `tests/test_login_cycle_tokens.py`, `tests/test_msync_ql_metrics.py`, and
  `tests/test_imfusion_protocols.py`.
- [x] Update the root README and imfusion documentation to show the new layout.
- [x] Run migration, imfusion coexistence, existing IM and offline utility tests;
  inspect stale imports, whitespace and the final changed-file inventory.
- [x] Leave changes uncommitted and do not run a live pressure test.

## Verification

- Before migration, the 16 new tests failed on the missing package/root layout.
- Migration, imfusion coexistence, token login and queue-metric tests: 43 passed
  with the project runtime and 43 passed with protobuf 6.33.6.
- Expanded offline regression: 67 passed with `LOCUST_SKIP_MONKEY_PATCH=1`.
- Both upb and pure-Python backends cover imports, wire serialization and pickle
  round trips. Script-mode import from a different working directory also passes.
- All 12 descriptor hashes match the pre-move fingerprints. Comparing each
  moved file with its Git HEAD original confirms the builder's Python module
  string is the only changed line.
- Repository scan found no remaining imports or file paths using root-level
  legacy PB modules. No live service, credentials or runtime config was changed.
