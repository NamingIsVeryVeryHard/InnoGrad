export default function isolate(pi) {
  pi.on('before_agent_start', event => {
    pi.setActiveTools([]);
    event.systemPromptOptions.selectedTools = [];
    event.systemPromptOptions.forceSystemPrompt = event.systemPromptOptions.customPrompt;
  });
}
