# DIANNOW 跨 Wi-Fi 配对

iPad 在 Safari 打开 `https://tycofficial.github.io/diannow/wifi/`，或用相机扫描电脑为自己生成的配对码。双方使用公开 PeerServer 的 TLS WebSocket 交换加密的 WebRTC 连接信息。视频、声音和实际操作走单独的 WebRTC 连接。

电脑端使用当前用户的 DPAPI 保护配对密钥。每个配对请求和应答使用不同方向的 AES-GCM 密钥，验证请求参与者、编号、随机数和有效时间。知道配对码就能使用远程桌面。配对码只在电脑的私有目录和 iPad 标签页中保存。二维码链接中的片段会在网页启动时移除。

电脑端运行 Windows 上的 DIANNOW Python 媒体依赖与 `qrcode`。在当前用户可以访问的私有目录初始化一次，然后在该用户的交互式登录会话里启动监听。监听程序使用已有项目的媒体捕获和输入模块。只有经过配对认证的媒体请求才会打开捕获。

```powershell
python scripts/paired-wifi/host.py --state "<私有配对目录>" --init
python scripts/paired-wifi/host.py --state "<私有配对目录>"
```

第一次尝试使用 STUN 直连。需要中继时，会在电脑上向已有 DIANNOW 主机配置的原服务申请 TURN 参数，仅向已经配对的 iPad 返回加密的临时配置。这个发行版使用项目原有的信令源。电脑端获取该配置会先尝试直连，再尝试已运行的本机代理。iPad 与公共配对服务直接通信。公共服务的网络可达性、两端 Wi-Fi 以及 TURN 线路都会影响时延。

网页构建脚本为 `scripts/paired-wifi/build.py`。它生成仓库根目录和 `docs` 里的独立 `wifi/` 入口，允许原来的发布入口继续提供服务。
