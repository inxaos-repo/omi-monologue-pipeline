import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync, symlinkSync } from "node:fs";
import { Policy, PRIVATE_LINE } from "./policy.js";

const lane = (tool, params, p = new Policy(), runId = "r") => p.decide({ agentId: "voice", runId, tool, params });
const job = (tool, params, p = new Policy(), runId = "r") => p.decide({ agentId: "voice-job", runId, tool, params });

test("other agents are untouched", () => assert.equal(new Policy().decide({ agentId: "main", tool: "exec", params: { command: "rm -rf x" } }), undefined));
test("lane: named controls and lookups go straight through, direct or dispatched", () => {
  for (const t of ["omi__ha_call", "omi__wallach_show", "monitor__status", "web_search", "memory_search"]) assert.equal(lane(t, {}), undefined, t);
  assert.equal(lane("dispatch_action", { id: "mcp:omi:omi__ha_call", args: {} }), undefined);
});
test("lane: shell, files, unknown tools and wider sessions are refused, dispatched too", () => {
  for (const t of ["exec", "process", "write", "message", "sessions_send", "sessions_create", "gridcraft__save", "brand_new_tool"]) {
    assert.ok(lane(t, {}).block, t);
    assert.ok(lane("dispatch_action", { id: t, args: {} }).block, t);
  }
  assert.ok(lane("dispatch_action", { id: "dispatch_action", args: { id: "exec" } }).block);
});
test("lane: notes and reminders work; rules, other agents and command payloads do not", () => {
  assert.equal(lane("write", { path: "memory/2026-12-24.md" }), undefined);
  for (const path of ["AGENTS.md", "memory/../AGENTS.md", "/home/x/.bashrc"]) assert.ok(lane("edit", { path }).block, path);
  const add = (job) => lane("automations", { action: "add", job });
  assert.equal(add({ schedule: { kind: "at" }, sessionTarget: "isolated", payload: { kind: "agentTurn", message: "x" } }), undefined);
  for (const j of [{ agentId: "main" }, { payload: { kind: "command" } }, { sessionTarget: "main" }, { sessionTarget: "session:agent:main:main" }])
    assert.ok(add(j).block, JSON.stringify(j));
});
test("lane: may start only a voice-job", () => {
  assert.equal(lane("sessions_spawn", { agentId: "voice-job", task: "x" }), undefined);
  for (const p of [{ agentId: "main" }, {}, { agentId: "voice-job", runtime: "acp" }]) assert.ok(lane("sessions_spawn", p).block);
});
test("job: cannot climb out or speak", () => {
  for (const [t, p] of [["sessions_send", {}], ["sessions_spawn", { agentId: "main" }], ["omi__speak", { text: "hi" }]]) assert.ok(job(t, p).block, t);
  assert.equal(job("sessions_spawn", { task: "part" }), undefined); // same agent, same rules
});
test("job: unlisted tools need a tap; 'always' lasts for that run and server only", () => {
  const p = new Policy(), a = job("gridcraft__save", {}, p);
  assert.ok(a.ask); a.ask.grant();
  assert.equal(job("gridcraft__open", {}, p), undefined);
  assert.ok(job("gridcraft__save", {}, p, "other-run").ask);
  assert.ok(job("message", { action: "send" }, p).ask);
});
test("job: commands near a gate or a secret always ask", () => {
  for (const command of ["kubectl get secret x -o yaml", "curl http://hass.k8s/api/services/cover/open_cover", "openclaw config set a b"]) {
    const d = job("exec", { command }); assert.ok(d.human, command); assert.deepEqual(d.params, { command, ask: "always" });
    assert.ok(job("process", { data: command }).block);
  }
  assert.equal(job("exec", { command: "df -h /" }), undefined); // left to the gateway's exec policy
});
test("KNOWN LIMIT: a rewritten command gets past the word list; only the exec policy is left", () =>
  assert.equal(job("exec", { command: "python3 /tmp/x.py" }), undefined));
