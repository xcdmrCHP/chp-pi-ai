-- Pi-only：把存量 Agent 的驱动统一为 PI。
--
-- 背景：旧版本支持 native / tsp / claude_sdk / pi 四种驱动，Pi 之外的三套各自维护
-- 一套推理循环与工具桥。产品确定 Pi 为唯一 AI 执行引擎后，这三套驱动被删除；
-- 存量记录若仍指向它们，运行时会因为找不到驱动而无法启动 Agent。
--
-- 注意大小写：`EnumField` 存的是枚举 **name**（"NATIVE"/"TSP"/"CLAUDE_SDK"/"PI"），
-- 不是小写 value。写错大小写等于没迁移，且不会报错。
--
-- 只改仍指向旧驱动的行，PI 保持不变（幂等）；空值也归一到 PI。
UPDATE agents
SET driver = 'PI'
WHERE driver IS NULL
   OR driver = ''
   OR driver IN ('NATIVE', 'TSP', 'CLAUDE_SDK');
