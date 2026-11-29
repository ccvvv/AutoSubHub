# AutoSubHub

AutoSubHub 提供候选节点和手机测速后的最终订阅。订阅使用者通常只需选择下列链接之一，并在客户端导入。

## 公开订阅链接

- **候选订阅（尚待手机测速）**：https://raw.githubusercontent.com/ccvvv/AutoSubHub/published-subscriptions/candidate/subscription.yaml
- **最终订阅（手机验收节点，Clash/Mihomo YAML）**：https://raw.githubusercontent.com/ccvvv/AutoSubHub/published-subscriptions/final/latest.yaml
- **最终订阅（同一批最终节点，V2Ray 分享链接/Base64）**：https://raw.githubusercontent.com/ccvvv/AutoSubHub/published-subscriptions/final/latest-v2raytun.txt

候选订阅仅供待测使用；最终订阅只包含手机回执通过验收的节点。**候选和最终订阅不可混用，也不要把候选列表当作可用节点列表。** V2Ray 文件由同一份最终节点转换而来，不支持的协议可能只在该格式中被跳过。

## 使用说明

- 在支持相应格式的客户端中导入对应订阅链接。
- 候选订阅会随候选生成更新；最终订阅由手机测速回执完成验收后更新。
- 手机测速、回执上传及故障排查说明见 [docs/TERMUX_PROBE.md](docs/TERMUX_PROBE.md)。

## 已验证

- 手机 App 的测速回执上传及 GitHub 处理流程已实际运行验证；本仓库的最终发布流程以成功验收的手机回执为输入。
- 验证日期：2026-11-29。
- 已验证设备型号：请作者补充。
- Android 版本：请作者补充。
- Termux 版本/来源：请作者补充。
- Mihomo 版本及 Android 架构：请作者补充。

上述版本与设备信息未完整记录前，不代表所有 Android 设备均已验证。

## 已知限制

- Android 厂商的后台限制、电池优化或系统清理可能中止测速/上传；建议按设备情况允许 Termux/App 后台运行并关闭相关电池限制。
- 网络中断、GitHub 访问受限或认证失败会导致回执上传失败。上传失败时应保留本地回执及配套快照，恢复网络/认证后重试上传，不要因此重复测速。
- 并发能力、Mihomo 二进制兼容性及后台稳定性因机型、Android 版本和网络环境而异；从较低并发开始逐步验证。
- 测速结果受测试时段、运营商和目标服务可达性影响，不构成节点长期可用保证。

## 安全与隐私

本仓库及订阅数据分支均为公开内容。任何人获得订阅链接后，都可能读取其中的服务器地址和节点凭据、使用或转发节点。**公开订阅凭据应视为已公开且具有一次性风险**：不要放入个人、专属或付费凭据；一旦误公开，应尽快撤销/轮换相关凭据。手机回执上传凭据不得提交到仓库或嵌入 APK。

## 配套手机 App

手机端候选测速与回执上传工具见 [AutoSubHub Android（NewApp）](https://github.com/ccvvv/AutoSubHub-Android)。App 的安装包与版本信息以其 [Releases 页面](https://github.com/ccvvv/AutoSubHub-Android/releases)为准；订阅数据及候选/最终说明仍以本仓库为准。

## 维护者

维护者架构、回执处理原则和本地测试方法见 [CONTRIBUTING.md](CONTRIBUTING.md)。Termux 探测细节仍单独保留在 [docs/TERMUX_PROBE.md](docs/TERMUX_PROBE.md)。
