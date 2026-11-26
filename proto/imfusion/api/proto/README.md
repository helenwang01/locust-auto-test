# Protobuf API Contracts

This directory contains the canonical API contracts for all gateway access layers.

## Rule

- HTTP, gRPC, and WebSocket must share protobuf definitions from this directory.
- Gateway definitions use **proto3**; the isolated `call_body.proto` uses **proto2** to retain optional field presence.
- Add or change fields here first, then update transport-specific docs and implementations.
- Avoid creating parallel hand-written schemas for different protocols.

## Files

- `gateway.proto`: shared gateway services plus the canonical request and response messages used by HTTP, gRPC, and WebSocket
- `call_body.proto`: Call client bodies. Both new invitees and existing members receive `InvitedEventBody` (`BODY_TYPE_INVITED = 13`).
- `push_event.proto`: shared server-only `PushEvent` / `PushMessage`, generated in `gen/go/push/v1`, independent of Call client bodies.

## Call invitation and optional Push metadata

InvitedEventBody preserves tags 1–6 (type, call_id, invited_user_ids, inviter_id,
revision, ext), appending kind=7, media_type=8, conversation_id=9, channel_name=10.
The IDs are the deduplicated new invitees; ext comes from the current command.
New invitees and existing members receive the same bytes. BodyType is unchanged;
there is no separate CallInvitationEventBody. SDKs should migrate
from IM NOTIFY to INVITED for incoming invitations.

Call constructs and validates a shared `*pushv1.PushEvent`, passing it alongside
the signal only for new invitees. The capability parameter is optional: nil means
signaling only; non-nil permits but does not require Kafka publication.

The connection layer owns the publication decision and eventual serialization.
It clones before enrichment/asynchronous retention, fills online_resources, and
uses `protojson.MarshalOptions{UseProtoNames: false}`. It does not parse business
ext or import Call's protobuf package. The JSON keys are exactly:
`org`, `app`, `username`, `from`, `pushMessage`, `ext`, `online_resources`;
notification fields are `title`, `content`, `sub_title`.
Do not use `encoding/json` or `UseProtoNames: true` for the generated message.
CREATE uses `bytes push_ext = 11`; INVITE uses `bytes push_ext = 9`.
These bytes contain a UTF-8 JSON object with string values only, for example
`{"order_id":"18446744073709551615","source":"calendar"}`. Empty bytes mean `{}`.
Call rejects invalid JSON, non-object roots, null and non-string values before
business execution. Numeric strings retain their exact values without conversion.
In protobuf JSON representation, bytes are base64-encoded; in binary protobuf,
clients supply the raw UTF-8 JSON bytes. The former Struct payload is not compatible
with the new JSON bytes despite both using length-delimited wire encoding.
Call creates independent Struct string values, then overwrites kind, media_type,
conversation_id and call_id from the
committed snapshot and ext from the current command. kind/media_type use domain
strings (SINGLE/CONFERENCE, VOICE/VIDEO); ext remains a string, not parsed JSON.
The result becomes PushEvent.ext directly, without a push_ext wrapper.
The five server-owned keys always exist, including empty conversation_id/ext.
The request and other recipients must not share mutable values.
The server-only PushEvent.ext remains google.protobuf.Struct; its protocol is unchanged.
Empty online_resources may be omitted. Call supplies nonempty title/content.

No connection-layer implementation, resource lookup, JSON publication path or
Kafka producer is added here. Call can start without this extension. Its invitation delivery boundary records
a failure when unsupported; ordinary signals continue without dropping push metadata.

## Mapping

- gRPC uses the protobuf service and messages directly. This gateway does not use gRPC protocol-level compression.
- HTTP should map protobuf messages with protobuf JSON conventions. HTTP supports protocol-level compression (e.g. gzip/deflate).
- WebSocket should carry protobuf-encoded binary frames using the concrete message bytes directly. WebSocket supports protocol-level compression (e.g. permessage-deflate).
- WebSocket receivers should first decode a frame as `BaseMessage`, inspect `type`, and then decode the same bytes as the concrete message type.

## Code generation (Go)

From the repository root, generate Go and gRPC code:

```bash
# Install plugins once (if not present)
go install google.golang.org/protobuf/cmd/protoc-gen-go@latest
go install google.golang.org/grpc/cmd/protoc-gen-go-grpc@latest

# Generate (requires protoc on PATH)
protoc --go_out=. --go_opt=module=github.com/easemob/easemob-im-fusion \
       --go-grpc_out=. --go-grpc_opt=module=github.com/easemob/easemob-im-fusion \
       api/proto/gateway.proto
```

Output is written to `api/proto/gen/go/gateway/v1/` (`.pb.go` and `_grpc.pb.go`), matching `go_package` in the proto. Or run:

```bash
make proto
```

## Call Resume semantics

The existing `call_body.proto` ResumeCallRequestBody / ResumeCallResponseBody retain their field numbers. With Call connection recovery enabled, Resume explicitly restores an ACCEPTED/RINGING participant on the same authenticated device, binds the new connection, and cancels the recorded grace deadline. Identity is taken from the connection, not extra body fields. Sync/login/Ping are not Resume. A committed timeout cannot be undone; no cross-device takeover is introduced. See [current Call specification](../../docs/call-server-redis-spec.md).

## Conversation session protocol update

The independent conversation plugin uses SessionSyncItem; legacy im5 SessionItem is unchanged. SessionSyncResponse uses is_last_batch=5 and batch_seq=6. session_id is the external peer/group/room identifier; session_record_id is the database row ID; session_type is 0/1/2 (database channel_type 6/7/8). Last message is gateway Meta with MessageBody protobuf bytes. Clients must regenerate from the same gateway.proto version.

HTTP still returns JSON, with SessionSyncItem ProtoJSON field names (UseProtoNames=true): 64-bit integers as strings, payload bytes as Base64, unset optional fields omitted. Query data and WebSocket items share one mapping. See the [conversation contract](../../.agents/spec/conversation-ws.md).

## SessionSyncItem 成功字段清单与补偿

`resolved_fields = 27` 已加入独立 SessionSyncItem 并生成代码；旧 im5 SessionItem 不变。列表使用 proto 原字段名：字段在列表中时覆盖本地值，空/省略则清除；不在列表中保留旧值。deleted=true 优先删除会话。HTTP 与 WebSocket 共用同一列表，JSON仍使用UseProtoNames=true。

例如 `{"resolved_fields":["marks"]}` 表示标记查询成功但列表为空，应清空旧标记；`{"conversation_avatar":"","resolved_fields":["conversation_avatar"]}` 表示清空头像。群资料查询失败时不列相关字段，不用0/false伪造成功。未知清单名由客户端忽略。

HTTP/WS已补全群资料与成员（仅群聊）、marks与seq（三种类型），共用成功清单及局部降级。v3最多携带8条失败ID，溢出改为每请求最多50条稳定ID扫描；后续主动同步可补齐已记录失败，无请求不自动重试。E5/E6按用户要求暂缓，仅记录可能通过消息通知后主动同步，机制待确认；不假定独立源变化或禁言到期必然进入当前增量。外部SDK及完整部署验收仍待联调。
