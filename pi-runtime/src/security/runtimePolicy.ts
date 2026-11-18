/**
 * 运行时配置与安全策略。
 *
 * 设计意图：Pi Runtime 只服务本机 Python 控制层，所有管理接口都必须绑定回环地址
 * 并校验内部 token。浏览器永远不应直接拿到这个端口的地址或 token。
 */

/** 内部服务默认监听端口。刻意与后端 8180 错开，避免端口语义混淆。 */
export const DEFAULT_RUNTIME_PORT = 8181;

/** 运行时只允许在这些地址上监听；配置成其他值直接拒绝启动。 */
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "::1", "localhost"]);

export interface RuntimeConfig {
  readonly port: number;
  readonly host: string;
  /** 内部鉴权 token；为空时拒绝启动，避免裸奔的回环服务被同机其他进程调用。 */
  readonly token: string;
  /** 模型模式：fake 用于无凭据的结构验证，real 走真实 Provider。 */
  readonly modelMode: "fake" | "real";
  /** real 模式下的 Provider 名与模型名。 */
  readonly provider: string;
  readonly model: string;
  /**
   * 自定义 Provider 的接入信息（可选）。
   *
   * 存在 baseUrl 时优先按"OpenAI 兼容端点"装配，而不是查找内置 provider 模块：
   * 这样接自建/第三方网关不需要改代码，也不必把密钥写进源码。
   */
  readonly baseUrl: string;
  readonly apiKey: string;
  /** 模型协议；目前支持 openai-completions。 */
  readonly api: string;
  /** Pi 的 models.json 路径；给出时按 modelRef 从中解析 Provider 与模型。 */
  readonly modelsFile: string;
  /** 形如 `provider/model`，用于在 modelsFile 中定位配置。 */
  readonly modelRef: string;
  /** Pi Session 与工作目录的落地根目录。 */
  readonly dataDir: string;
}

/**
 * 读取配置。
 *
 * 失败一律"快速失败"而不是回退默认值：回退会让一个配置错误的进程看起来正常工作，
 * 排查成本远高于启动时报错。
 */
export function loadConfig(env: NodeJS.ProcessEnv = process.env): RuntimeConfig {
  const host = env.CHP_PI_AI_RUNTIME_HOST ?? "127.0.0.1";
  if (!LOOPBACK_HOSTS.has(host)) {
    throw new Error(`CHP_PI_AI_RUNTIME_HOST 必须是回环地址，当前为 ${host}`);
  }

  const token = env.CHP_PI_AI_RUNTIME_TOKEN ?? "";
  if (token.length < 8) {
    throw new Error("CHP_PI_AI_RUNTIME_TOKEN 缺失或过短（至少 8 字符）");
  }

  const rawPort = env.CHP_PI_AI_RUNTIME_PORT ?? String(DEFAULT_RUNTIME_PORT);
  const port = Number.parseInt(rawPort, 10);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error(`CHP_PI_AI_RUNTIME_PORT 不是合法端口: ${rawPort}`);
  }

  const modelMode = (env.CHP_PI_AI_RUNTIME_MODEL_MODE ?? "fake") === "real" ? "real" : "fake";

  const dataDir = env.CHP_PI_AI_RUNTIME_DATA_DIR ?? "";
  // 任何模式都要求数据目录：会话索引、凭据与模型缓存都写在这里。
  // 留空时 SDK/登记表会回落到进程 cwd —— 实测就把 auth.json 与 sessions.index.json
  // 写进了仓库目录，一个是密钥、一个是会话索引，都不该出现在工作区里。
  if (!dataDir) {
    throw new Error("必须设置 CHP_PI_AI_RUNTIME_DATA_DIR（会话索引、凭据与模型缓存写入该目录）");
  }

  return {
    port,
    host,
    token,
    modelMode,
    provider: env.CHP_PI_AI_RUNTIME_PROVIDER ?? "anthropic",
    model: env.CHP_PI_AI_RUNTIME_MODEL ?? "",
    baseUrl: env.CHP_PI_AI_RUNTIME_BASE_URL ?? "",
    // 密钥只经环境变量进入子进程内存，绝不写进日志与事件。
    apiKey: env.CHP_PI_AI_RUNTIME_API_KEY ?? "",
    api: env.CHP_PI_AI_RUNTIME_API ?? "openai-completions",
    modelsFile: env.CHP_PI_AI_RUNTIME_MODELS_FILE ?? "",
    modelRef: env.CHP_PI_AI_RUNTIME_MODEL_REF ?? "",
    dataDir,
  };
}

/** 简单的常量时间比较，避免 token 校验泄露长度之外的信息。 */
export function tokenMatches(expected: string, presented: string | undefined): boolean {
  if (!presented || presented.length !== expected.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < expected.length; i += 1) {
    diff |= expected.charCodeAt(i) ^ presented.charCodeAt(i);
  }
  return diff === 0;
}
