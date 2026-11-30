# Outbox 与统计回写契约（草案，不接生产）

## 目标
定义 main 到 source-management 的唯一统计回写路径。第一版不实现 Bot，仅定义契约和测试桩。

## 路径与状态
- outbox 目录：published-subscriptions/outbox/stats/
- 每条事件独立文件：YYYY/MM/<event_id>.json
- 状态字段：pending / sent / failed
- 状态可存同目录 <event_id>.state.json，或附加在 outbox 索引文件

## 单一主路径
- main 生成事件 → 写 outbox（pending）
- Bot 读取 pending → 开 PR 到 source-management 的 subscriptions/stats/events/YYYY/MM/
- PR 合并后 → Bot 更新 outbox 状态为 sent
- 失败 → 状态 failed，可重试
- 不允许第二条回写路径

## 幂等
- event_id = SHA-256(receipt_id + batch_id + source_id + schema_version)，小写十六进制
- source-management 合并事件时按 event_id 去重
- 重复提交不重复累计，不更新 rollup
- outbox 重试不得改变 event_id

## 失败隔离
- 回写失败不影响已完成的节点发布
- outbox 保留可重试记录，不静默丢弃
- 失败原因写入 state 文件，不写入事件正文

## 不兼容事件
- schema_version 不在 reader 支持范围，或低于 min_reader_version
- 进入 quarantine 目录：subscriptions/stats/quarantine/
- 保留原始事件与失败原因
- 不更新 rollup

## rollup
- 路径：subscriptions/stats/rollups/source_health.json
- 字段：rollup_version、last_event_id、built_at
- 可从事件日志全量重建，支持增量与断点续跑
- 重建结果必须与全量一致

## 第一版不做
- 不实现 Bot 自动 PR
- 不实现实时告警
- 不让统计参与自动决策
- 不让 source-management 触发节点发布
