-- 0026: task_effects 补齐任务状态流转的业务身份与人工核查证据。
--
-- 为什么要加列：
-- 1. 原来的唯一键 (task_id, effect_key) 只能区分"字符串不同"，而 effect_key 由服务端
--    按 (任务, 源状态事件, 原状态, 目标状态) 生成；不把这三项落库，事后无法复核这条
--    效果到底对应哪一次流转，也无法在重放时判断"同键不同转换"。
-- 2. 人工核查需要知道"谁在什么时候依据什么结论处理的"，与 0024 对 task_runs 的做法一致。
--
-- 只加列，不重建表：task_effects 已有唯一索引，重建会丢失约束；所有列均允许 NULL，
-- 因为历史行（当前无业务写入方）没有这些信息，null 表示"未记录"，不伪造默认值。
ALTER TABLE task_effects ADD COLUMN status_version INTEGER;
ALTER TABLE task_effects ADD COLUMN from_status TEXT;
ALTER TABLE task_effects ADD COLUMN to_status TEXT;
ALTER TABLE task_effects ADD COLUMN run_id TEXT;
ALTER TABLE task_effects ADD COLUMN reconciled_by TEXT;
ALTER TABLE task_effects ADD COLUMN reconciled_at DATETIME;
