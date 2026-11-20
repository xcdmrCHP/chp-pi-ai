/** Python 仍独占账本写入，运行时只保留可重拉的事件副本。 */
import { appendFileSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { RunEvent } from "./eventAdapter.js";

/** 确认未送达时也要限制磁盘保留时间。 */
const RETENTION_MS = 7 * 24 * 60 * 60 * 1000;

/** 首次使用或已确认删除时，路径不存在不是 I/O 故障。 */
function isMissing(error: unknown): boolean {
  return (error as NodeJS.ErrnoException | undefined)?.code === "ENOENT";
}

/** 只记错误类别，不把会话正文或 JSON 解析片段打印到日志。 */
function logFailure(operation: string, error: unknown, runId?: string): void {
  const reason = error instanceof Error ? (error as NodeJS.ErrnoException).code ?? error.name : "未知错误";
  process.stderr.write(`[PI-RUNTIME] 事件缓冲${operation}失败 run_id=${JSON.stringify(runId ?? "")} (${reason})\n`);
}

/** 同步操作使单运行时进程内的追加与裁剪不会交错。 */
export class RunEventStore {
  private readonly directory: string;

  /** 不在构造时要求目录可写，避免缓冲故障阻止运行时启动。 */
  constructor(dataDir: string) {
    this.directory = join(dataDir, "run-events");
  }

  /** 编码路径分隔符与转义符，防止 ID 越出目录或映射到其他 run。 */
  private filePath(runId: string): string {
    return join(this.directory, `${encodeURIComponent(runId)}.jsonl`);
  }

  /** 返回前交给文件系统，不等待异步队列，也不把写入故障传给 Agent。 */
  append(event: RunEvent): void {
    try {
      mkdirSync(this.directory, { recursive: true, mode: 0o700 });
      appendFileSync(this.filePath(event.runId), `${JSON.stringify(event)}\n`, { mode: 0o600 });
    } catch (error) {
      // 追加失败时，当前进程仍可通过内存向调用方提供事件。
      logFailure("追加", error, event.runId);
    }
  }

  /** 区分空文件与不存在：运行中确认全部现有事件后，空缓冲仍然有效。 */
  read(runId: string): RunEvent[] | undefined {
    try {
      // 一次读取取得一致快照，恢复、计数和确认都遵循相同的坏行处理规则。
      const content = readFileSync(this.filePath(runId), "utf-8");
      const events: RunEvent[] = [];
      for (const line of content.split("\n")) {
        // 正常文件以换行结尾，末尾空项不是事件。
        if (!line) continue;
        try {
          const event = JSON.parse(line) as RunEvent | null;
          // 防止坏行把其他运行的记录或无效游标带入恢复结果。
          if (event?.runId !== runId || !Number.isSafeInteger(event.seq)) {
            throw new Error("无效的事件游标或运行标识");
          }
          events.push(event);
        } catch (error) {
          // 崩溃可能留下半行，不能因此丢弃前面已经写完的事件。
          logFailure("解析", error, runId);
        }
      }
      return events;
    } catch (error) {
      // 缓冲从未生成或已被确认删除时，不制造故障日志。
      if (!isMissing(error)) logFailure("读取", error, runId);
      return undefined;
    }
  }

  /** 对账只统计实际可重拉的事件，不把终止换行或损坏行计入。 */
  count(runId: string): number | undefined {
    return this.read(runId)?.length;
  }

  /** 活跃运行即使没有未确认事件也保留空文件，以便后续继续追加。 */
  ack(runId: string, upToSeq: number, canDelete: boolean): number | undefined {
    // 不以游标减法估算条数：落盘失败或此前确认可能留下间隔。
    const events = this.read(runId);
    if (!events) return undefined;
    const remaining = events.filter((event) => event.seq > upToSeq);
    try {
      // 只有已结算或已归档的缓冲可以在无剩余事件时删除。
      if (canDelete && remaining.length === 0) {
        rmSync(this.filePath(runId), { force: true });
      } else if (remaining.length < events.length) {
        // 重复确认同一个游标不重写文件，避免延长保留期。
        this.replace(runId, remaining);
      }
      return remaining.length;
    } catch (error) {
      // 保留原文件供重试，回报裁剪失败后的实际条数。
      logFailure("确认", error, runId);
      return events.length;
    }
  }

  /** 先写同目录临时文件再原子替换，写入途中退出不会破坏原文件。 */
  private replace(runId: string, events: RunEvent[]): void {
    const path = this.filePath(runId);
    // 临时文件不会与任何 run 的缓冲路径相撞，崩溃遗留由保留期清理。
    const tempPath = `${path}.tmp`;
    try {
      writeFileSync(tempPath, events.map((event) => `${JSON.stringify(event)}\n`).join(""), { mode: 0o600 });
      renameSync(tempPath, path);
    } catch (error) {
      try {
        rmSync(tempPath, { force: true });
      } catch (cleanupError) {
        // 不用临时文件的清理错误覆盖最初的裁剪错误。
        logFailure("清理临时文件", cleanupError, runId);
      }
      throw error;
    }
  }

  /** 只在启动时回收，避免在线误删长时间无新事件的活跃运行。 */
  cleanup(): void {
    // 保留期按文件最后修改时间计算，与事件中的时间戳无关。
    const cutoff = Date.now() - RETENTION_MS;
    try {
      for (const entry of readdirSync(this.directory, { withFileTypes: true })) {
        // 不遍历子目录或跟随符号链接，只清理缓冲目录里的常规文件。
        if (!entry.isFile()) continue;
        try {
          const path = join(this.directory, entry.name);
          // 单个异常文件不应该阻止其他过期缓冲回收。
          if (statSync(path).mtimeMs < cutoff) rmSync(path, { force: true });
        } catch (error) {
          if (!isMissing(error)) logFailure("清理文件", error);
        }
      }
    } catch (error) {
      // 数据目录首次使用时尚无缓冲，不必预先创建或告警。
      if (!isMissing(error)) logFailure("扫描目录", error);
    }
  }
}
