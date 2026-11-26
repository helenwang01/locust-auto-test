import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "proto" / "imfusion"
TOP_LEVEL = (
    "body",
    "call_body",
    "gateway",
    "offline",
    "push_event",
    "raft",
    "roaming",
    "route",
    "storage",
)
LEGACY = ("jid", "keyvalue", "messagebody", "meta", "mucbody")
PROTO_FILES = {
    *(f"api/proto/{name}.proto" for name in TOP_LEVEL),
    *(f"api/proto/msgbody/{name}.proto" for name in LEGACY),
}
MODULES = (
    *(f"pb.imfusion.{name}_pb2" for name in TOP_LEVEL),
    *(f"pb.imfusion.msgbody.{name}_pb2" for name in LEGACY),
)


def test_snapshot_contains_all_protocols_with_recorded_hashes():
    assert SNAPSHOT.is_dir(), "the imfusion protocol snapshot is missing"
    actual = {path.relative_to(SNAPSHOT).as_posix() for path in SNAPSHOT.rglob("*.proto")}
    assert actual == PROTO_FILES
    manifest = json.loads((SNAPSHOT / "manifest.json").read_text())
    assert manifest["repository"] == "github.com/easemob/easemob-im-fusion"
    assert len(manifest["commit"]) == 40
    assert set(manifest["files"]) == PROTO_FILES
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((SNAPSHOT / name).read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("name", MODULES)
def test_every_protocol_has_an_importable_generated_module(name):
    assert importlib.util.find_spec("pb.imfusion") is not None, "imfusion PB package is missing"
    module = importlib.import_module(name)
    assert module.DESCRIPTOR.name.endswith(".proto")


def test_gateway_and_call_bodies_round_trip():
    assert importlib.util.find_spec("pb.imfusion") is not None, "imfusion PB package is missing"
    from pb.imfusion import call_body_pb2, gateway_pb2

    body = call_body_pb2.CreateCallRequestBody(
        type=call_body_pb2.BODY_TYPE_CREATE_CALL,
        kind=call_body_pb2.CALL_KIND_SINGLE,
        target_user_ids=["callee"],
    )
    request = gateway_pb2.BusinessRequest(
        type=gateway_pb2.MESSAGE_TYPE_BUSINESS_REQUEST,
        body=body.SerializeToString(),
    )
    request.header.request_id = "test-request"
    request.target.type = gateway_pb2.CHANNEL_TYPE_CALL
    decoded = gateway_pb2.BusinessRequest.FromString(request.SerializeToString())
    decoded_body = call_body_pb2.CreateCallRequestBody.FromString(decoded.body)
    assert decoded.header.request_id == "test-request"
    assert list(decoded_body.target_user_ids) == ["callee"]
    assert not decoded_body.HasField("timeout_seconds")
    decoded_body.timeout_seconds = 0
    assert decoded_body.HasField("timeout_seconds")


@pytest.mark.parametrize("im_first", [True, False])
@pytest.mark.parametrize("implementation", ["upb", "python"])
def test_all_protocols_coexist_with_existing_im(im_first, implementation):
    assert importlib.util.find_spec("pb.imfusion") is not None, "imfusion PB package is missing"
    im_modules = ["pb.msync.jid_pb2", "pb.msync.keyvalue_pb2", "pb.msync.messagebody_pb2", "pb.msync.msync_pb2"]
    ordered = im_modules + list(MODULES) if im_first else list(MODULES) + im_modules
    code = f"""
import importlib
import pickle
from google.protobuf import descriptor_pool
for name in {ordered!r}:
    importlib.import_module(name)
from pb.msync import jid_pb2, msync_pb2
from pb.imfusion import gateway_pb2, route_pb2
from pb.imfusion.msgbody import jid_pb2 as fusion_jid, meta_pb2, messagebody_pb2
assert jid_pb2.JID.DESCRIPTOR is not fusion_jid.JID.DESCRIPTOR
assert descriptor_pool.Default().FindMessageTypeByName('easemob.pb.JID') is jid_pb2.JID.DESCRIPTOR
assert descriptor_pool.Default().FindMessageTypeByName('easemob.pb.Meta') is msync_pb2.Meta.DESCRIPTOR
assert meta_pb2.Meta.DESCRIPTOR.fields_by_name['from'].message_type is fusion_jid.JID.DESCRIPTOR
assert route_pb2.DeliverPushRequest.DESCRIPTOR.fields_by_name['message_type'].enum_type is gateway_pb2.MessageType.DESCRIPTOR
message = fusion_jid.JID(name='alice')
assert fusion_jid.JID.FromString(message.SerializeToString()).name == 'alice'
assert pickle.loads(pickle.dumps(message)) == message
content = messagebody_pb2.MessageBody.Content()
assert pickle.loads(pickle.dumps(content)) == content
assert messagebody_pb2._sym_db.GetSymbol('easemob.pb.MessageBody.Content') is type(content)
registered = messagebody_pb2._sym_db.GetMessages([messagebody_pb2.DESCRIPTOR.name])
pending = list(messagebody_pb2.DESCRIPTOR.message_types_by_name.values())
while pending:
    descriptor = pending.pop()
    assert registered[descriptor.full_name].DESCRIPTOR is descriptor
    pending.extend(descriptor.nested_types)
"""
    env = dict(os.environ, PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=implementation)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
