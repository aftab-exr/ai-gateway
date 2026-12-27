import { API_BASE } from "./client";
import type { ModelInfo } from "../types/gateway";

export function gatewayBaseUrl(): string {
  const publicBase = (import.meta.env.VITE_PUBLIC_API_BASE_URL as string | undefined) || API_BASE;
  return new URL(publicBase.replace(/\/$/, "") + "/v1", window.location.origin).href;
}

export function modelDetails(model: ModelInfo) {
  return {
    protocol: "OpenAI Chat Completions",
    base_url: gatewayBaseUrl(),
    model: model.id,
    context_length: model.context_length ?? null,
    max_output_tokens: model.max_output_tokens ?? null,
    supports_tools: model.supports_tools ?? null,
    supports_vision: model.supports_vision ?? null,
    metadata_source: model.metadata_source ?? null,
  };
}

export const clientGuides = [
  {name:"VS Code · Cline", description:"Choose OpenAI Compatible and enter the base URL, gateway key and exact model ID. Set confirmed limits in Model Configuration.", href:"https://docs.cline.bot/provider-config/openai-compatible"},
  {name:"VS Code · Continue", description:"Add an OpenAI-compatible model in config.yaml with apiBase and useResponsesApi: false. Use a private secret for the gateway key.", href:"https://docs.continue.dev/customize/model-providers/top-level/openai"},
  {name:"Cursor", description:"If your version and account expose a custom OpenAI endpoint, use the gateway URL and key. Custom endpoints and agent features may be restricted; a cloud-based client cannot reach your laptop's localhost.", href:"https://forum.cursor.com/t/can-the-api-key-and-base-url-corresponding-to-a-custom-model-be-set-separately-when-adding-a-cursor/137108"},
  {name:"OpenCode", description:"Define a custom OpenAI-compatible provider with the gateway base URL and an exact model ID. Keep the key in the environment; check the provider recipe for your installed version.", href:"https://opencode.ai/docs/providers/"},
  {name:"Zed", description:"Add an OpenAI-compatible provider in Agent Settings. Enter the gateway key separately and use the chosen model's confirmed token limits.", href:"https://zed.dev/docs/ai/use-api-access"},
  {name:"Other clients & SDKs", description:"Any client that can send OpenAI Chat Completions to a custom endpoint can use these connection details. Test client-specific features before relying on them.", href:"https://github.com/aftab-exr/ai-gateway#api-use-for-coding"},
] as const;

export type ExportFormat = "generic" | "continue" | "opencode" | "zed";

export function exportModel(model: ModelInfo, format: ExportFormat): string {
  const base = gatewayBaseUrl();
  const output = Math.min(4096, model.max_output_tokens || 4096, Math.floor((model.context_length || 8192) / 4));
  if (format === "continue") {
    const lines = [
      'name: "AI Gateway"',
      "version: 1.0.0",
      "schema: v1",
      "models:",
      '  - name: ' + JSON.stringify(model.name || model.id),
      "    provider: openai",
      '    model: ' + JSON.stringify(model.id),
      '    apiBase: ' + JSON.stringify(base),
      '    apiKey: ${{ secrets.GATEWAY_API_KEY }}',
      "    useResponsesApi: false",
      "    roles: [chat, edit, apply]",
    ];
    if (model.supports_tools === true) lines.push("    capabilities: [tool_use]");
    if (model.context_length) lines.push("    defaultCompletionOptions:", "      contextLength: " + model.context_length, "      maxTokens: " + output);
    return lines.join("\n");
  }
  if (format === "opencode") {
    return JSON.stringify({
      $schema:"https://opencode.ai/config.json",
      model:"ai-gateway/selected",
      providers:{"ai-gateway":{name:"AI Gateway",env:["GATEWAY_API_KEY"],package:"@opencode/ai/providers/openai-compatible",
        settings:{baseURL:base},models:{selected:{name:model.name||model.id,modelID:model.id}}}},
    }, null, 2);
  }
  if (format === "zed") {
    return JSON.stringify({name:model.id,display_name:model.name||model.id,max_tokens:model.context_length,
      max_output_tokens:output,max_completion_tokens:output,
      capabilities:{tools:model.supports_tools===true,images:false,parallel_tool_calls:false,chat_completions:true,max_tokens_parameter:true}},null,2);
  }
  return JSON.stringify(modelDetails(model), null, 2);
}
