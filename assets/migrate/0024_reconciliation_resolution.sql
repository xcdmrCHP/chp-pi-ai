-- 0024: task_runs 增加人工待核查解除记录。
--
-- 只加列，不重建表：task_runs 已由 0023 建立并带有唯一索引与运行账本约束，
-- 重建表需要逐条复制这些约束，容易让升级静默丢失运行幂等性；ALTER TABLE 能保留原表数据与索引。
--
-- 四列均允许 NULL：历史运行没有人工解除记录，未解除的待核查状态必须继续由 NULL 表示。
ALTER TABLE task_runs ADD COLUMN reconciliation_resolution TEXT;
ALTER TABLE task_runs ADD COLUMN reconciliation_note TEXT;
ALTER TABLE task_runs ADD COLUMN reconciled_by TEXT;
ALTER TABLE task_runs ADD COLUMN reconciled_at DATETIME;
