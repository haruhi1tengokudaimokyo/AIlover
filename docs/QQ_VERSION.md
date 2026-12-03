# AIlover QQ 版

同一个普通 QQ 号可以分别扮演绯华、菖蒲、麦和水无月萤。切换角色用 `/角色 萤` 或 `/role hotaru`。每位用户的私聊、各个群，以及不同角色的对话记录独立保存。QQ 联系人列表中显示的是所登录 QQ 号的资料，角色切换改变 AI 回复和历史。

## 工具与参考项目

| 项目 | 用途 |
| --- | --- |
| [NapCatQQ](https://github.com/NapNeko/NapCatQQ) | 已选用的外部网关。它登录你选定的普通 QQ 号，通过 OneBot 11 接收事件和发送消息。安装对应版本的 QQ 并自行扫码。[NapCat 安装](https://napneko.github.io/guide/install) |
| [OneBot 11](https://github.com/botuniverse/onebot-11) | 采用其正向 WebSocket、事件结构、`get_login_info` 和收发消息接口。[正向 WebSocket](https://github.com/botuniverse/onebot-11/blob/master/communication/ws.md) |
| [NoneBot2 OneBot 适配器](https://github.com/nonebot/adapter-onebot)、[AstrBot](https://github.com/AstrBotDevs/AstrBot) | 调研了通用框架的 QQ 接入和会话设计。AIlover 在已有 Python 环境里直接对接 OneBot。 |
| [腾讯 QQ 机器人](https://bot.q.qq.com/wiki/)、[腾讯 botpy](https://github.com/tencent-connect/botpy) | 若以后要运营一个独立的官方机器人身份，可以走 QQ 开放平台。其 AppID 对应开放平台创建的机器人。 |
| Python、[websockets](https://github.com/python-websockets/websockets)、Django、LangGraph、SQLite | 沿用 AIlover 已装依赖。QQ 进程连接网关，调用原有角色聊天链路，最后发送一条文字。 |

NapCat 是第三方普通 QQ 号网关。登录和会话由 NapCat 与 QQ 客户端管理，使用情况以 QQ 的账号与平台规则为准。AIlover 使用本机 OneBot Token 鉴权，Token 与 QQ 密码及模型 API Key 分开配置。

## Windows 配置

1. 打开 NapCat，用你想作为机器人使用的 QQ 号扫码登录。进入「网络配置」，新建并启用 **WebSocket 服务器**。主机填 `127.0.0.1`，端口用 `3001`，消息上报格式选 `array`，关闭上报自身消息，并设置一个至少 16 位的随机 Token。[NapCat OneBot 服务端配置示例](https://github.com/NapNeko/NapCatQQ/blob/main/packages/napcat-develop/config/onebot11.json)
2. 从 QQ 版工作树根目录复制示例配置。在新文件中填机器人 QQ 号、相同的 OneBot Token 和允许其私聊的好友 QQ 号。

   ```powershell
   New-Item -ItemType Directory -Force runtime/qq-data
   Copy-Item .env.qq.example runtime/qq-data/.env
   ```

3. 用现有虚拟环境校验登录，再启动 QQ 版。当前机器的工作树位于 `D:\AIlover\runtime\qq-version`，下面命令在这个目录执行。已有模型环境文件通过 `--model-env` 读取，其中的四角色模型路由继续生效。可把 `CHARACTER_MODELS_MANIFEST` 或 `STORY_DATA_DIR` 配为相应现有文件的绝对路径。

   ```powershell
   D:\AIlover\.venv\Scripts\python.exe scripts/run_qq_version.py --check
   D:\AIlover\.venv\Scripts\python.exe scripts/run_qq_version.py --model-env D:\AIlover\backend\.env
   ```

   在其他位置使用时，替换为自己的 Python 和环境文件路径；已有依赖清单是 `backend/requirements.txt`。若模型变量已注入环境，可直接运行 `python scripts/run_qq_version.py`。`--check` 只校验网关和实际登录账号。首次正式运行在 QQ 工作树的 `runtime/qq-data/db.sqlite3` 初始化独立数据库。关闭服务用 Ctrl+C。启动命令会阻止同一数据目录同时运行两个 QQ 进程。

4. 用已加入白名单的另一个 QQ 号添加这个机器人号为好友，发 `/帮助`，再发 `/角色 萤` 和一句普通文字。已有私聊和群聊拆开。游戏相关上下文可用已有 `STORY_DATA_DIR`，模型配置也可用通用 `API_KEY`、`API_BASE` 与 `MODEL`。

## 群聊频率

| 配置 | 默认 | 行为 |
| --- | --- | --- |
| `QQ_GROUPS` | 空 | 关闭所有群回复。添加逗号分隔的群号后，只有白名单群中明确 @ 机器人账号的文字触发回复 |
| `QQ_GROUP_INTERVAL` | 60 秒 | 同一群两次发送尝试的最短间隔，10–3600 秒 |
| `QQ_GROUP_PER_HOUR` | 8 | 按滚动一小时统计整个群的发送尝试，1–60 条 |

群内的角色命令和错误提示也计入限频。达到上限、正在回复或收到重复事件时静默跳过，机器人也不会主动发言或自动 @ 群成员。限频计数在网关重连后继续有效，重启 QQ 版进程后重新计数。群内成员各自切换角色，发送的回复全群可见。要在小群里更安静，可填写 `QQ_GROUP_INTERVAL=120` 和 `QQ_GROUP_PER_HOUR=4`。

目前支持一号一实例、白名单好友私聊和群文本。群临时会话、匿名群消息及纯图片或语音不触发。回复走与桌面相同的模型服务，QQ 文本可保存在本机独立数据库。

## 本机验证

```powershell
D:\AIlover\.venv\Scripts\python.exe backend/manage.py test web.test_qq_bridge
```

测试使用本机模拟 OneBot WebSocket 和测试数据库，验证鉴权、账号一致性、群 @、白名单、群级限频、去重、发送确认、角色选择和历史隔离。另以相同的模拟网关完成一次真实模型联调，分别由萤回复私聊、麦回复群聊，两个回复均经网关确认并保存。真实 QQ 登录由账号持有人扫码完成。
