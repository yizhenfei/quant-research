# quant-research Workspace Rules

1. **文档撰写权责红线**：本仓库内所有面向人阅读的文档（根 `README.md`、各策略 `ANALYSIS.md`、`docs/*.md` 等）必须全部由 Gemini 亲自撰写与维护，严禁交由 Codex 代笔。
2. **可靠结论准入基准**：只有经过完整回测、归因拆解与压力测试，并明确写入根目录 `README.md`「总体关键结论」的策略结论才视为可靠结论；其余在研或已证伪淘汰的策略仅保留在各自 `strategy/<name>/ANALYSIS.md` 中，不混入根 `README.md` 正式结论区。
3. **聚宽回测与算力纪律**：
   - 允许在每日免费回测时长耗尽后直接使用聚宽积分运行回测（`tools/jq_backtest.mjs` 默认自动确认积分弹窗）。
   - 策略探索与消融扫描统一使用日频（`--frequency day`）及并发提交（`sweep` / `run --no-wait`）；禁止在日频循环中无条件逐日对数百只成分股拉取多日历史行情，必须先做轻量粗筛再对命中日惰性求值。
4. **Codex 调度入口**：委托 Codex 执行编码、回测与数据聚合时，统一调用 `tools/codex_exec_lean.sh` 并参考 `docs/GEMINI_CODEX_PLAYBOOK.md`。
