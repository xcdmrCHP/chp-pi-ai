/**
 * Pi Session 登记表。
 *
 * 所有权约定：**对话上下文与压缩由 Pi 管理**，Python 只保存
 * `agent_id → session_ref` 的映射和运行元数据。因此这里只记录引用，
 * 不缓存消息内容——缓存会立刻变成第二份真相。
 */

import { randomUUID } from "node:crypto";

/** 一个会话的外部引用：Python 侧持久化的就是这些字段。 */
export interface SessionRecord {
  readonly sessionRef: string;
  readonly agentId: number;
  readonly projectId: number;
  /** 会话工作目录；Pi 的工具以此为基准访问文件。 */
  readonly cwd: string;
  readonly sessionMode: string;
  readonly createdAt: string;
}

export interface CreateSessionInput {
  readonly agentId: number;
  readonly projectId: number;
  readonly cwd: string;
  readonly sessionMode: string;
}

export class SessionRegistry {
  private readonly sessions = new Map<string, SessionRecord>();

  /** 创建会话。每次调用都生成新引用，恢复语义由调用方通过 session_ref 复用。 */
  create(input: CreateSessionInput): SessionRecord {
    const record: SessionRecord = {
      sessionRef: `pisess-${randomUUID()}`,
      agentId: input.agentId,
      projectId: input.projectId,
      cwd: input.cwd,
      sessionMode: input.sessionMode,
      createdAt: new Date().toISOString(),
    };
    this.sessions.set(record.sessionRef, record);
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
