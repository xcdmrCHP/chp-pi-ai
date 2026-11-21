-- 仅补齐模型已声明的任务状态查询索引，不改变任务效果的业务行为。
CREATE INDEX IF NOT EXISTS idx_task_effects_task_status ON task_effects (task_id, effect_status);
