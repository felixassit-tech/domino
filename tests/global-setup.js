import fs from 'node:fs';
import path from 'node:path';
import { waitForPort, startFelixServer } from './_helpers/felixServer.js';

export default async function globalSetup() {
  const host = process.env.FELIX_HOST || '127.0.0.1';
  const port = Number(process.env.FELIX_PORT || 8000);

  // If a server is already running (e.g., developer launched it), don't spawn another.
  try {
    await waitForPort({ host, port, timeoutMs: 1500, intervalMs: 150 });
    process.env.__FELIX_SERVER_ALREADY_RUNNING = '1';
    return;
  } catch {
    // Continue to spawn.
  }

  // Keep auth sessions stable for UI tests.
  // If this file is corrupted, Felix can still start (we hardened loader), but this reduces noise.
  const sessionsPath = path.join(process.cwd(), 'data', 'sessions.json');
  try {
    if (fs.existsSync(sessionsPath)) fs.unlinkSync(sessionsPath);
  } catch {
    // Ignore.
  }

  const child = startFelixServer({ host, port });

  // Persist PID so teardown can reliably stop it.
  process.env.__FELIX_SERVER_PID = String(child.pid);

  await waitForPort({ host, port, timeoutMs: 45_000, intervalMs: 250 });
}
