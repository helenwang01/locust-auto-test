# Native protocol migration design

## Goal and scope

Preserve the existing working-tree changes on the new `feature/native-protocol-sdk` branch and migrate the project's active Python protobuf protocol operations to the supplied `easemob_sdk` 5.1.0+py.2.0.1 native protocol interface. Preserve the public behavior used by existing Locust workloads, including login, message delivery, acknowledgements, group and chatroom operations, and receive callbacks.

## Architecture

Use the SDK's public native protocol types and codec functions behind a project-local adapter; retain the project's existing transport and client-facing interfaces unless an existing test demonstrates an unavoidable difference. Identify all active protobuf dependencies and migrate them along with their consumers and tests. Existing generated files and user modifications are preserved unless a targeted change is required. Do not copy or treat the platform-specific binary as portable.

The supplied wheel supports macOS ARM64 and CPython 3.10+ ABI3. Linux Pod execution requires a separately supplied compatible Linux wheel; do not claim Linux support or deploy this macOS binary to Linux. Report unsupported environments clearly.

## Verification

Establish tests against the real native codec for protocol encode/decode and client behaviors, including login, message, sync, acknowledgement and existing edge cases. Compare wire semantics with existing protocol tests where possible. Run focused tests and available broader tests on macOS ARM64; report unavailable network or Linux integration tests explicitly. Do not start pressure workloads or modify remote Pods.
