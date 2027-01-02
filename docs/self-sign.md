# 自签 IPA 构建说明

仓库中的自动工作流会生成可交给 LCSign、ESign 或 AltStore 重签的 IPA。构建包不包含开发证书、私钥或描述文件，安装前仍需要在签名工具中选择自己的证书和描述文件。

## 产物

每个版本的 Release 包含以下文件。

- `sing-box-<version>-self-sign.ipa` 是只保留主应用和 Packet Tunnel VPN 扩展的 IPA。
- `SHA256SUMS` 用于核对下载完整性。

包在自动构建时会完成以下准备。

- 主应用和 VPN 扩展的 App Group、Base Package Identifier 与自签参数一致。
- 默认 Bundle ID 是 `io.nekohasekai.sfamt`。
- 默认 App Group 是 `group.shawdoor.top`，这是当前 LCSign 配置使用的共享组。
- 移除文件提供器、小组件、分享、操作和快捷指令扩展，仅保留 Packet Tunnel 扩展。
- 移除上游 iCloud 容器声明，避免与自签描述文件不匹配。
- 开启 `Documents` 文件共享和原地打开。
- 注册 `.json` 与 `.jsonc` 配置文件类型。
- 删除旧的描述文件和签名，为主应用和扩展写入临时签名，并分别校验共享组和 `packet-tunnel-provider` 权限。

## Actions 参数

两个工作流分别检查上游版本。仓库已有对应标签的 Release 时跳过构建，否则生成一个自签 IPA。

| 工作流 | 定时检查 | 默认构建机 |
| --- | --- | --- |
| `Release_Stable` | 每小时第 12、42 分钟检查最新正式版 | `macos-26-intel` |
| `Auto build latest sing-box iOS release` | 每小时第 7、22、37、52 分钟检查最新 Beta | `macos-latest` |

`Release_Stable` 也可以手动运行，只接受已发布的正式版本。正式版与 Beta 分开排队，同一渠道的后续检查会等待正在执行的构建结束。Swift 包解析失败时会在 10 秒、20 秒后各重试一次。

手动运行 `Auto build latest sing-box iOS release` 时可以覆盖 `bundle_id`、`app_group`，也可以把 `channel` 选为 `stable` 构建最新正式版。参数必须与签名工具最终使用的 Bundle ID 和 App Group 完全一致，否则应用可能在启动时因共享目录不匹配而闪退。

原工作流选择 `auto` 时优先使用 `macos-latest`。若上一次运行的 macOS 任务因未分配机器而取消，下一次自动选择 `macos-26-intel`。已开始执行的编译失败不会触发切换。手动运行时也可以通过 `runner` 指定构建机。两种机器都只构建 iPhone arm64 包。

需要立即验证构建改动时，可在推送到 `main` 的最后一条提交信息中加上 `[build ios]`。只有改动涉及本工作流、`scripts/` 或 `patches/` 时才会触发这个检查，仍然跳过已有 Release 的版本。

## Beta 8 节点显示优化

仅 `1.15.0-beta.8` 应用 `sfi-groups-apple.patch` 和 `sfi-groups-core.patch`。分组页先显示当前连接已收到的列表，展开后按每块 8 行加载节点。显示协议名称时，每组只转换一次同类型的名称。

批量测速期间，已返回的成功结果会提前发送给界面。自动选路仍使用整批完成后的结果。界面沿用上游 250 毫秒的刷新间隔，单个节点的超时和并发数保持不变。没有增加自动测速，也不会将节点列表另存到磁盘。

## 本地构建和验证

在安装了 Xcode、Git、Python 3 和 Go 1.26.11 的 Mac 上，从仓库根目录运行与 Actions 相同的脚本。版本号不带 `v` 前缀。

```sh
bash scripts/build_ios.sh 1.15.0-beta.8
```

脚本从指定的内核标签开始构建。若 sing-ffi 内核引用的 Apple 子模块仍使用旧版 gomobile 接口，脚本会在 Apple 的 `dev` 分支查找相同版本的发布提交。没有匹配项时会在编译前停止。正式版的 gomobile 内核继续使用标签中指定的 Apple 子模块。

IPA 和校验文件保存在 `dist/`。如需覆盖默认签名参数，在运行前设置 `SELF_SIGN_BUNDLE_ID` 和 `SELF_SIGN_APP_GROUP`。下面的命令可以用默认参数单独复验产物。

```sh
(cd dist && shasum -a 256 -c SHA256SUMS)
python3 scripts/package_self_sign_ipa.py verify \
  --ipa dist/sing-box-1.15.0-beta.8-self-sign.ipa \
  --bundle-id io.nekohasekai.sfamt \
  --app-group group.shawdoor.top \
  --allow-adhoc-sign
```

同一个 IPA 可供 TrollStore 安装测试和 LCSign 重签。临时签名不能直接用于普通 iOS 安装。重签时主应用和扩展都需要匹配的共享组和 VPN 权限。拥有同一共享组权限的其他应用也可能访问其中的配置。验包只检查文件结构、签名和权限，启动、配置导入和 VPN 连接还需在目标设备上验证。
