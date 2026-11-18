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
  readonly createdAt: string;
  /** Pi 的 JSONL 会话文件绝对路径；恢复时按它打开。 */
  readonly file: string;
}

export interface CreateSessionInput {
  readonly agentId: number;
  readonly projectId: number;
  readonly cwd: string;
  readonly sessionMode: string;
}

interface IndexFile {
  readonly sessions: Record<string, SessionRecord>;
}

export class SessionRegistry {
  private readonly sessions = new Map<string, SessionRecord>();
  /** agent_id → session_ref：同一 Agent 默认复用同一会话，保证跨轮记忆连续。 */
  private readonly byAgent = new Map<number, string>();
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
        this.byAgent.set(record.agentId, record.sessionRef);
      }
    } catch (error) {
      const reason = error instanceof Error ? error.message : String(error);
      process.stderr.write(`[PI-RUNTIME] 会话索引损坏，将重建: ${reason}\n`);
    }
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
    const reusableRef = input.sessionMode === "task" ? undefined : this.byAgent.get(input.agentId);
    if (reusableRef) {
      const existing = this.sessions.get(reusableRef);
      if (existing && existsSync(existing.file)) {
        return existing;
      }
      // 文件被清理过：丢掉这条映射，走下面的新建流程，避免反复打开不存在的文件。
      this.sessions.delete(reusableRef);
      this.byAgent.delete(input.agentId);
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
      createdAt: new Date().toISOString(),
      file,
    };
    this.sessions.set(sessionRef, record);
    if (input.sessionMode !== "task") {
      this.byAgent.set(input.agentId, record.sessionRef);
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
