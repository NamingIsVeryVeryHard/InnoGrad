import { readFileSync, unlinkSync } from "node:fs";
import { basename, dirname, isAbsolute, join } from "node:path";
import type { ExtensionAPI, ExtensionContext, ToolDefinition } from "@earendil-works/pi-coding-agent";

type TeacherTool = { name: string; description: string; inputSchema: ToolDefinition["parameters"] };
type Binding = { session: string; grant: string; controller: AbortController };

function record(value: unknown): value is Record<string, unknown> {
	return value !== null && typeof value === "object" && !Array.isArray(value);
}

function catalog(agentDir: string): TeacherTool[] {
	const tools: unknown = JSON.parse(readFileSync(join(agentDir, "tools.json"), "utf8"));
	if (!Array.isArray(tools) || !tools.length || tools.some(tool => !record(tool)
		|| typeof tool.name !== "string" || !/^[a-z][a-z_]*$/.test(tool.name)
		|| typeof tool.description !== "string" || !record(tool.inputSchema) || tool.inputSchema.type !== "object")
		|| new Set(tools.map(tool => tool.name)).size !== tools.length) {
		throw new Error("Invalid teacher tool catalog.");
	}
	return tools;
}

function toolResult(packet: unknown, id: string) {
	if (!record(packet) || packet.jsonrpc !== "2.0" || packet.id !== id || "error" in packet || !record(packet.result)) {
		throw new Error("Invalid teacher RPC response.");
	}
	const { content, isError, structuredContent: details } = packet.result;
	if (!Array.isArray(content) || content.length !== 1 || !record(content[0]) || content[0].type !== "text"
		|| typeof content[0].text !== "string" || typeof isError !== "boolean" || !record(details)) {
		throw new Error("Invalid teacher MCP result.");
	}
	if (isError || "code" in details) {
		const valid = isError ? details.code === "RETRYABLE_TOOL_INPUT" && typeof details.message === "string"
			: details.code === "CLARIFICATION_NEEDED" && record(details.clarification);
		if (!valid || "run" in details || "query_run_id" in details) throw new Error("Teacher query rejected.");
	} else if (typeof details.query_run_id !== "string" || !/^[A-Za-z0-9_-]+$/.test(details.query_run_id)
		|| typeof details.run !== "string" || !/^r[1-9]\d*$/.test(details.run)) {
		throw new Error("Invalid teacher query receipt.");
	}
	return { content: [{ type: "text" as const, text: JSON.stringify(details) }], details, isError };
}

export default function register(pi: ExtensionAPI) {
	const agent = process.env.PI_CODING_AGENT_DIR;
	const grants = process.env.TEACHER_AGENT_GRANT_DIR;
	const endpoint = process.env.TEACHER_AGENT_MCP_URL;
	if (!endpoint && !grants) {
		pi.on("before_agent_start", event => {
			pi.setActiveTools([]);
			event.systemPromptOptions.selectedTools = [];
			event.systemPromptOptions.forceSystemPrompt = event.systemPromptOptions.customPrompt;
		});
		return;
	}
	if (!agent || !isAbsolute(agent) || !grants || !isAbsolute(grants) || !endpoint) {
		throw new Error("Teacher configuration unavailable.");
	}
	const url = new URL(endpoint);
	if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
		throw new Error("Invalid teacher MCP endpoint.");
	}
	const tools = catalog(agent);
	const names = new Set(tools.map(tool => tool.name));
	let binding: Binding | undefined;
	function clear() {
		binding?.controller.abort();
		binding = undefined;
		pi.setActiveTools([]);
	}
	const grantFile = process.env.TEACHER_AGENT_GRANT_FILE;
	if (grantFile && !/^[\da-f-]{36}\.jsonl$/.test(grantFile)) throw new Error("Invalid grant file.");
	function sessionKey(context: ExtensionContext) {
		return grantFile ? context.sessionManager.getSessionId() : context.sessionManager.getSessionFile();
	}
	function authorized(context: ExtensionContext) {
		return binding && binding.session === sessionKey(context) ? binding : undefined;
	}

	for (const { name, description, inputSchema } of tools) {
		pi.registerTool({
			name, label: name, description, parameters: inputSchema, executionMode: "sequential", defaultActive: false,
			async execute(id, args, signal, _update, context) {
				const turn = authorized(context);
				if (!turn || !id) throw new Error("Teacher authorization unavailable.");
				const signals = [turn.controller.signal, AbortSignal.timeout(30_000)];
				if (signal) signals.push(signal);
				const requestSignal = AbortSignal.any(signals);
				requestSignal.throwIfAborted();
				const response = await fetch(endpoint, {
					method: "POST", redirect: "error", signal: requestSignal,
					headers: { "Content-Type": "application/json", Authorization: `Bearer ${turn.grant}` },
					body: JSON.stringify({ jsonrpc: "2.0", id, method: "tools/call",
						params: { name, arguments: args, _meta: { "pi-mcp-adapter/toolCallId": id } } }),
				});
				if (!response.ok) {
					await response.body?.cancel();
					throw new Error(`Teacher MCP HTTP ${response.status}`);
				}
				const packet: unknown = await response.json().catch(() => {
					requestSignal.throwIfAborted();
					throw new Error("Invalid teacher RPC response.");
				});
				requestSignal.throwIfAborted();
				return toolResult(packet, id);
			},
		});
	}
	pi.on("before_agent_start", (event, context) => {
		clear();
		event.systemPromptOptions.selectedTools = [];
		event.systemPromptOptions.forceSystemPrompt = event.systemPromptOptions.customPrompt;
		event.systemPromptOptions.skills = [];
		const session = sessionKey(context);
		if (!session || (!grantFile && (dirname(session) !== dirname(agent) || !session.endsWith(".jsonl")))) return;
		const path = join(grants, grantFile || basename(session));
		let grant: string;
		try {
			grant = readFileSync(path, "utf8");
			unlinkSync(path);
		} catch {
			return;
		}
		if (!/^turn_[A-Za-z0-9_-]+$/.test(grant)) return;
		binding = { session, grant, controller: new AbortController() };
		pi.setActiveTools([...names]);
		event.systemPromptOptions.selectedTools = [...names];
	});
	pi.on("tool_call", (event, context) => {
		if (!authorized(context) || !names.has(event.toolName)) {
			return { block: true, terminate: true, reason: "Teacher tool unavailable." };
		}
	});
	pi.on("agent_end", clear);
	pi.on("session_shutdown", clear);
}
