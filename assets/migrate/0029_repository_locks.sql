-- 0029: 仓库级跨进程锁。
--
-- 为什么需要：单实例产品里进程内锁够用，但「同一仓库的 worktree 创建、后续集成合并」
-- 一旦跨进程（例如重启期间新旧进程短暂并存、或将来多 worker）就会互相踩。
-- 用数据库行做租约锁与 agent_run_leases 同一思路：条件写入 + 到期可接管。
--
-- owner 记录持有者（主机:pid），release 只删自己的锁，避免误释放他人。
CREATE TABLE IF NOT EXISTS repository_locks (
    repository_id INTEGER  PRIMARY KEY,            -- 一个仓库一把锁
    owner         TEXT     NOT NULL,               -- 持有者标识：host:pid
    acquired_at   DATETIME NOT NULL DEFAULT (datetime('now')),
    expires_at    DATETIME NOT NULL,               -- 到期时间，过期即可被接管
    -- 基类 DbModelBase 要求这两个列存在（自动时间戳），保持所有表结构一致。
    created_at    DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at    DATETIME NOT NULL DEFAULT (datetime('now'))
);
