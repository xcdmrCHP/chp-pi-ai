/**
 * 模型解析：把"用哪个模型"收敛到一处。
 *
 * 关键设计：fake 模式下用 pi-ai 自带的 faux provider 组装一个可控模型，
 * 这样整条串（Python → Runtime → Agent → 工具桥 → Python）可以在**没有 API 凭据**时
 * 完整跑通，验证的是集成契约而不是模型质量。
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { homedir } from "node:os";
import { createModels, createProvider, type JsonObject, type Model, type MutableModels } from "@earendil-works/pi-ai";
import { openAICompletionsApi } from "@earendil-works/pi-ai/api/openai-completions.lazy";
import { ModelRuntime } from "@earendil-works/pi-coding-agent";
import { fauxProvider, fauxAssistantMessage, fauxToolCall, type FauxProviderHandle } from "@earendil-works/pi-ai/providers/faux";
import type { RuntimeConfig } from "../security/runtimePolicy.js";

export interface ResolvedModel {
  readonly models: MutableModels;
  readonly model: Model<string>;
  /** fake 模式下用于编排脚本化回复；real 模式为 undefined。 */
  readonly faux?: FauxProviderHandle;
  /**
   * real 模式下的会话模型运行时。
   *
   * AgentSession 通过它解析鉴权并发起请求；fake 模式为 undefined（faux provider 不是
   * 标准 API，无法注册进 ModelRuntime），此时执行器退回裸 Agent 跑契约验证。
   */
  readonly modelRuntime?: ModelRuntime;
  /** 模型标识，写进健康检查与事件，便于核对"这次用的到底是哪个模型"。 */
  readonly ref: string;
}

/**
 * real 模式下的 Provider 名称到工厂模块的映射。
 *
 * 只列出内置支持的两种协议入口；自定义 OpenAI 兼容端点走 `model_ref` 路径，
 * 接入更多 Provider 时在这里扩展，不要在 run 执行路径里散落 if/else。
 */
const PROVIDER_MODULES: Record<string, string> = {
  anthropic: "@earendil-works/pi-ai/providers/anthropic",
  openai: "@earendil-works/pi-ai/providers/openai",
};

/** Pi models.json 中单个模型的字段（只取本运行时需要的部分）。 */
interface PiModelEntry {
  readonly id: string;
  readonly name?: string;
  readonly reasoning?: boolean;
  readonly input?: readonly string[];
  readonly contextWindow?: number;
  readonly maxTokens?: number;
  readonly cost?: Record<string, number>;
}

interface PiProviderEntry {
  readonly baseUrl?: string;
  readonly api?: string;
  readonly apiKey?: string;
  readonly models?: readonly PiModelEntry[];
}

interface PiModelsFile {
  readonly providers?: Record<string, PiProviderEntry>;
}

/** 从 models.json 读出的 Provider 配置；`apiKey` 只在本进程内存里。 */
interface CustomProviderConfig {
  readonly providerId: string;
  readonly baseUrl: string;
  readonly apiKey: string;
  readonly api: string;
  readonly entry: PiModelEntry;
}

function expandHome(path: string): string {
  return path.startsWith("~/") ? `${homedir()}${path.slice(1)}` : path;
}

/**
 * 解析 Pi 的 models.json，取出 `provider/model` 对应的配置。
 *
 * 复用 Pi 自己的模型清单格式而不是另立一套：用户已有的模型配置可以直接用，
 * 不用把 baseUrl 与密钥再抄一份到本项目的 setting.json。
 */
function loadCustomProvider(config: RuntimeConfig): CustomProviderConfig | undefined {
  const ref = config.modelRef.trim();
  if (!ref) {
    return undefined;
  }
  const [providerId, modelId] = ref.split("/");
  if (!providerId || !modelId) {
    throw new Error(`model_ref 格式应为 provider/model，当前为 ${ref}`);
  }
  const filePath = expandHome(config.modelsFile || "~/.pi/agent/models.json");
  let parsed: PiModelsFile;
  try {
    parsed = JSON.parse(readFileSync(filePath, "utf-8")) as PiModelsFile;
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    throw new Error(`读取模型清单失败: ${filePath} (${reason})`);
  }
  const provider = parsed.providers?.[providerId];
  if (!provider) {
    throw new Error(`模型清单中不存在 provider: ${providerId} (${filePath})`);
  }
  const entry = provider.models?.find((item) => item.id === modelId);
  if (!entry) {
    throw new Error(`provider ${providerId} 中不存在模型: ${modelId}`);
  }
  const baseUrl = provider.baseUrl ?? config.baseUrl;
  const apiKey = provider.apiKey ?? config.apiKey;
  if (!baseUrl || !apiKey) {
    throw new Error(`provider ${providerId} 缺少 baseUrl 或 apiKey，无法发起真实请求`);
  }
  return {
    providerId,
    baseUrl,
    apiKey,
    api: provider.api ?? config.api,
    entry,
  };
}

/**
 * 用自定义 OpenAI 兼容端点装配 Provider。
 *
 * 直接把 apiKey 写进 `resolve()` 的返回值，而不是依赖环境变量：
 * 多个 Provider 共用进程时，环境变量方式会互相覆盖。
 */
/**
 * 把解析出的 Provider 注册进 ModelRuntime。
 *
 * real 模式必须走 ModelRuntime：AgentSession 用它解析鉴权并发起请求。
 * 这里显式注册而不是依赖默认的 `~/.pi/agent/models.json` 自动加载，
 * 是为了让"用哪个端点、哪把密钥"只由本进程的配置决定。
 */
