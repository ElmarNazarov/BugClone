// SPDX-License-Identifier: Apache-2.0
/**
 * Starts tests/real-api/harness.py (the REAL bugclone_api app on an ephemeral loopback port) and talks to
 * its line-delimited JSON control channel. The interpreter is `uv run --no-sync python` from the
 * repository root (the uv workspace), or `BUGCLONE_TEST_PYTHON` when set.
 */
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { BugCloneClient } from "../../src/index.js";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, "..", "..", "..", "..");
const HARNESS = join(HERE, "harness.py");
export const GH_TOKEN_ENV = "BCTEST_TS_GH_TOKEN";

interface Pending {
  resolve: (value: unknown) => void;
  reject: (error: Error) => void;
}

export interface Started {
  live?: LiveApi;
  /** Set when the harness cannot run here (reported as a skipped suite, never as a pass). */
  skip?: string;
}

export class LiveApi {
  private nextId = 1;
  private readonly pending = new Map<number, Pending>();
  private readonly clients: BugCloneClient[] = [];

  private constructor(
    private readonly child: ChildProcessWithoutNullStreams,
    private readonly work: string,
    readonly url: string,
    readonly token: string,
    readonly ownerId: string,
    private readonly stderr: string[],
  ) {}

  static async start(): Promise<Started> {
    if (process.env["BUGCLONE_TS_REAL_API"] === "0") return { skip: "BUGCLONE_TS_REAL_API=0" };
    const work = await mkdtemp(join(tmpdir(), "bct-ts-"));
    const python = process.env["BUGCLONE_TEST_PYTHON"];
    const [command, args] = python ? [python, [HARNESS, work]] : ["uv", ["run", "--no-sync", "python", HARNESS, work]];
    const env: Record<string, string | undefined> = {
      ...process.env,
      BUGCLONE_HOME: join(work, "api-home"),
      PYTHONIOENCODING: "utf-8",
      PYTHONUNBUFFERED: "1",
      [GH_TOKEN_ENV]: "ghp_SyntheticTestToken000000000000000000",
    };
    for (const name of ["BUGCLONE_TOKEN", "BUGCLONE_API_URL", "BUGCLONE_ALLOW_INSECURE_HTTP"]) delete env[name];
    let child: ChildProcessWithoutNullStreams;
    try {
      child = spawn(command, args, { cwd: REPO, env, stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
    } catch (error) {
      await rm(work, { recursive: true, force: true });
      return { skip: `cannot start ${command}: ${String(error)}` };
    }
    const stderr: string[] = [];
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk: string) => {
      stderr.push(chunk);
      if (stderr.length > 200) stderr.shift();
    });
    const lines = createInterface({ input: child.stdout });
    const first = await new Promise<Record<string, unknown>>((done, fail) => {
      const timer = setTimeout(() => fail(new Error(`harness did not start in time:\n${stderr.join("")}`)), 120_000);
      child.once("error", (error: NodeJS.ErrnoException) => {
        clearTimeout(timer);
        if (error.code === "ENOENT") done({ ready: false, skip: `${command} is not installed` });
        else fail(error);
      });
      child.once("exit", (code) => {
        clearTimeout(timer);
        done({ ready: false, error: `harness exited with ${String(code)}:\n${stderr.join("")}` });
      });
      lines.once("line", (line) => {
        clearTimeout(timer);
        try {
          done(JSON.parse(line) as Record<string, unknown>);
        } catch {
          fail(new Error(`harness wrote a non-JSON line: ${line.slice(0, 200)}`));
        }
      });
    });
    if (first["ready"] !== true) {
      child.kill();
      await rm(work, { recursive: true, force: true });
      if (typeof first["skip"] === "string") return { skip: first["skip"] };
      throw new Error(`real-API harness failed: ${String(first["error"])}`);
    }
    const live = new LiveApi(
      child,
      work,
      String(first["url"]),
      String(first["token"]),
      String(first["owner_id"]),
      stderr,
    );
    lines.on("line", (line) => live.onLine(line));
    child.once("exit", () => {
      for (const waiter of live.pending.values()) waiter.reject(new Error("harness exited"));
      live.pending.clear();
    });
    return { live };
  }

  private onLine(line: string): void {
    let message: { id?: number; ok?: boolean; result?: unknown; error?: string };
    try {
      message = JSON.parse(line) as typeof message;
    } catch {
      return;
    }
    const waiter = message.id === undefined ? undefined : this.pending.get(message.id);
    if (!waiter || message.id === undefined) return;
    this.pending.delete(message.id);
    if (message.ok) waiter.resolve(message.result);
    else waiter.reject(new Error(`harness op failed: ${message.error ?? "unknown error"}`));
  }

  /** Run one control operation in the API process (worker progress through the API's own services). */
  op<T = unknown>(name: string, args: Record<string, unknown> = {}): Promise<T> {
    const id = this.nextId++;
    return new Promise<T>((done, fail) => {
      this.pending.set(id, { resolve: (value) => done(value as T), reject: fail });
      this.child.stdin.write(`${JSON.stringify({ id, op: name, ...args })}\n`);
    });
  }

  /** A client for the live API (the owner's bootstrap token unless `token` is given). */
  client(token?: string): BugCloneClient {
    const client = new BugCloneClient({
      baseUrl: this.url,
      token: token ?? this.token,
      retry: { maxRetries: 0 },
      timeoutMs: 30_000,
    });
    this.clients.push(client);
    return client;
  }

  completeRun(runId: string): Promise<void> {
    return this.op("complete_run", { run_id: runId });
  }

  async png(block?: [number, number, number, number]): Promise<Uint8Array> {
    const encoded = await this.op<string>("png", block ? { block } : {});
    return new Uint8Array(Buffer.from(encoded, "base64"));
  }

  diagnostics(): string {
    return this.stderr.join("").slice(-4000);
  }

  async stop(): Promise<void> {
    if (this.child.exitCode === null) {
      const exited = new Promise<void>((done) => this.child.once("exit", () => done()));
      await this.op("shutdown").catch(() => undefined);
      this.child.stdin.end();
      const timer = setTimeout(() => this.child.kill(), 15_000);
      await exited;
      clearTimeout(timer);
    }
    await rm(this.work, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
}
