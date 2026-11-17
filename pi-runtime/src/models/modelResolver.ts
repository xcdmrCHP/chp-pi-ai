/**
 * 模型解析：把"用哪个模型"收敛到一处。
 *
 * 关键设计：fake 模式下用 pi-ai 自带的 faux provider 组装一个可控模型，
 * 这样整条串（Python → Runtime → Agent → 工具桥 → Python）可以在**没有 API 凭据**时
 * 完整跑通，验证的是集成契约而不是模型质量。
 */

import { createModels, type JsonObject, type Model, type MutableModels } from "@earendil-works/pi-ai";
import { fauxProvider, fauxAssistantMessage, fauxToolCall, type FauxProviderHandle } from "@earendil-works/pi-ai/providers/faux";
import type { RuntimeConfig } from "../security/runtimePolicy.js";

export interface ResolvedModel {
  readonly models: MutableModels;
  readonly model: Model<string>;
  /** fake 模式下用于编排脚本化回复；real 模式为 undefined。 */
  readonly faux?: FauxProviderHandle;
}

/**
 * real 模式下的 Provider 名称到工厂模块的映射。
 *
 * 只列出本原型验证过的两种协议入口；接入更多 Provider 时在这里扩展，
 * 不要在 run 执行路径里散落 if/else。
 */
const PROVIDER_MODULES: Record<string, string> = {
  anthropic: "@earendil-works/pi-ai/providers/anthropic",
  openai: "@earendil-works/pi-ai/providers/openai",
};

export async function resolveModel(config: RuntimeConfig): Promise<ResolvedModel> {
  const models = createModels();

  if (config.modelMode === "fake") {
    const faux = fauxProvider();
    models.setProvider(faux.provider);
    return { models, model: faux.getModel(), faux };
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
  return { models, model };
}

/**
 * 为一轮运行装配脚本化回复（仅 fake 模式使用）。
 *
 * 剧本刻意包含一次工具调用，因为本原型要验证的正是"Pi 调工具 → Python 校验执行"这条链路；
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
