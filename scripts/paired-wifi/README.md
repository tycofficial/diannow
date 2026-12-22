# DIANNOW 远程桌面与手机触控板

打开 `https://tycofficial.github.io/diannow/`。手机首次默认进入触控板，iPad 和电脑默认进入桌面。两种模式在同一个网址切换，浏览器会记住上次的选择。已授权的设备打开首页就会连接。旧版保存的浏览器授权会自动迁移。

配置连接密码后，新浏览器首次打开首页时输入一次密码，Windows 验证成功后即可连接。浏览器用 PBKDF2-SHA-256 和一次性挑战计算证明，主机以当前 Windows 用户的 DPAPI 保护加盐验证值。之后浏览器使用保存在此设备上的不可导出密钥。清除网页数据后，从同一首页重新输入密码即可。未配置密码的安装沿用原有的设备申请流程。

Windows 电脑端运行在所有者的交互式登录会话中。为每台主机使用该用户的私有状态目录。部署到另一台电脑时，先初始化，然后将 `--directory` 输出的公开主机地址和公钥保存为 `wifi/host-directory.json` 重新构建。Windows 用户的 DPAPI 保护本机凭据。

```powershell
python scripts/paired-wifi/host.py --state "<私有目录>" --init
python scripts/paired-wifi/host.py --state "<私有目录>" --directory
python scripts/paired-wifi/host.py --state "<私有目录>" --list-requests
python scripts/paired-wifi/host.py --state "<私有目录>" --approve-browser "<已核实的设备请求>"
python scripts/paired-wifi/host.py --state "<私有目录>"
```

PeerServer 通过 TLS WebSocket 交换加密的连接信息。WebRTC 会在当前网络探测直连，默认在线路不可用时尝试 TURN。在桌面设置或触控板底部选择“仅直连”后，两端只协商直接候选地址。部分运营商网络会阻止直连。桌面在已确认的直接线路上只保留当前会话；中继备用连接暂停画面和声音。触控板只使用一条数据通道，打开时不启动屏幕捕获或音视频设备。移动数据使用累计位移，排队时只保留最新位置。页面分别测量心跳往返和 Windows 输入线程处理后的确认耗时。

运行 `python scripts/paired-wifi/build.py` 生成桌面和触控板共用的入口，再运行 `npm run build` 和 `npm run validate` 检查发布。仓库只有旧版根页面时，可用 `git fetch origin c56d60e9241a99b474a79d0fd06a5a2d4671acb5` 获取生成器使用的模板。

## v94 电源与休眠

在已授权的桌面页中打开「设置 → 电源与休眠」，或在触控板状态旁选择「电源」。所有连接共享电脑端的电源状态。

- 「伪关机」保留远控，使用独立的 Windows 电源计划，请求关屏，静音实体音频输出，并阻止补光和扬声器播放。合盖后仍可用，低电量保护保留。首次配置可能需要几十秒。
- 「轻休眠」会断开所有设备的画面、声音和触控板，停止采集与连接预热。电脑继续运行 Windows 和授权信令，大约每 10 秒发送心跳。当前页面可以点「唤醒并恢复远控」，另一台已授权设备主动打开桌面请求画面也可唤醒。后台自动重连和触控板请求不会唤醒。唤醒后保持伪关机。
- 「恢复正常」切回先前电源计划，恢复进入模式时记录的音频状态。接管已经手动启用的同名方案时，找不到之前的记录会优先回到系统平衡方案，并保留原有静音。若状态未确认，请点「刷新状态」。
- 这是应用待机。风扇、指示灯和键盘背光由设备固件管理。实体屏幕可能被来自 Windows 的输入唤亮。请保持机身通风，长时间使用请接通电源。
