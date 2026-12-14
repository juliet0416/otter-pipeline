# 汇芯正式 Mac 安装包与自动更新

生产 Mac 客户端从汇芯 OSS 的 `electron/releases/latest/latest-mac.yml` 检查更新。清单同时列出两种架构的官网 DMG 和自动更新 ZIP。构建从已经通过公证的 DMG 中提取同一份签名应用，附上该应用的公证票据，再打包 ZIP。发布时先验证全部四个制品，再切换同一份清单。已开启 ZIP 更新的清单不能被只有 DMG 的旧构建覆盖。

1.0.1 客户端内置的更新功能处于关闭状态。首次开启自动更新时，用户需要从官网下载较新的 DMG 覆盖安装一次。客户端沿用现有的自动检查、下载偏好和安装提示。

先用 `Huixin Production macOS Build` 构建同一版本的 Apple Silicon 和 Intel DMG。签名、公证和制品校验成功后，打开 `Huixin Production macOS OSS Publish`，填入版本和两次成功构建的运行 ID。默认开启 `verify_only` 以校验两个私有制品。关闭它后，流水线会上传 DMG 到汇芯 OSS `huixi-dowload` 的 `electron/releases/v<version>/`，核对公开地址的分段读取和 SHA-256，最后更新 `electron/releases/latest/latest-mac.yml`。

首次接入需要在两台正式应用主机启用 OtterCloud 正式 Nginx 配置里的 Mac 清单路由，检查配置后重载。官网继续读取 `/studio/desktop-downloads/latest/latest-mac.yml`。OSS 不可读时保留原本的本地清单，Windows 使用[独立清单和发布流程](huixin-production-windows-oss.md)。

在流水线仓库配置 `HUIXIN_DOWNLOAD_OSS_ACCESS_KEY_ID` 和 `HUIXIN_DOWNLOAD_OSS_ACCESS_KEY_SECRET`。RAM 凭据需要读取和写入 `electron/releases/latest/latest-mac.yml` 与 `electron/releases/v*/` 下的 Mac 发布对象。流水线对这些对象设置 `public-read`，未完成发布留下的私有 DMG 只有在摘要匹配后才更新 ACL，恢复路径需要 `oss:PutObjectAcl`。

同版本重跑可以复用摘要一致的 DMG。更换 DMG 内容需要新版本。若需要紧急回退，可用历史版本目录中的 `latest-mac.yml` 恢复最新清单，并核验官网结果。
