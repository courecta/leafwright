// Daemon entry point — facade over ProjectSync + Manager.

import { ProjectSync } from "./project_sync.js";
import type { DaemonConfig } from "./project_sync.js";

export { ProjectSync } from "./project_sync.js";
export type { DaemonConfig, DocStatus } from "./project_sync.js";
export { daemonize, stop, status, tailLog, pidFile, logFile } from "./manager.js";

export async function startDaemon(config: DaemonConfig): Promise<ProjectSync> {
  const sync = new ProjectSync(config);
  await sync.start();
  return sync;
}
