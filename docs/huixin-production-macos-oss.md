# 汇芯正式 Mac 安装包发布

先用 `Huixin Production macOS Build` 构建同一版本的 Apple Silicon 和 Intel DMG。签名、公证和制品校验成功后，打开 `Huixin Production macOS OSS Publish`，填入版本和两次成功构建的运行 ID。默认开启 `verify_only` 以校验两个私有制品。关闭它后，流水线会上传 DMG 到汇芯 OSS `huixi-dowload` 的 `electron/releases/v<version>/`，核对公开地址的分段读取和 SHA-256，最后更新 `electron/releases/latest/latest-mac.yml`。

首次接入需要在两台正式应用主机启用 OtterCloud 正式 Nginx 配置里的 Mac 清单路由，检查配置后重载。官网继续读取 `/studio/desktop-downloads/latest/latest-mac.yml`。OSS 不可读时保留原本的本地清单，Windows 继续走原路径。

在流水线仓库配置 `HUIXIN_DOWNLOAD_OSS_ACCESS_KEY_ID` 和 `HUIXIN_DOWNLOAD_OSS_ACCESS_KEY_SECRET`。使用汇芯下载桶的专用 RAM 凭据，授权读取 `electron/releases/latest/latest-mac.yml`，写权限限制在该对象和 `electron/releases/v*/`。需要让 DMG 和 Mac 清单按下载桶现有的公开分发策略可读。

同版本重跑可以复用摘要一致的 DMG。更换 DMG 内容需要新版本。若需要紧急回退，可用历史版本目录中的 `latest-mac.yml` 恢复最新清单，并核验官网结果。
