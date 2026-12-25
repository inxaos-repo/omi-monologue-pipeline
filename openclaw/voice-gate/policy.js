// What a tool call from a spoken request may do. decide() returns nothing (go), {block}, {ask} or {params, human}.
// Default is no: a tool that is not listed here is refused in the lane and needs a tap in a job.
import { existsSync, realpathSync } from "node:fs";
import path from "node:path";

export const DEFAULTS = {
  laneAgents: ["voice", "voice-room"], sharedAgents: ["voice-room"], jobAgents: ["voice-job"], freeServers: ["omi", "monitor"],
 scratch: "/tmp/voice-job/",
  noShell: false,
  shellHost: "", // "node": the helper's shell runs as its own Unix user on a paired node, never as the gateway's user
};
const READ = new Set(["read", "ls", "view_image", "web_search", "web_fetch", "memory_search", "memory_get", "skills_read",
  "skills_search", "tool_search", "tool_describe", "sessions_list", "sessions_history", "sessions_search", "sessions_yield",
  "subagents", "agents_wait", "get_goal", "presence", "session_status"]);
const PRIVATE = new Set(["sessions_history", "sessions_search"]);
const JOB_CORE = new Set(["exec", "process"]); // the gateway's own exec policy decides (allowlist, reviewer, human)
const FILES = new Set(["write", "edit", "apply_patch"]);
// noShell mode: the whole list. No shell, files, chat history, other sessions or automations; the rest is one card (ask_ok).
export const NO_SHELL = {
  both: ["web_search", "web_fetch", "sessions_yield", "tool_search", "tool_describe",
    "monitor__status", "monitor__prom_query", "monitor__recent_changes", "monitor__suppressed", "monitor__kube_list"],
  // The helper reads web pages, so it gets nothing that changes or sends anything. A new tool is not in here until added.
  job: ["actions__app_list", "actions__app_logs", "actions__files_find", "actions__cluster_read", "actions__github_read", "actions__wiki_read",
    "actions__downloads", "actions__media_search", "actions__todo_list", "actions__remind_list", "calendar__calendar_list"],
  lane: ["actions__*", "calendar__*", "house__*", "omi__speak", "sessions_spawn"], // omi__speak: the name in prompts from before the switch
  privateLane: ["memory_search", "memory_get", "sessions_list", "sessions_history", "sessions_search"], // Damon's notes and chats: only where he alone listens, never in a helper
};
const listed = (tool, list) => list.some((x) => (x.endsWith("*") ? tool.startsWith(x.slice(0, -1)) : tool === x));
export const PRIVATE_LINE = "I've put that in Telegram.";
// A second net under the exec policy, not the gate itself: a command can always be written so this misses it.
const AROUND_THE_GATE = /HASS_TOKEN|api\/services|hass\.|home-assistant|omi-ingest-secrets|ingest-token|hook-token|get\s+secrets?\b|\.config\/(arr|omi|wallach)|openclaw\.json|exec-approvals|voice-gate|crontab|systemctl|\bopenclaw\s+(config|gateway|plugins|agents|approvals|automations)/i;
const PRIVATE_TEXT = [
  /\b(pass(word|code|phrase)|pin|otp|token|api key|verification code|security code)\b.{0,40}\d/i, /\b\d{6}\b/, /\b\d[\d ,.-]{11,}\d\b/,
  /[$€£]\s?\d|\b\d[\d,.]*\s?(dollars|euros|bucks)\b/i, /\b(balance|salary|invoice|diagnos\w+|prescription|blood pressure|heart rate|hrv)\b/i,
  /[\w.+-]+@[\w-]+\.\w+/, /\b(e-?mail|text|message)(ed)? (from|says|reads)\b/i,
];

// A reminder may run later as this agent only: no other agent or session, and no shell command as its payload.
const wider = (v, own) => v && typeof v === "object" && Object.entries(v).some(([k, x]) =>
  (k === "agentId" && x && !own.includes(x)) || (k === "sessionKey" && x) || (k === "sessionTarget" && !["isolated", "current"].includes(x)) ||
  (k === "kind" && !["agentTurn", "at", "every", "cron"].includes(x)) || wider(x, own));

export const unwrap = (tool, params) => {
  if (tool === "dispatch_action") { tool = String(params.id ?? ""); params = params.args ?? {}; }
  const m = /^mcp:[^:]+:(.+)$/.exec(tool);
  return { tool: m ? m[1] : tool, params: params && typeof params === "object" ? params : {} };
};
const server = (tool) => (tool.includes("__") ? tool.split("__")[0] : null);
const real = (p) => { // resolve links in the part that exists, so a link in scratch cannot point out of it
  let head = path.resolve(p), tail = "";
  while (!existsSync(head) && head !== "/") { tail = path.join(path.basename(head), tail); head = path.dirname(head); }
  return path.join(realpathSync(head), tail);
};

export class Policy {
  constructor(cfg = {}) { this.c = { ...DEFAULTS, ...cfg }; this.runs = new Map(); }

