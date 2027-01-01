# 自签 IPA 构建说明

仓库中的自动工作流会生成可交给 LCSign、ESign 或 AltStore 重签的 IPA。构建包不包含开发证书、私钥或描述文件，安装前仍需要在签名工具中选择自己的证书和描述文件。

## 产物

每个版本的 Release 包含以下文件。

- `sing-box-<version>-VPN-self-sign.ipa` 是只保留主应用和 Packet Tunnel VPN 扩展的 IPA。
- `SHA256SUMS` 用于核对下载完整性。

包在自动构建时会完成以下准备。

- 主应用和 VPN 扩展的 App Group、Base Package Identifier 与自签参数一致。
- 默认 Bundle ID 是 `io.nekohasekai.sfamt`。
- 默认 App Group 是 `group.shawdoor.top`，这是当前 LCSign 配置使用的共享组。
- 移除文件提供器、小组件、分享、操作和快捷指令扩展，仅保留 Packet Tunnel 扩展。
- 移除上游 iCloud 容器声明，避免与自签描述文件不匹配。
- 开启 `Documents` 文件共享和原地打开。
- 注册 `.json` 与 `.jsonc` 配置文件类型。
- 删除旧的嵌入描述文件和代码签名，交由手机上的签名工具重新签名。

## Actions 参数

定时构建每小时第 7 分和第 37 分运行，使用上述默认值，并且每次只构建一个最新 Beta IPA。手动运行 `Auto build latest sing-box iOS release` 时可以覆盖 `bundle_id`、`app_group`，也可以把 `channel` 选为 `stable` 构建最新正式版。参数必须与签名工具最终使用的 Bundle ID 和 App Group 完全一致，否则应用可能在启动时因共享目录不匹配而闪退。

## 本地验证

```sh
python3 scripts/package_self_sign_ipa.py verify \
  --ipa sing-box-1.15.0-beta.6-VPN-self-sign.ipa \
  --bundle-id io.nekohasekai.sfamt \
  --app-group group.shawdoor.top
```

IPA 只是自签准备包。签名完成后，首次启动前还要在系统设置中信任对应开发者，并在应用内重新选择配置文件。
