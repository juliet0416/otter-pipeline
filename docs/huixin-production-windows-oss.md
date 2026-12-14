# 汇芯 Windows 应用内更新

## 准备

- 合入 OtterMind 企业分支的更新支持和本仓库的构建、发布工作流。正式构建使用已合入 enterprise 的完整提交 SHA。保留安装身份、当前用户安装范围及本地网盘配置。测试包和本地 Windows 包不连接正式更新源。
- 两台正式应用机安装 OtterCloud 的 huixin-desktop-downloads-windows-oss.conf。首次发布前官网应能通过本地回退清单继续下载旧包。
- 沿用 Mac 发布的 HUIXIN_DOWNLOAD_OSS_ACCESS_KEY_ID 和 HUIXIN_DOWNLOAD_OSS_ACCESS_KEY_SECRET。确认仅在所需路径授权读取、写入和设置对象 ACL，覆盖 electron/releases/latest/latest.yml、版本目录中的 Windows EXE 和 latest.yml。读取不存在的清单须能区分 NoSuchKey 与 AccessDenied。无需公开整个存储桶。
- 签名机沿用现有 Windows 证书。发布者必须同时匹配客户端的 publisherName 和两条工作流的 HUIXIN_WINDOWS_PUBLISHER。切换发布者时，必须先用旧证书发布兼容新旧发布者的过渡版本。

## 发布

1. 在 main 启动 Huixin Production Windows Build，输入 source_sha 和递增的三段版本号。**默认验签后自动上线**。仅需内部验收时勾选 Build only（build_only），此时保留私有安装包，跳过公开发布。
2. 构建验签通过后，带 [auto-publish] 标记的成功运行会自动触发 Huixin Production Windows OSS Publish。发布流程根据运行编号和尝试编号校验来源、版本、草稿和摘要，重新下载并验证签名、时间戳及发布者。对最终签名包计算 SHA-512，先验证公开分段下载及完整 SHA-256，最后切换 Windows 清单。打包成功后还需确认发布任务成功。
3. 仅打包、旧版构建或自动发布失败时，可手动启动 Huixin Production Windows OSS Publish，提供同一版本和成功构建的 windows_run。手动入口默认 verify_only 开启，仅进行校验。关闭后才写入 OSS。若仅验包失败且加密制品仍在有效期内，可单独重试验包。最终草稿标签与成功验包的运行尝试编号一致。
4. 核对 OSS 和两台应用机的清单，确认版本、URL、摘要及文件大小一致。官网服务端可能缓存 600 秒。Mac 的 latest-mac.yml 应保持不变。
5. 同版本只允许复用相同字节。若切换后的公开校验失败，先核对实际清单，再决定重试或恢复上一版本目录保存的清单。恢复清单只能阻止后续发现，已安装有问题版本的用户需要更高版本的修复包。

## 真机验收

在隔离的 Windows x64 虚拟机中使用两份不同版本的签名包。可通过隔离测试环境映射 OSS 域名到具备受信任 HTTPS 证书的测试服务，保持正式更新地址及签名校验不变。严禁用生产清单做试发布。

- 从 1.0.4 手动覆盖安装首个支持更新的版本，确认保留账号、安装目录和网盘。旧版不能主动发现本次更新。
- 发布第二份测试清单，验证启动与托盘检查、关闭自动下载后手动下载、下载完成点重启、正常退出安装两条路径。检查升级后的版本和本地服务、网盘恢复情况。
- 检查断网、错误摘要、错误发布者、文件占用、网盘停止失败。验证原版仍能启动，安装程序不无限等待。安装器接管后若失败，需人工重新打开应用检查版本。

## 本地回归

从本仓库根目录执行以下命令，使用模拟制品及存储服务。

    python3 -B scripts/test-huixin-windows-publication.py
    python3 -B scripts/test-huixin-mac-publication.py
    node --test scripts/unseal-huixin-windows.test.mjs
