# DIANNOW 跨 Wi-Fi 连接

在 iPad 的 Safari 打开电脑所有者收到的私人链接。Safari 会登记这个浏览器并在 IndexedDB 保存不可导出的设备密钥。以后打开 `https://tycofficial.github.io/diannow/wifi/` 就能连接，包括关闭标签页和重新启动浏览器后。旧版标签页保存的授权也会自动迁移。

私人链接可在七天内登记一台浏览器。链接中的片段只由浏览器读取，页面会立即清除它。电脑为每台设备保存独立授权，Windows 当前用户的 DPAPI 保护本机凭据。兑换过程中断时，同一浏览器可以继续。清除 Safari 网站数据或更换设备后，电脑所有者可以再签发一条私人链接。请在常用 Safari 浏览器中打开。

电脑端在交互式 Windows 登录会话内运行，复用已有的 DIANNOW 捕获和输入模块。已有的旧版配置可直接作为 `--state`。从新目录开始时先用 `--init` 初始化一次。用以下命令签发私人链接并启动服务。

```powershell
python scripts/paired-wifi/host.py --state "<私有目录>" --invite "<私有目录>\ipad-link.txt"
python scripts/paired-wifi/host.py --state "<私有目录>"
```

PeerServer 通过 TLS WebSocket 交换加密的连接信令。视频和操作通过 WebRTC 直连或 TURN 传输。电脑从已配置的原服务获取临时 TURN 参数，并加密发给已授权的浏览器。iPad 可以直接连接公共信令。需要中继时默认 30 fps，手动帧率优先。

使用期间，浏览器和电脑会提前收集下一次连接的网络地址并保留一个备用传输。备用传输只准备网络，不发送第二路屏幕画面。WebRTC 在新入口复用媒体和操作的底层传输。

运行 `python scripts/paired-wifi/build.py` 会生成仓库根目录及 `docs` 的 `wifi/` 入口。只有旧版根页面的检出可以用 `git fetch origin c56d60e9241a99b474a79d0fd06a5a2d4671acb5` 获取 v24 模板。
