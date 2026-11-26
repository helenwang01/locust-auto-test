# Imfusion Protocols

This is a complete snapshot of `easemob-im-fusion/api/proto/*.proto`, including
all nested `.proto` files. `manifest.json` records the upstream service
repository commit, protocol working-tree status, and each source file's SHA-256.
`api/proto/README.md` is copied from upstream. Go files are intentionally excluded.

Do not edit the vendored schemas or generated `_pb2.py` files. Change contracts
in the service repository first, then sync and regenerate here.

## Layout

- `proto/imfusion/api/proto/`: unchanged upstream schema files.
- `pb/imfusion/`: generated gateway, business-body, roaming and internal protocols.
- `pb/imfusion/msgbody/`: generated legacy message bodies with a private
  DescriptorPool and SymbolDatabase. Their `easemob.pb` names overlap with the
  existing IM package, so these classes must not be interchanged with `pb.msync.*`
  messages. Legacy IM modules live under `pb/msync/`; their wire schemas are unchanged.

```python
from pb.msync import msync_pb2
from pb.imfusion import gateway_pb2, call_body_pb2
from pb.imfusion import route_pb2, storage_pb2
from pb.imfusion.msgbody import messagebody_pb2
```

HTTP and WebSocket scenarios share these modules. Import only the modules a
scenario needs. Importing `pb.imfusion` does not eagerly load all protocols.
gRPC stubs and a gRPC runtime dependency are not added by this import.

## Regenerate

Use a separate build environment; `grpcio-tools` is not a load-test dependency:

```bash
python3 -m venv /tmp/imfusion-proto-build
/tmp/imfusion-proto-build/bin/python -m pip install grpcio-tools==1.76.0

# From the locust-auto-test repository root, using the checked-in snapshot:
/tmp/imfusion-proto-build/bin/python scripts/tools/generate_imfusion_pb.py

# To update the complete snapshot from a local service checkout:
/tmp/imfusion-proto-build/bin/python scripts/tools/generate_imfusion_pb.py \
  --sync-from /path/to/easemob-im-fusion
```

The generator keeps source bytes, protobuf packages, field numbers, and virtual
import filenames unchanged. It adjusts only Python module paths, and isolates
the legacy `msgbody` descriptors and message registration. All 14 schemas are
generated, including server-internal schemas; this does not start any service.

To validate the snapshot, imports, both import orders with existing IM, and
gateway/call serialization without contacting a server:

```bash
.venv/bin/python -m pytest tests/test_imfusion_protocols.py -q
```

The snapshot currently contains 14 contracts: `gateway`, `body`, `call_body`,
`roaming`, `route`, `raft`, `storage`, `offline`, `push_event`, and the five
`msgbody` contracts (`jid`, `keyvalue`, `messagebody`, `meta`, `mucbody`).
Both protobuf 6.33.6 and 7.34.1 were checked, including upb and pure-Python
backends. Existing IM modules are grouped in the sibling `pb/msync/` package.