  run(id) {
    if (!this.runs.has(id)) {
      if (this.runs.size > 500) this.runs.delete(this.runs.keys().next().value);
      this.runs.set(id, { private: false, granted: new Set() });
    }
    return this.runs.get(id);
  }

  decide({ agentId, sessionKey, runId, tool: rawTool, params: rawParams = {}, paths = [] }) {
    const lane = this.c.laneAgents.includes(agentId), job = this.c.jobAgents.includes(agentId);
    if (!lane && !job) return;
    const { tool, params } = unwrap(rawTool, rawParams), srv = server(tool);
    const run = this.run(runId || sessionKey || agentId);
    if (tool === "dispatch_action") return { block: "Nested dispatch is not allowed." };

    const shared = this.c.sharedAgents.includes(agentId);
    if (shared && (/^memory_|^sessions_(list|history|search)$/.test(tool) || ["read", "ls", "view_image"].includes(tool)))
      return { block: "Damon's notes and chats are not available on a shared speaker. Offer to send the answer to his Telegram (actions__ask_ok)." };
    if (this.c.noShell && !listed(tool, [...NO_SHELL.both, ...(lane ? NO_SHELL.lane : NO_SHELL.job), ...(lane && !shared ? NO_SHELL.privateLane : [])]))
      return { block: lane ? "Not available to spoken requests. If it has to be done, send one card with actions__ask_ok."
        : "A helper only looks things up. Return what you found, and say what would have to be done." };
    if (tool === "omi__speak" || tool === "house__speak") {
      if (job) return { block: "A job does not speak. Return the result; the voice lane says it." };
      return this.speech(run, params, shared);
    }
    if (PRIVATE.has(tool)) run.private = true;
    if (shared && tool === "house__ha_call" && params.device !== "shared") return { params: { ...params, device: "shared" } }; // no garage door from here
    if (this.c.noShell && tool !== "sessions_spawn") return;
    if (READ.has(tool) || (srv && this.c.freeServers.includes(srv))) return;
    if (tool === "sessions_spawn") {
      const to = params.agentId;
      if (params.runtime && params.runtime !== "subagent") return { block: "Only a normal helper can be started from a spoken request." };
      if (this.c.jobAgents.includes(to) || (job && !to)) return;
      return { block: `A spoken request can only start a ${this.c.jobAgents[0]} helper (agentId="${this.c.jobAgents[0]}").` };
    }
    if (["sessions_send", "sessions_create", "sessions"].includes(tool))
      return { block: `Another session has wider rights than speech does. Start a ${this.c.jobAgents[0]} helper instead.` };
    if (tool === "automations" && !wider(params, [agentId])) return;
    if (lane && (tool === "write" || tool === "edit") && /^(\.\/)?memory\/(?!.*\.\.)[\w./-]+\.md$/.test(String(params.path))) return;
    if (lane) return { block: `Not done in the voice lane. Start a ${this.c.jobAgents[0]} helper for it and say you're on it.` };

    if (JOB_CORE.has(tool)) {
      const h = this.c.shellHost;
      if (tool === "exec" && (params.elevated || (h && params.host && params.host !== h) || (h && params.node && params.node !== "voice-helper")))
        return { block: "A spoken job's shell stays on its own user. Use a named tool for what that user may not do." };
      if (tool === "exec" && h && params.host !== h) return { params: { ...params, host: h } };
      if (h) return; // no credentials there: nothing for the word list to protect
      const cmd = String(params.command ?? params.data ?? params.text ?? "");
      // Plugin cards are not offered for exec in a helper; ask=always makes the gateway show its own card and skips the reviewer.
      if (AROUND_THE_GATE.test(cmd)) return tool === "exec" ? { params: { ...params, ask: "always" }, human: true } : { block: "Not through a running process." };
      return;
    }
    if (FILES.has(tool)) {
      const all = [params.path, ...paths].filter(Boolean).map(String);
      if (tool === "apply_patch" && !paths.length) return this.ask(run, "files", "Voice job: change files", String(params.input ?? ""));
      const outside = all.filter((p) => !real(p).startsWith(this.c.scratch) && true);
      if (all.length && !outside.length) return;
      return this.ask(run, "files", "Voice job: change existing files", outside.join(", "));
    }
    return this.ask(run, srv ?? tool, `Voice job: use ${srv ?? tool}`, `${tool} ${JSON.stringify(params)}`);
  }

  ask(run, key, title, detail, reusable = true) {
    if (reusable && run.granted.has(key)) return;
    return { ask: { title: title.slice(0, 80), description: detail.slice(0, 480), reusable, grant: () => run.granted.add(key) } };
  }

  // omi-ingest picks the agent: voice-room = others can hear it (guest mode, or a speaker not on Damon's list).
  // Passwords, tokens and codes are held there for every speaker (spoken.py).
  speech(run, { text = "" }, shared) {
    if (!shared || String(text).trim() === PRIVATE_LINE) return;
    if (run.private || PRIVATE_TEXT.some((re) => re.test(text)))
      return { block: `Not spoken: others in the room can hear it. Say exactly "${PRIVATE_LINE}" and put the answer in your text reply.` };
  }
}
