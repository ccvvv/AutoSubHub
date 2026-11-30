# Legacy Source Mapping Report

## Status

阶段 1 按“有条件完成、证据缺口已明示”收口。

- 映射未冻结。
- 未切换 source_id。
- 未提交正式 legacy_source_map.yaml。
- 未修改生产代码。
- 32 条为 pending_evidence；source-027 为 missing。

## Verified facts

- published-subscriptions 分支存在，分支头 b007455ea1dc72ebbf6a68bf69215d2038f81de7。
- published-subscriptions/source-manifest.json 可访问，含 33 条来源记录。
- source-snapshots 目录存在 32 个快照（source-001 至 source-026、source-028 至 source-033），source-027 缺失。
- source-027 在 manifest 中 last_status 为 missing，error 为 ValueError，node_count 为 0。
- manifest.updated_at = 2026-11-30T08:15:36Z。
- manifest 写入 published-subscriptions 的提交：221a9c0c1d684f857ea637a067e8d5d823454fad，提交时间 2026-11-30T08:16:06Z，提交者 github-actions[bot]，提交信息 “Publish latest public candidate subscription”。
- .github/workflows/build-candidates.yml 当前注入 SUBSCRIPTION_URLS: ${{ secrets.SUBSCRIPTION_URLS }}。
- SUBSCRIPTION_URLS 最迟在提交 cbcafb1 时已存在于该 workflow 中，提交时间 2026-11-26T03:46:30Z。
- 因此注入入口存在时间早于 manifest 更新时间。

## Override assessment

- 覆盖状态：unknown。
- 依据：SUBSCRIPTION_URLS 注入入口早于 manifest 更新时间，无法排除 manifest 生成时 Secret 已被设置并覆盖来源列表。
- 不能写 no_override，也不能写 likely no_override。
- 无法确认：SUBSCRIPTION_URLS 首次注入提交、Secret 历史值、Actions 日志中是否打印来源 URL 或数量。
- 无法用 12 + 21 = 33 的数量吻合推定 Secret 未设置，因为数量吻合无法区分“Secret 未设置”“Secret 与 subscriptions.txt 相同”“Secret 不同但总数巧合为 33”等情形。

## Historical evidence

- subscriptions.txt：提交 2beb4163e0871094cc66909ff88edeb30491aac6（2026-11-19），12 条 URL。
- extra-subscriptions.txt：提交 72374952aa5d140a0cb7280e3a50299dd39cf72d（2026-11-26），21 条 URL，其中 3 条含日期模板。
- 两份文件合计 33 条，仅作为候选历史证据，不视为与 manifest 一一对应。

## Historical source loading rules

基于提交 72374952aa5d140a0cb7280e3a50299dd39cf72d 的 build.py（main()、resolve_source_url()）：

- 主来源：SUBSCRIPTION_URLS 非空时按换行拆分使用；否则读取 subscriptions.txt，跳过空行和注释行。
- 追加来源：总是读取 extra-subscriptions.txt 并追加，即使 Secret 已提供。
- 追加阶段按 URL 原始字符串去重，保留先出现顺序。
- 随后调用 resolve_source_url() 展开日期模板。
- 展开后按展开 URL 字符串再次去重，保留首次出现顺序。
- 最终按 urls 列表顺序编号，抓取任务使用 enumerate(urls, 1)。

基于较早提交 2beb4163e0871094cc66909ff88edeb30491aac6 的 build.py：

- 仅从 SUBSCRIPTION_URLS 读取来源，未发现 extra-subscriptions.txt 加载逻辑。
- 两个提交行为不同，不能把较新规则倒推到较早版本。

## Date template handling

在 72374952aa5d140a0cb7280e3a50299dd39cf72d 的 build.py 中确认：

- {Ymd} → 上海时区当前日期，格式 YYYYMMDD。
- {Y} → 上海时区当前年份，格式 YYYY。
- {mm} → 上海时区当前月份，格式 MM。
- 每条模板在构建时解析为一个当日 URL，不做日期范围展开。
- 展开后参与再次去重，然后才编号和抓取。

此规则仅对该历史代码版本成立，尚不能确认 manifest 生成时采用的就是该版本。

## Actions log check

- 仓库级 Actions runs 接口可访问，能返回最近运行记录。
- 工作流专用 runs 端点在当前连接器下返回 HTTP 400，提示 URL 不在允许的 GitHub 仓库或 search 端点范围内。该 400 来自工具 URL 允许规则，不是 GitHub 的 403/404。
- 未取得最近 5 次 build-candidates 的 run、job 或日志正文。
- 日志状态：inaccessible（当前工具路径限制）。
- 不推断权限、日志保留期或 Actions 设置原因。

## Mapping status

- source-001 至 source-026：pending_evidence；快照存在。
- source-027：missing；快照缺失，error=ValueError。
- source-028 至 source-033：pending_evidence；快照存在。
- 无 confirmed 条目。

## Inaccessible items

- 工作流专用 Actions runs 端点：工具 URL 允许规则返回 HTTP 400，非 GitHub 403/404。
- 完整 git log -S 历史检索：当前连接器无法执行完整 Git 命令。
- Secret 历史值：不可读取。
- 首次注入 SUBSCRIPTION_URLS 的精确提交：未定位。

## Next evidence required

按优先级：

1. 可执行完整 Git 历史检索的环境，用 git log -S / git grep 定位 SUBSCRIPTION_URLS 首次注入提交，并重建历史来源列表。
2. Secret 历史配置或 Actions 运行日志，用于判断 manifest 生成时 Secret 是否非空。
3. source-027 的直接历史证据（artifact、备份、PR/Issue 附件、失败记录）。找不到则保持 missing。
4. 取得最近 5 次 build-candidates 的 job 日志，检查是否打印来源 URL 或来源数量。

## Constraints

- 不冻结映射。
- 不切换 source_id。
- 不提交正式 legacy_source_map.yaml。
- 不把 pending_evidence 标为 confirmed。
- 不把 unknown 写成 no_override 或 likely no_override。
- 不用当前 main 顺序补历史编号。
- 不用当前抓取倒填 source-027。
- 不把工具 400 写成 GitHub 403/404。
- 不修改生产代码，不创建替代分支。
