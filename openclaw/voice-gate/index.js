import { Policy, unwrap } from "./policy.js";
import { Recent } from "./recent.js";

export default {
  id: "voice-gate",
  name: "Voice gate",
  register(api) {
    const { recentVoice, ...gate } = api.pluginConfig ?? {};
    const policy = new Policy(gate);
    const recent = new Recent(recentVoice, { log: (m) => api.logger?.warn?.(`voice-gate: ${m}`) });
    api.on("before_tool_call", async (event, ctx) => {
      let d;
      try {
        d = policy.decide({ agentId: ctx.agentId, sessionKey: ctx.sessionKey, runId: ctx.runId ?? event.runId,
          tool: event.toolName, params: event.params, paths: event.derivedPaths });
      } catch (e) {
        return { block: true, blockReason: `voice-gate failed: ${e.message}` }; // closed, not open
      }
      if (policy.c.laneAgents.includes(ctx.agentId) && !d?.block && !d?.ask) {
        try { const u = unwrap(event.toolName, event.params ?? {}); recent.heard(u.tool, d?.params ?? u.params); } catch {} // never in the gate's way
      }
      if (!d) return;
      if (d.block) return { block: true, blockReason: d.block };
      if (d.params) return event.toolName === "dispatch_action" ? { params: { ...event.params, args: d.params } } : { params: d.params };
      const { title, description, reusable, grant } = d.ask;
      return { requireApproval: { title, description, severity: "warning", timeoutMs: 600_000, timeoutBehavior: "deny",
        allowedDecisions: reusable ? ["allow-once", "allow-always", "deny"] : ["allow-once", "deny"],
        onResolution: (r) => { if (r === "allow-always") grant(); } } }; // "always" lasts for this job only
    }, { priority: 1000 });
    if (recent.on()) api.on("before_prompt_build", async (event, ctx) => {
      const text = await recent.note(event, ctx);
      return text ? { prependContext: text } : undefined;
    }, { timeoutMs: 1000 });
    api.logger?.info?.("voice-gate active");
  },
};
