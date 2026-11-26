#!/usr/bin/env python3
"""Sync the complete imfusion proto snapshot and generate isolated Python PBs."""

from __future__ import annotations

import argparse
import ast
import hashlib
from importlib import metadata, resources
import json
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "proto" / "imfusion"
OUTPUT = ROOT / "pb" / "imfusion"
COMPILER_VERSION = "1.76.0"


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def read_snapshot(snapshot: Path) -> tuple[dict[str, bytes], dict]:
    manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
    files = {
        path.relative_to(snapshot).as_posix(): path.read_bytes()
        for path in sorted((snapshot / "api" / "proto").rglob("*.proto"))
    }
    if {name: digest(content) for name, content in files.items()} != manifest["files"]:
        raise ValueError("Protocol snapshot differs from manifest.json; sync from upstream again")
    return files, manifest


def read_upstream(source: Path) -> tuple[dict[str, bytes], dict]:
    source = source.resolve()
    proto_dir = source / "api" / "proto"
    if not proto_dir.is_dir():
        raise ValueError("--sync-from must name the easemob-im-fusion repository root")
    files = {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in sorted(proto_dir.rglob("*.proto"))
    }
    if not files:
        raise ValueError(f"No .proto files found under {proto_dir}")
    commit = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
    ).strip()
    status = subprocess.check_output(
        ["git", "-C", str(source), "status", "--porcelain", "--untracked-files=all", "--", "api/proto"],
        text=True,
    ).strip()
    manifest = {
        "repository": "github.com/easemob/easemob-im-fusion",
        "commit": commit,
        "protocol_worktree_modified": bool(status),
        "compiler": f"grpcio-tools=={COMPILER_VERSION}",
        "files": {name: digest(content) for name, content in files.items()},
    }
    return files, manifest


def module_paths(files: dict[str, bytes]) -> dict[str, tuple[str, Path]]:
    result = {}
    for name in files:
        relative = Path(name).relative_to("api/proto")
        legacy = relative.parts[0] == "msgbody"
        # Preserve upstream virtual filenames, including its bare msgbody imports.
        virtual = Path(relative.name) if legacy else Path(name)
        raw_module = ".".join(virtual.with_suffix("").parts) + "_pb2"
        destination = relative.with_name(relative.stem + "_pb2.py")
        module = "pb.imfusion." + ".".join(destination.with_suffix("").parts)
        result[raw_module] = (module, destination)
    return result


class PackageImports(ast.NodeTransformer):
    def __init__(self, modules: dict[str, tuple[str, Path]], legacy: bool):
        self.modules = modules
        self.legacy = legacy

    def visit_Import(self, node):
        statements = []
        for alias in node.names:
            if alias.name not in self.modules:
                statements.append(ast.Import(names=[alias]))
                continue
            module = self.modules[alias.name][0]
            parent, name = module.rsplit(".", 1)
            statements.append(ast.ImportFrom(
                module=parent, names=[ast.alias(name=name, asname=alias.asname)], level=0
            ))
        return statements

    def visit_ImportFrom(self, node):
        modules = [self.modules.get(f"{node.module}.{alias.name}") for alias in node.names]
        if modules and all(modules):
            parents = {module[0].rsplit(".", 1)[0] for module in modules}
            if len(parents) != 1:
                raise ValueError("Generated import spans different protobuf packages")
            node.module = parents.pop()
        return node

    def visit_Constant(self, node):
        if isinstance(node.value, str) and node.value in self.modules:
            node.value = self.modules[node.value][0]
        return node

    def visit_Call(self, node):
        self.generic_visit(node)
        if not self.legacy or not isinstance(node.func, ast.Attribute):
            return node
        if not isinstance(node.func.value, ast.Name):
            return node
        owner, method = node.func.value.id, node.func.attr
        if (owner, method) == ("_descriptor_pool", "Default"):
            return ast.Name(id="_POOL", ctx=ast.Load())
        if (owner, method) == ("_symbol_database", "Default"):
            node.func.attr = "SymbolDatabase"
            node.keywords = [ast.keyword(arg="pool", value=ast.Name(id="_POOL", ctx=ast.Load()))]
        if (owner, method) == ("_builder", "BuildTopDescriptorsAndMessages"):
            node.func = ast.Name(id="_build_messages", ctx=ast.Load())
        return node


def generate(files: dict[str, bytes]) -> dict[Path, bytes]:
    if metadata.version("grpcio-tools") != COMPILER_VERSION:
        raise ValueError(f"Generation requires grpcio-tools=={COMPILER_VERSION}")
    modules = module_paths(files)
    with tempfile.TemporaryDirectory(prefix="imfusion-protoc-") as directory:
        root = Path(directory)
        source, output = root / "source", root / "output"
        output.mkdir()
        for name, content in files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        include = resources.files("grpc_tools").joinpath("_proto")
        inputs = [
            str(Path(name).name) if Path(name).parent.name == "msgbody" else name
            for name in files
        ]
        subprocess.run(
            [
                sys.executable, "-m", "grpc_tools.protoc",
                f"-I{source}", f"-I{source / 'api/proto/msgbody'}", f"-I{include}",
                f"--python_out={output}", *inputs,
            ],
            check=True,
        )
        generated = {}
        for raw_module, (module, destination) in modules.items():
            path = output.joinpath(*raw_module.split(".")).with_suffix(".py")
            tree = ast.parse(path.read_text(encoding="utf-8"))
            legacy = destination.parts[0] == "msgbody"
            tree = PackageImports(modules, legacy).visit(tree)
            if legacy:
                tree.body.insert(0, ast.ImportFrom(
                    module="pb.imfusion.msgbody._runtime",
                    names=[
                        ast.alias(name="POOL", asname="_POOL"),
                        ast.alias(name="build_messages", asname="_build_messages"),
                    ],
                    level=0,
                ))
            ast.fix_missing_locations(tree)
            header = (
                "# Generated by scripts/tools/generate_imfusion_pb.py. DO NOT EDIT.\n"
                f"# Source: {module.removeprefix('pb.imfusion.')} (upstream names preserved in DESCRIPTOR)\n"
            )
            generated[destination] = (header + ast.unparse(tree) + "\n").encode("utf-8")
        return generated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sync-from", type=Path, help="Upstream easemob-im-fusion repository root")
    args = parser.parse_args()
    try:
        files, manifest = read_upstream(args.sync_from) if args.sync_from else read_snapshot(SNAPSHOT)
        generated = generate(files)
    except (ValueError, OSError, metadata.PackageNotFoundError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"imfusion generation failed: {exc}\n")
    # Compile everything before replacing any snapshot or generated file.
    if args.sync_from:
        for existing in (SNAPSHOT / "api/proto").rglob("*.proto"):
            if existing.relative_to(SNAPSHOT).as_posix() not in files:
                existing.unlink()
        for name, content in files.items():
            destination = SNAPSHOT / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        (SNAPSHOT / "api/proto/README.md").write_bytes(
            (args.sync_from / "api/proto/README.md").read_bytes()
        )
        (SNAPSHOT / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    for existing in OUTPUT.rglob("*_pb2.py"):
        if existing.relative_to(OUTPUT) not in generated:
            existing.unlink()
    for name, content in generated.items():
        destination = OUTPUT / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    print(f"Generated {len(generated)} imfusion PB modules from {manifest['commit']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
