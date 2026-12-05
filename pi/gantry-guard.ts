/**
 * gantry-guard: gantry's shell-command rules and env for Pi.
 *
 * Installed to ~/.gantry/pi/gantry-guard.ts and linked into ~/.pi/agent/extensions/.
 * Each bash call goes to ~/.gantry/hooks/guard.py --pi, which reads ~/.gantry/permissions.json:
 * deny blocks, allow runs, anything else asks. With no screen to ask on (pi -p), it blocks
 * what it would ask. If the guard cannot run or answers nonsense, the call is blocked.
 *
 * ~/.gantry/env.json (GIT_CONFIG_* for gantry's git hooks, ENINE_MAIL_*) is set on this
 * process's environment, which Pi copies into every bash call it spawns. If it cannot be read,
 * is not a JSON object of strings, or does not set core.hooksPath through GIT_CONFIG_*, every
 * bash call is blocked: without it gantry's pre-push and commit-msg hooks would not run.
 */

import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const GANTRY = join(homedir(), ".gantry");
const GUARD = join(GANTRY, "hooks", "guard.py");
const ENV = join(GANTRY, "env.json");

type Verdict = { decision: "allow" | "ask" | "deny"; reason: string };

function verdict(command: string): Verdict {
	const run = spawnSync(GUARD, ["--pi"], { input: JSON.stringify({ command }), encoding: "utf-8" });
	if (run.error || run.status !== 0) {
		const why = run.error ? run.error.message : (run.stderr || `exit ${run.status}`).trim();
		return { decision: "deny", reason: `gantry guard failed: ${why}` };
	}
	try {
		const parsed = JSON.parse(run.stdout) as Verdict;
		if (["allow", "ask", "deny"].includes(parsed.decision)) return parsed;
	} catch {}
	return { decision: "deny", reason: `gantry guard answered: ${run.stdout.trim()}` };
}

/** Sets env.json on this process's environment; returns why it could not, or null. */
function loadEnv(): string | null {
	let parsed: unknown;
	try {
		parsed = JSON.parse(readFileSync(ENV, "utf-8"));
	} catch (err) {
		return (err as Error).message;
	}
	if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return "not a JSON object";
	const env = parsed as Record<string, unknown>;
	const notString = Object.keys(env).filter((key) => typeof env[key] !== "string");
	if (notString.length) return `not a string: ${notString.join(", ")}`;
	const count = Number(env.GIT_CONFIG_COUNT);
	if (!Number.isInteger(count) || count < 1) return "GIT_CONFIG_COUNT is missing or not a positive integer";
	let hooksPath = false;
	for (let i = 0; i < count; i++) {
		for (const key of [`GIT_CONFIG_KEY_${i}`, `GIT_CONFIG_VALUE_${i}`]) {
			if (!Object.hasOwn(env, key)) return `missing ${key}`;
		}
		if (env[`GIT_CONFIG_KEY_${i}`] === "core.hooksPath") hooksPath = true;
	}
	if (!hooksPath) return "no GIT_CONFIG_KEY_<n> sets core.hooksPath";
	for (const [key, value] of Object.entries(env)) process.env[key] = value as string;
	return null;
}

export default function (pi: any) {
	const envError = loadEnv()?.replace(/\s+/g, " ");
	const envBlock = envError && `gantry: cannot load ${ENV} (${envError}); every bash call is blocked`;
	if (envBlock) console.error(envBlock);

	pi.on("tool_call", async (event: any, ctx: any) => {
		if (event.toolName !== "bash") return undefined;
		if (envBlock) return { block: true, reason: envBlock };
		const command = String(event.input.command ?? "");
		const { decision, reason } = verdict(command);
		if (decision === "allow") return undefined;
		if (decision === "deny") return { block: true, reason: `gantry: ${reason}` };
		if (!ctx.hasUI) return { block: true, reason: `gantry: would ask (${reason}); no screen to ask on` };
		const ok = await ctx.ui.confirm("gantry: run this command?", `${command}\n\n${reason}`);
		return ok ? undefined : { block: true, reason: "gantry: refused by the owner" };
	});
}
