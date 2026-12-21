/**
 * A plain Node agent governed by Reinly. Without REINLY_BASE_URL it uses the built-in mock
 * server (reads allowed, deletes need a human, and "a human" approves after a second).
 *
 *     npx tsx examples/plain-agent.ts
 */
import { mkdtemp, readFile, rm, writeFile, mkdir } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { GovernanceUnavailable, Reinly, actions, ActionRejected, rejectionMessage } from "../src/index.js";
import { MockReinlyServer } from "../src/testing.js";

export async function main(): Promise<void> {
  const workspace = await mkdtemp(join(tmpdir(), "reinly-ts-"));
  await writeFile(join(workspace, "notes.txt"), "remember to ship\n");
  await mkdir(join(workspace, "build"));

  let server: MockReinlyServer | null = null;
  let reinly: Reinly;
  if (process.env["REINLY_BASE_URL"]) {
    reinly = Reinly.fromEnv({ enforcement: "advisory" });
  } else {
    server = await new MockReinlyServer({ decide: (a) => (a["type"] === "file_delete" ? "approval" : "allow") }).start();
    reinly = new Reinly({ baseUrl: server.url, apiKey: server.apiKey, environment: "local", enforcement: "advisory" });
    const mock = server;
    void mock.pendingAction(10_000).then((id) => {
      console.log("  (a human approves it in the dashboard)");
      mock.approve(id);
    });
  }

  const readFileTool = reinly.governed(
    (name: string) => actions.fileRead("workspace", name),
    (name: string) => readFile(join(workspace, name), "utf8"),
    { name: "read_file" },
  );
  const deleteDir = reinly.governed(
    (name: string) => actions.fileDelete("workspace", name, { recursive: true }),
    async (name: string) => {
      await rm(join(workspace, name), { recursive: true });
      return `deleted ${name}`;
    },
    { name: "delete_dir" },
  );

  try {
    console.log(await readFileTool("notes.txt"));
    console.log(await deleteDir("build"));
  } catch (error) {
    if (error instanceof ActionRejected) console.log(rejectionMessage(error));
    else if (error instanceof GovernanceUnavailable) console.log("Reinly is unavailable; stopping.");
    else throw error;
  } finally {
    reinly.close();
    await server?.stop();
  }
}

if (import.meta.url === `file://${process.argv[1]}`) await main();