async function buildModelRuntime(custom: CustomProviderConfig, dataDir: string): Promise<ModelRuntime> {
  const runtime = await ModelRuntime.create({
    // 不自动读用户目录的模型清单与凭据：配置来源必须单一，否则排查时说不清用了哪份。
    modelsPath: null,
    // 凭据与模型缓存必须落在运行时的数据目录。
    // 用默认值时 SDK 会写到 `getAgentDir()`，实测落进了进程 cwd（仓库目录），
    // 等于把 API key 写进工作区 —— 一不小心就会被提交。
    authPath: join(dataDir, "auth.json"),
    modelsStorePath: join(dataDir, "models-store.json"),
    refreshOnCreate: false,
  });
  runtime.registerProvider(custom.providerId, {
    name: custom.providerId,
    baseUrl: custom.baseUrl,
    apiKey: custom.apiKey,
    api: custom.api as "openai-completions",
    models: [
      {
        id: custom.entry.id,
        name: custom.entry.name ?? custom.entry.id,
        reasoning: custom.entry.reasoning ?? false,
        input: ["text"],
        contextWindow: custom.entry.contextWindow ?? 128_000,
        maxTokens: custom.entry.maxTokens ?? 8_192,
        cost: {
          input: custom.entry.cost?.input ?? 0,
          output: custom.entry.cost?.output ?? 0,
          cacheRead: custom.entry.cost?.cacheRead ?? 0,
          cacheWrite: custom.entry.cost?.cacheWrite ?? 0,
        },
      },
    ],
  });
  // 注册 provider 只定义端点与模型清单；**鉴权另设**。
  // 不调这一步时 AgentSession 会以「No API key found」失败（真实运行踩到过）。
  await runtime.setRuntimeApiKey(custom.providerId, custom.apiKey);
  return runtime;
}

function buildCustomProvider(custom: CustomProviderConfig): { provider: ReturnType<typeof createProvider>; modelId: string } {
  if (custom.api !== "openai-completions") {
    throw new Error(`暂只支持 openai-completions 协议，当前为 ${custom.api}`);
  }
  const entry = custom.entry;
  const provider = createProvider({
    id: custom.providerId,
    name: custom.providerId,
    baseUrl: custom.baseUrl,
    auth: {
      apiKey: {
        name: `${custom.providerId} API key`,
        resolve: async () => ({ auth: { apiKey: custom.apiKey } }),
      },
    },
    models: [
      {
        id: entry.id,
        name: entry.name ?? entry.id,
        api: "openai-completions",
        provider: custom.providerId,
        baseUrl: custom.baseUrl,
        reasoning: entry.reasoning ?? false,
        input: ["text"],
        contextWindow: entry.contextWindow ?? 128_000,
        maxTokens: entry.maxTokens ?? 8_192,
        cost: {
          input: entry.cost?.input ?? 0,
          output: entry.cost?.output ?? 0,
          cacheRead: entry.cost?.cacheRead ?? 0,
          cacheWrite: entry.cost?.cacheWrite ?? 0,
        },
      },
    ],
    api: { "openai-completions": openAICompletionsApi() },
  });
  return { provider, modelId: entry.id };
}

export async function resolveModel(config: RuntimeConfig): Promise<ResolvedModel> {
  const models = createModels();

  if (config.modelMode === "fake") {
    const faux = fauxProvider();
    models.setProvider(faux.provider);
    return { models, model: faux.getModel(), faux, ref: "faux/faux" };
  }

  // 自定义端点优先：给出 model_ref 就按 models.json 装配，不再查内置 provider。
  const custom = loadCustomProvider(config);
  if (custom) {
    const built = buildCustomProvider(custom);
    models.setProvider(built.provider);
    const model = models.getModel(built.provider.id, built.modelId);
    if (!model) {
      throw new Error(`自定义 provider 装配失败: ${built.provider.id}/${built.modelId}`);
    }
    const modelRuntime = await buildModelRuntime(custom, config.dataDir);
    return { models, model, modelRuntime, ref: `${built.provider.id}/${built.modelId}` };
  }

  const moduleName = PROVIDER_MODULES[config.provider];
  if (!moduleName) {
    throw new Error(`未支持的 provider: ${config.provider}（可选: ${Object.keys(PROVIDER_MODULES).join(", ")}）`);
  }
  const mod = (await import(moduleName)) as Record<string, () => unknown>;
  const factory = mod[`${config.provider}Provider`];
  if (typeof factory !== "function") {
    throw new Error(`${moduleName} 未导出 ${config.provider}Provider`);
  }
  models.setProvider(factory() as never);

  const model = models.getModel(config.provider, config.model);
  if (!model) {
    throw new Error(`模型不存在: ${config.provider}/${config.model}`);
  }
  return { models, model, ref: `${config.provider}/${config.model}` };
}

/**
 * 为一轮运行装配脚本化回复（仅 fake 模式使用）。
 *
 * 剧本刻意包含一次工具调用：要验证的正是"Pi 调工具 → Python 校验执行"这条链路，
 * 只发纯文本无法暴露桥接问题。
 */
export function scriptFauxTools(faux: FauxProviderHandle, script: {
  readonly text: string;
  readonly tools: readonly { name: string; args: JsonObject }[];
}): void {
  const steps = [];
  if (script.tools.length > 0) {
    const calls = script.tools.map((t, i) => fauxToolCall(t.name, t.args, { id: `faux-call-${i}` }));
    steps.push(fauxAssistantMessage(calls));
  }
  steps.push(fauxAssistantMessage(script.text));
  faux.setResponses(steps);
}

/** 给测试与冒烟脚本用的纯文本剧本。 */
export function scriptFauxText(faux: FauxProviderHandle, text: string): void {
  faux.setResponses([fauxAssistantMessage(text)]);
}

export { fauxAssistantMessage, fauxToolCall };
