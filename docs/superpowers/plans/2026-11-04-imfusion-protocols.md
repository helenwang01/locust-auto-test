# Imfusion Protocol Import Implementation Plan

**Goal:** Vendor all 14 protobuf contracts from easemob-im-fusion and provide
Python modules without changing the existing IM load tests.

**Architecture:** Keep upstream files unchanged under
`proto/imfusion/api/proto`, with revision and SHA-256 metadata. Generate Python
modules under `pb/imfusion`, putting the five legacy message-body modules in
`pb/imfusion/msgbody` with a private descriptor pool. Do not import server Go
code, run workloads, change configuration, or move existing IM modules.

**Tech Stack:** Python, protobuf, grpcio-tools 1.76.0, pytest.

## Steps

- [x] Add `tests/test_imfusion_protocols.py`: check the exact 14-file inventory,
  source hashes, generated module coverage, both import orders, serialization,
  and private-pool isolation from existing IM descriptors.
- [x] Run `.venv/bin/python -m pytest tests/test_imfusion_protocols.py -q`;
  confirm failure because the snapshot and generated modules do not exist.
- [x] Import only `*.proto` and the upstream README from the approved directory,
  preserving paths and bytes. Record the service repository commit and hashes.
- [x] Add `scripts/tools/generate_imfusion_pb.py`, with a fixed compiler
  version, explicit import rewriting, repeatable output, and a private pool
  for legacy message-body descriptors. Leave the upstream proto files unchanged.
- [x] Generate all 14 modules and document imports and regeneration in
  `proto/imfusion/README.md`.
- [x] Rerun the new tests, generate twice and compare hashes, and run existing
  offline IM and load-test unit tests. Do not run network/data-seeding tests.
- [x] Inspect `git diff --check` and the changed-file inventory; leave changes
  uncommitted for review.

## Verification

- All 14 source files match the service checkout byte-for-byte.
- Two consecutive regenerations produce the same 14 Python modules.
- Protocol tests: 20 passed, including both import orders under the upb and
  pure-Python protobuf backends, serialization, presence and pickle round trips.
- Offline protocol/IM/runtime/endpoint/seed unit tests: 51 passed with
  `LOCUST_SKIP_MONKEY_PATCH=1`.
- Protocol and existing IM tests also pass with protobuf 6.33.6: 27 passed.
  The project virtual environment's protobuf 7.34.1 was not changed.
- Four existing message-search HTTP test modules could not be collected:
  the default invocation encounters late gevent SSL patching; disabling that
  patch exposes missing `rest.authorization` in the local configuration.
  No credentials/configuration were changed and no live workload was run.
- No tracked files were changed; new Python and documentation files passed
  whitespace checks.
