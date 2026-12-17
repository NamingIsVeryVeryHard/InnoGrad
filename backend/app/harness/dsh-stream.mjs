export const name = "innograd-stream";

export function apply(ctx) {
  if (!process.env.INNOGRAD_PREVIEW) return;
  let reported = false;
  ctx.on("agent/assistant-stream", ({ agent, frame }) => {
    const params = { sessionId: agent.session.id };
    if (frame.type === "chunk" && frame.chunk.type === "text-delta") {
      params.delta = frame.chunk.text;
    } else if (frame.type === "start") {
      reported = false;
    } else if (frame.type === "chunk" && frame.chunk.type === "reasoning-delta" && !reported) {
      reported = true;
      params.reasoning = true;
    } else {
      return;
    }
    const packet = { jsonrpc: "2.0", method: "_innograd/preview", params };
    process.stdout.write(JSON.stringify(packet) + "\n");
  });
}