test("job on its own user: the shell cannot be moved back", () => {
  const p = () => new Policy({ shellHost: "node" });
  assert.deepEqual(job("exec", { command: "ls" }, p()).params, { command: "ls", host: "node" });
  assert.equal(job("exec", { command: "kubectl get secret", host: "node" }, p()), undefined);
  for (const x of [{ host: "gateway" }, { host: "auto" }, { elevated: true }, { host: "node", node: "other" }]) assert.ok(job("exec", { command: "ls", ...x }, p()).block);
  assert.ok(job("dispatch_action", { id: "exec", args: { command: "ls", host: "gateway" } }, p()).block);
});
test("job: files only in scratch without a tap, links do not help", () => {
  const d = mkdtempSync("/tmp/vg-"), p = new Policy({ scratch: d + "/s/" });
  writeFileSync(d + "/old", "x");
  assert.equal(job("write", { path: d + "/s/new" }, p), undefined);
  assert.ok(job("write", { path: d + "/new" }, p).ask); // a new unit or start-up file is not harmless
  assert.ok(job("write", { path: d + "/old" }, p).ask);
  assert.ok(job("edit", { path: d + "/old" }, p).ask);
  assert.ok(job("apply_patch", { input: "*** Begin Patch" }, p).ask);
  symlinkSync(d + "/old", d + "/link");
  assert.ok(job("edit", { path: d + "/link" }, new Policy({ scratch: d + "/link" })).ask);
});
test("room speech: private text and anything after reading history is held; phone and pendant are not", () => {
  const say = (text, device = "voice-pe", p = new Policy()) => lane("omi__speak", { text, device }, p);
  for (const t of ["Your code is 482913.", "It cost $42.", "The email from Sam says yes.", "Your heart rate was high."]) {
    assert.ok(say(t).block, t); assert.equal(say(t, "omi-phone"), undefined);
  }
  assert.ok(say("It cost $42.", "").block); // no address: treat as the room
  for (const t of ["The K2 is 80 percent done with 2 hours left.", "It's 6:45.", "Lima.", PRIVATE_LINE]) assert.equal(say(t), undefined, t);
  const p = new Policy(); lane("sessions_history", {}, p);
  assert.ok(say("He said he'd be late.", "voice-pe-test", p).block);
  assert.equal(say(PRIVATE_LINE, "voice-pe", p), undefined);
});

test("no shell: only the list, in lane and helper, direct or dispatched", () => {
  const p = () => new Policy({ noShell: true });
  for (const f of [lane, job]) {
    for (const t of ["exec", "process", "read", "write", "edit", "apply_patch", "ls", "view_image", "message", "sessions_send", "sessions",
      "automations", "gateway", "terminal", "nodes", "omi__ha_call", "monitor__loki_query", "monitor__maintenance", "gridcraft__save", "session_project", "new_tool", "actions"]) {
      assert.ok(f(t, {}, p()).block, t); assert.ok(f("dispatch_action", { id: t, args: {} }, p()).block, t);
    }
    for (const t of ["actions__ask_ok", "actions__wiki_read", "calendar__calendar_add", "web_search", "monitor__status"]) assert.equal(f(t, {}, p()), undefined, t);
  }
  assert.equal(lane("house__ha_call", {}, p()), undefined); assert.ok(job("house__ha_call", {}, p()).block); assert.ok(job("house__speak", { text: "x" }, p()).block);
  assert.equal(lane("sessions_spawn", { agentId: "voice-job" }, p()), undefined);
  for (const a of [{ agentId: "main" }, {}, { agentId: "voice-job", runtime: "acp" }]) assert.ok(lane("sessions_spawn", a, p()).block);
  assert.ok(lane("house__speak", { text: "Your code is 482913.", device: "voice-pe" }, p()).block);
});

test("a shared speaker never gets Damon's notes or chats; his phone keeps them; helpers have none", () => {
  const as = (agentId, cfg) => (tool, params = {}) => new Policy(cfg).decide({ agentId, runId: "r", tool, params });
  for (const cfg of [{}, { noShell: true }]) {
    const room = as("voice-room", cfg), phone = as("voice", cfg);
    for (const t of ["memory_search", "memory_get", "sessions_history", "sessions_search", "sessions_list", "read"]) {
      assert.match(room(t).block, /shared speaker/, t); assert.match(room("dispatch_action", { id: t, args: {} }).block, /shared speaker/, t);
    }
    for (const t of ["memory_search", "memory_get", "sessions_list", "sessions_history", "sessions_search"]) assert.equal(phone(t), undefined, t);
  }
  for (const t of ["memory_search", "sessions_history"]) assert.ok(as("voice-job", { noShell: true })(t).block);
  assert.equal(as("voice-room", { noShell: true })("actions__wiki_read", { words: "ring" }), undefined);
});
test("an unknown speaker, or the shared agent naming the phone, counts as shared for speech", () => {
  const p = new Policy({ noShell: true }), say = (agentId, device) => p.decide({ agentId, runId: "r", tool: "house__speak", params: { text: "Your code is 482913.", device } });
  assert.ok(say("voice", "kitchen-pi").block); assert.ok(say("voice-room", "omi-phone").block); assert.equal(say("voice", "omi-phone"), undefined);
});
