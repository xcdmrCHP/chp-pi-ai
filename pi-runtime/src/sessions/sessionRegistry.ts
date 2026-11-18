/**
 * 会话登记表：把"业务 Agent"映射到 Pi 的持久化 Session 文件。
 *
 * 与旧实现的关键差别：旧版只在内存记 `session_ref → {agentId, cwd}`，每次 run 都新建
 * Agent，因此跨轮没有上下文。现在由 Pi 的 `SessionManager` 持久化消息（JSONL），
 * 重启后仍能恢复，自动压缩也由会话层负责。
 *
 * 映射本身也落盘（`sessions.index.json`）：映射丢了会让重启后所有 Agent 的上下文
 * 断成新会话，所以它必须和 JSONL 一起持久化。
 */

import { randomUUID } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { SessionManager } from "@earendil-works/pi-coding-agent";

/** 一个会话的外部引用：Python 侧持久化的就是这些字段。 */
export interface SessionRecord {
  readonly sessionRef: string;
  readonly agentId: number;
  readonly projectId: number;
  /** 会话工作目录；Pi 的工具以此为基准访问文件。 */
  readonly cwd: string;
  readonly sessionMode: string;
  /**
   * 业务作用域键（第一阶段用它区分"房间会话"与"任务会话"）。
   *
   * 为空表示按 Agent 复用；非空时按 `agent + scope_key` 复用。
   * 第二阶段按 Room 拆分时，这里会变成 `room:<room_key>`，不需要改表结构。
   */
  readonly scopeKey?: string;
  readonly createdAt: string;
  /** Pi 的 JSONL 会话文件绝对路径；恢复时按它打开。 */
  readonly file: string;
}

export interface CreateSessionInput {
  readonly agentId: number;
  readonly projectId: number;
  readonly cwd: string;
  readonly sessionMode: string;
  /** 见 SessionRecord.scopeKey；为空时按 Agent 复用。 */
  readonly scopeKey?: string;
}

interface IndexFile {
  readonly sessions: Record<string, SessionRecord>;
}

export class SessionRegistry {
  private readonly sessions = new Map<string, SessionRecord>();
  /**
   * 复用键 → session_ref。键为 `${agentId}:${scopeKey}`。
   *
   * 用 scope 而不是只用 agent_id：同一 Agent 现在可能同时持有房间会话与任务会话，
   * 只用 agent 做键会让它们互相顶掉（任务跑完，房间上下文被换走）。
   */
  private readonly byScope = new Map<string, string>();
  private readonly indexPath: string;

  constructor(private readonly dataDir: string) {
    mkdirSync(join(dataDir, "sessions"), { recursive: true });
    this.indexPath = join(dataDir, "sessions.index.json");
    this.loadIndex();
  }

  /** 读取落盘索引；损坏时只告警并重建，不让一个坏文件阻塞整个运行时。 */
  private loadIndex(): void {
    if (!existsSync(this.indexPath)) {
      return;
    }
    try {
      const raw = JSON.parse(readFileSync(this.indexPath, "utf-8")) as IndexFile;
      for (const record of Object.values(raw.sessions ?? {})) {
        this.sessions.set(record.sessionRef, record);
        // 旧索引里的记录没有 scopeKey（都是 task 模式、且当时不写复用映射），
        // 这里按"有 scope 才建映射"处理，避免把历史散会话当成可复用会话。
        if (record.scopeKey !== undefined || record.sessionMode === "project") {
          this.byScope.set(this._scopeKeyOf(record.agentId, record.scopeKey), record.sessionRef);
        }
      }
    } catch (error) {
      const reason = error instanceof Error ? error.message : String(error);
      process.stderr.write(`[PI-RUNTIME] 会话索引损坏，将重建: ${reason}\n`);
    }
  }

  /** 复用键：agent + scope；scope 为空表示 Agent 级会话。 */
  private _scopeKeyOf(agentId: number, scopeKey?: string): string {
    return `${agentId}:${scopeKey ?? ""}`;
  }

  private saveIndex(): void {
    mkdirSync(dirname(this.indexPath), { recursive: true });
    const payload: IndexFile = { sessions: Object.fromEntries(this.sessions) };
    writeFileSync(this.indexPath, JSON.stringify(payload, null, 2), "utf-8");
  }

  /**
   * 取该 Agent 的会话；不存在则创建。
   *
   * 默认每个 Agent 一个长期会话，与现有产品的"Agent 记忆"边界一致。
   * `sessionMode=task` 表示任务级隔离（未来的独立 TaskRun），另开新会话不复用。
   */
  create(input: CreateSessionInput): SessionRecord {
    // project = 按 Agent（或 agent+scope）长期复用；task 也复用，但必须带 scope_key，
    // 否则不同任务会共用一个上下文（互相污染）。没有 scope_key 的 task 按一次性处理。
    const reusable = input.sessionMode === "task" && !input.scopeKey
      ? undefined
      : this.byScope.get(this._scopeKeyOf(input.agentId, input.scopeKey));

    if (reusable) {
      const existing = this.sessions.get(reusable);
      if (existing) {
        // 只信索引记录，**不检查文件是否已落盘**：Pi 的 SessionManager 在首次写入
        // entry 之前不会创建 JSONL，新建的会话天然"文件不存在"。按文件存在性判断会
        // 把每个新会话都当成失效，于是每次请求都重新建 —— 复用直接失效（实测踩到：
        // 同 scope 连续两次请求拿到两个不同 session_ref）。
        return existing;
      }
      this.byScope.delete(this._scopeKeyOf(input.agentId, input.scopeKey));
    }

    const sessionRef = `pisess-${randomUUID()}`;
    // 按 Agent 分目录，便于按 Agent 排查与清理。
    const sessionDir = join(this.dataDir, "sessions", String(input.agentId));
    mkdirSync(sessionDir, { recursive: true });
    // 先让 Pi 建出会话文件：JSONL 格式与命名由它负责，我们只记路径。
    const manager = SessionManager.create(input.cwd, sessionDir);
    const file = manager.getSessionFile() ?? join(sessionDir, `${sessionRef}.jsonl`);

    const record: SessionRecord = {
      sessionRef,
      agentId: input.agentId,
      projectId: input.projectId,
      cwd: input.cwd,
      sessionMode: input.sessionMode,
      scopeKey: input.scopeKey,
      createdAt: new Date().toISOString(),
      file,
    };
    this.sessions.set(sessionRef, record);
    // 有 scope_key 的会话一定登记复用映射；没有 scope_key 的 task 会话是一次性的，不登记。
    if (input.scopeKey || input.sessionMode !== "task") {
      this.byScope.set(this._scopeKeyOf(input.agentId, input.scopeKey), record.sessionRef);
    }
    this.saveIndex();
    return record;
  }

  get(sessionRef: string): SessionRecord | undefined {
    return this.sessions.get(sessionRef);
  }

  /** 供测试与诊断使用；不对外暴露成管理接口。 */
  size(): number {
    return this.sessions.size;
  }
}
