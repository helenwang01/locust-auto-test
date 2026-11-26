# 图片/音频消息压测设计（方案 1）

日期：2026-11-26

## 目标

单聊 / 群聊 / 聊天室统一支持场景级 `message_type: text | image | audio`：

1. 事先准备一批本地文件（目录扫描）
2. 按 `user_idx` 轮询选文件
3. **每次发送都先 REST 上传再发 IM**
4. 收图后下载缩略图；收音频后立刻下载原文件

## 组件

| 模块 | 职责 |
|------|------|
| `apis/chatfile_api.py` | `/chatfiles` 上传、缩略图下载、音频下载 |
| `utils/media_message.py` | 目录池、轮询选文件、upload-then-send、收包下载 |
| `utils/msync_client.py` | IMAGE/VOICE Content 发送；`on_content_received` |
| 单聊/群/聊天室 locustfile | 读 `message_type` + `media.*`，接线发送与接收 |

## 配置示例

```yaml
message_type: image   # text | image | audio（聊天室另保留 custom）
media:
  image_dir: /path/to/images
  audio_dir: /path/to/audios
```

## 验收

- text 行为不变
- image/audio：每次 send 有 upload + send 指标
- 开启 receive metrics 时：image → `download_thumbnail`，audio → `download_audio`
