import { Policy } from "./policy.js";

export default {
  id: "voice-gate",
  name: "Voice gate",
  register(api) {
    const policy = new Policy(api.pluginConfig ?? {});
    api.on("before_tool_call", async (event, ctx) => {
      let d;
      try {
        d = policy.decide({ agentId: ctx.agentId, sessionKey: ctx.sessionKey, runId: ctx.runId ?? event.runId,
          tool: event.toolName, params: event.params, paths: event.derivedPaths });
      } catch (e) {
        return { block: true, blockReason: `voice-gate failed: ${e.message}` }; // closed, not open
      }
      if (!d) return;
      if (d.block) return { block: true, blockReason: d.block };
      if (d.params) return event.toolName === "dispatch_action" ? { params: { ...event.params, args: d.params } } : { params: d.params };
      const { title, description, reusable, grant } = d.ask;
      return { requireApproval: { title, description, severity: "warning", timeoutMs: 600_000, timeoutBehavior: "deny",
        allowedDecisions: reusable ? ["allow-once", "allow-always", "deny"] : ["allow-once", "deny"],
        onResolution: (r) => { if (r === "allow-always") grant(); } } }; // "always" lasts for this job only
    }, { priority: 1000 });
    api.logger?.info?.("voice-gate active");
  },
};
