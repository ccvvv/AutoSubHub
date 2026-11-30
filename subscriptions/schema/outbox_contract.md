# Outbox 与统计回写契约（草案，不接生产）

## 目标
定义 main 到 source-management 的唯一统计回写路径。第一版不实现 Bot，仅定义契约和测试桩。

## 路径与状态
- outbox 目录：published-subscriptions/outbox/stats/
- 每条事件正文：`published-subscriptions/outbox/stats/<YYYY>/<MM>/<event_id>.json`，只存事件内容，不可变。
- 唯一权威状态文件：`published-subscriptions/outbox/stats/<YYYY>/<MM>/<event_id>.state.json`。
- 状态文件可变，至少包含 `status`、`updated_at`、`attempt_count`；`last_error` 为可选诊断字段。
- 状态值：`pending` / `sent` / `failed`。
- 索引文件仅为可选查询缓存，不是权威来源；如存在，必须可由 state 文件重建。

## 单一主路径
- main 生成事件 → 写事件正文与权威状态（pending）。
- Bot 读取 pending → 开 PR 到 source-management 的 `subscriptions/stats/events/YYYY/MM/`。
- `sent` 定义为对应 PR 已合并到 source-management，而非仅上传成功；上传成功但尚未合并应保持 `pending`。
- PR 合并后 → 更新权威状态为 `sent`。
- 失败 → 状态 `failed`，可重试。
- 不允许第二条回写路径；本轮不定义或实现 `submitted` 状态。

## 幂等
- event_id 按 stats_event.schema.json 中的规范化、拼接与哈希规则生成。
- source-management 合并事件时按 event_id 去重。
- 重复提交不重复累计，不更新 rollup。
- outbox 重试不得改变 event_id。

## 失败隔离
- 回写失败不影响已完成的节点发布。
- outbox 保留可重试记录，不静默丢弃。
- 失败原因写入 state 文件，不写入事件正文。

## 不兼容事件
- schema_version 不在 reader 支持范围，或低于 min_reader_version。
- 进入 quarantine 目录：`subscriptions/stats/quarantine/`。
- 保留原始事件与失败原因，不更新 rollup。
- 仅在 schema 升级、reader 升级或事件修正后，由人工触发 re-ingest。
- re-ingest 时 event_id 保持不变；rollup 排除该事件的旧失败记录。

## rollup
- 路径：`subscriptions/stats/rollups/source_health.json`。
- 字段：rollup_version、last_event_id、built_at。
- 按 event_id 去重；排序按 observed_at，再按 event_id 字典序。
- 全量重建与增量处理必须使用同一排序规则，结果一致。
- 可从事件日志全量重建，支持增量与断点续跑。

## 第一版不做
- 不实现 Bot 自动 PR。
- 不实现实时告警。
- 不让统计参与自动决策。
- 不让 source-management 触发节点发布。
