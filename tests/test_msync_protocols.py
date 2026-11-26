import hashlib
import importlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
# Fingerprints captured from the original modules before the package move.
DESCRIPTOR_HASHES = {
    "arguscrashevent_pb2": "a74016a5cb5c3f37414166a3faf440c391fd09715b01ea8697a701cb1e2b4477",
    "argusdata_pb2": "4eca8dbb310d74efb2d34ceb6b0b42bb4f8abe0ae1c25cff03e5f12a77b4ed35",
    "argussdkapi_pb2": "114adcf4079271e3c0222894624ee07a6e9d8177c7668b1d1f7f846bca0d503d",
    "argussdkinit_pb2": "d5d45aba3cd063937afd15f398efd54edec57e6208b26808f449c805590052de",
    "conferencebody_pb2": "edbe31badcc8e92934d364c013de0c796a8d845a355f8f45dbca0bf887d1d647",
    "jid_pb2": "5158a72ae3e54cfd1ae1bc3c70364910311466fd6dbee30a63517411a3c1e660",
    "keyvalue_pb2": "1fea48b47a6c5307a5f8880c375a3a8c46c1592a2e6dcbd99e71bcedfd8aa294",
    "messagebody_pb2": "285f460f4531a5d6f964371a8f8c3985507a377bae955785e19eb58dc7c69f8e",
    "msync_pb2": "3c68f585a329b10fcc5a8172ae38626dced58e80a8a80eda44ac99e99220ae19",
    "mucbody_pb2": "c0341202e7fbff7ffda97b7ffb99034708bdc8260476bf2f87b92659d099b902",
    "rosterbody_pb2": "09c6c34464ae9e14604e265d1ff0c25505e82d7bd6f9ebb72a3fee32d6d3cd76",
    "statisticsbody_pb2": "291663abc62e2f7bc0de0162be25b0a6bcfe870dc678503c2a66b5c5d5a82731",
}


def test_pb_root_contains_protocol_packages_only():
    import pb

    assert not list((ROOT / "pb").glob("*_pb2.py"))
    assert set(pb.__all__) == {"msync", "imfusion"}
    namespace = {}
    exec("from pb import *", namespace)
    assert namespace["msync"].__name__ == "pb.msync"
    assert namespace["imfusion"].__name__ == "pb.imfusion"


@pytest.mark.parametrize("name", DESCRIPTOR_HASHES)
def test_msync_module_retains_its_wire_descriptor(name):
    assert importlib.util.find_spec("pb.msync") is not None, "pb.msync package is missing"
    module = importlib.import_module(f"pb.msync.{name}")
    assert hashlib.sha256(module.DESCRIPTOR.serialized_pb).hexdigest() == DESCRIPTOR_HASHES[name]
    for descriptor in module.DESCRIPTOR.message_types_by_name.values():
        assert getattr(module, descriptor.name).__module__ == module.__name__


@pytest.mark.parametrize("implementation", ["upb", "python"])
def test_msync_modules_round_trip_on_both_backends(implementation):
    assert importlib.util.find_spec("pb.msync") is not None, "pb.msync package is missing"
    code = f"""
import importlib
import pickle
for name in {list(DESCRIPTOR_HASHES)!r}:
    importlib.import_module('pb.msync.' + name)
from pb.msync import jid_pb2, messagebody_pb2, msync_pb2
assert msync_pb2.MSync.DESCRIPTOR.fields_by_name['guid'].message_type is jid_pb2.JID.DESCRIPTOR
packet = msync_pb2.MSync()
packet.command = msync_pb2.MSync.PROVISION
packet.guid.name = 'alice'
assert msync_pb2.MSync.FromString(packet.SerializeToString()).guid.name == 'alice'
assert pickle.loads(pickle.dumps(packet)) == packet
content = messagebody_pb2.MessageBody.Content()
assert pickle.loads(pickle.dumps(content)) == content
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=dict(os.environ, PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=implementation),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_msync_client_remains_importable_in_script_mode(tmp_path):
    assert importlib.util.find_spec("pb.msync") is not None, "pb.msync package is missing"
    result = subprocess.run(
        [sys.executable, str(ROOT / "utils" / "msync_client.py")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
