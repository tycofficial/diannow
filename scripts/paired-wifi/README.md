# DIANNOW 跨 Wi-Fi 配对

iPad 在 Safari 打开 `https://tycofficial.github.io/diannow/wifi/`，或用相机扫描电脑为自己生成的配对码。双方使用公开 PeerServer 的 TLS WebSocket 交换加密的 WebRTC 连接信息。视频、声音和实际操作走单独的 WebRTC 连接。

电脑端使用当前用户的 DPAPI 保护配对密钥。每个配对请求和应答使用不同方向的 AES-GCM 密钥，验证请求参与者、编号、随机数和有效时间。知道配对码就能使用远程桌面。配对码只在电脑的私有目录和 iPad 标签页中保存。二维码链接中的片段会在网页启动时移除。

电脑端运行 Windows 上的 DIANNOW Python 媒体依赖与 `qrcode`。在当前用户可以访问的私有目录初始化一次，然后在该用户的交互式登录会话里启动监听。监听程序使用已有项目的媒体捕获和输入模块。只有经过配对认证的媒体请求才会打开捕获。

```powershell
python scripts/paired-wifi/host.py --state "<私有配对目录>" --init
python scripts/paired-wifi/host.py --state "<私有配对目录>"
```

第一次连接同时准备 STUN 直连和 TURN 中继。浏览器可以立即尝试直连，电脑也可以在第一次应答里附上已就绪的中继线路。没有可用候选地址时，浏览器会直接切换到中继。电脑通过原有 DIANNOW 服务申请临时 TURN 参数，仅向已配对的设备加密返回。电脑会尝试直连和已运行的本机代理，并在下次申请时优先使用上次成功的路径。iPad 与公共配对服务直接通信。两端 Wi-Fi 及中继节点的位置都会影响时延。

同一标签页会记住最近十分钟成功使用的中继线路。需要中继时默认从 30 fps 起步，直连默认 60 fps。手动选择的帧率优先，设置通过原有的桌面会话发送。

网页构建脚本为 `scripts/paired-wifi/build.py`。它生成仓库根目录和 `docs` 里的独立 `wifi/` 入口。如果本地仓库只有旧版根页面，可以通过 `git fetch origin c56d60e9241a99b474a79d0fd06a5a2d4671acb5` 获取构建使用的 v24 模板。
