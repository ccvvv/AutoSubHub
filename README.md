# AutoSubHub

[简体中文](README.md) | [English](README_EN.md)

**基于手机真实网络测试的代理节点管理与订阅发布系统。**

AutoSubHub 将订阅源聚合、手机端真实网络测试、测试回执处理和最终订阅发布连接成一条清晰的工作流。手机负责验证节点在实际设备和网络环境中的表现；云端负责候选数据管理、回执处理、节点排序及订阅生成。

## 工作流程

```text
订阅源
  ↓
云端收集与整理候选节点
  ↓
Android 手机加载候选配置并进行分阶段测试
  ↓
SSH 上传手机测试回执
  ↓
云端处理回执、更新节点状态并排序
  ↓
生成并发布最终订阅
```

## 项目组成

- **云端后端**：管理订阅源、候选节点、手机测试回执和最终订阅发布。
- **Android 客户端**：[AutoSubHub Android](https://github.com/ccvvv/AutoSubHub-Android) 负责在手机真实网络环境中测试候选节点，并通过 SSH 上传回执。
- **订阅发布**：云端根据手机回执生成面向客户端的最终订阅。

## 公开订阅

以下链接来自本项目的发布分支：

| 类型 | 格式 | 链接 |
|---|---|---|
| 候选订阅 | Clash / Mihomo YAML | [subscription.yaml](https://raw.githubusercontent.com/ccvvv/AutoSubHub/published-subscriptions/candidate/subscription.yaml) |
| 最终订阅 | Clash / Mihomo YAML | [latest.yaml](https://raw.githubusercontent.com/ccvvv/AutoSubHub/published-subscriptions/final/latest.yaml) |
| 最终订阅 | sing-box JSON | [latest-singbox.json](https://ccvvv.github.io/AutoSubHub/final/latest-singbox.json) |

**候选订阅与最终订阅用途不同，不可混用。** 候选订阅用于手机测试，不代表其中节点已经可用；最终订阅由手机测试回执验收后生成。

## 设计原则

- **真实设备验证**：节点测试在 Android 手机及其实际网络环境中执行，而不是仅依赖云端连通性结果。
- **职责分离**：手机负责测试，云端负责数据管理、回执处理、排序和发布。
- **身份稳定**：节点身份识别与展示名称、测速排序分离，避免仅因名称变化影响节点识别。
- **流程可追踪**：测试回执、候选快照和发布结果保持明确的数据边界。
- **保持简单**：只保留完成节点生命周期管理所必需的组件。

## Android 客户端

手机端项目及安装包：

- [AutoSubHub Android 源码](https://github.com/ccvvv/AutoSubHub-Android)
- [Android Releases](https://github.com/ccvvv/AutoSubHub-Android/releases)

## AI 协作说明

本项目在开发、代码分析、问题排查、文档编写和维护过程中使用了 AI 辅助工具。

AI 用于提高开发效率、辅助分析和优化实现方案。项目的架构设计、技术决策、代码变更审查及实际运行验证由项目维护者负责。

## 安全说明

本仓库及发布订阅为公开内容。任何获得订阅链接的人都可能读取其中的服务器地址和节点凭据，并可能使用或转发这些信息。请勿在公开订阅源中放入个人专属、付费或其他敏感凭据，除非你明确接受公开暴露的风险。公开内容可能被复制或缓存；删除原文件不能保证所有副本同时消失。

## 项目状态

这是一个持续维护中的个人项目。订阅内容会随候选源更新、手机测试回执处理和发布流程运行而变化。测速结果反映测试时段及设备网络环境，不构成节点长期可用性的保证。
