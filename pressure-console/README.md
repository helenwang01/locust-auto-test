# Pressure Console

独立的本地压测启动页面，只负责调用现有脚本，不承载压测逻辑。

启动：

```bash
python3 pressure-console/server.py
```

打开：

```text
http://127.0.0.1:8765
```

支持场景：

- 聊天室：`scripts/chatroom/start_chatroom_updated_pressure.sh`
- 单聊：`scripts/singlechat/start_singlechat_updated_pressure.sh`

停止按钮调用对应 stop 脚本。
