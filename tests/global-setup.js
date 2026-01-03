import fs from 'node:fs';
import path from 'node:path';
import { waitForPort, startDominoServer } from './_helpers/dominoServer.js';

async function findFreePort(host = '127.0.0.1') {
  // Prefer the requested port if free; otherwise choose an ephemeral port.
  const net = await import('node:net');

  const pick = (port) => new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen({ host, port }, () => {
      const addr = srv.address();
      const p = typeof addr === 'object' && addr ? addr.port : port;
      srv.close(() => resolve(p));
    });
  });

  // If caller requested a specific port, validate it first.
  const requested = Number(process.env.DOMINO_PORT || process.env.FELIX_PORT || 8000);
  try {
    return await pick(requested);
  } catch {
    // Fall back.
  }

  return pick(0);
}

export default async function globalSetup() {
  const host = process.env.DOMINO_HOST || process.env.FELIX_HOST || '127.0.0.1';
  const port = await findFreePort(host);

  // Ensure the rest of the test harness uses the chosen port.
  process.env.DOMINO_PORT = String(port);
  process.env.DOMINO_BASE_URL = process.env.DOMINO_BASE_URL || `http://localhost:${port}`;
  // Back-compat for older harness code.
  process.env.FELIX_PORT = process.env.FELIX_PORT || String(port);
  process.env.FELIX_BASE_URL = process.env.FELIX_BASE_URL || process.env.DOMINO_BASE_URL;

  // If a server is already running (e.g., developer launched it), don't spawn another.
  try {
    await waitForPort({ host, port, timeoutMs: 1500, intervalMs: 150 });
    process.env.__DOMINO_SERVER_ALREADY_RUNNING = '1';
    process.env.__FELIX_SERVER_ALREADY_RUNNING = '1';
    return;
  } catch {
    // Continue to spawn.
  }

  // Keep auth sessions stable for UI tests.
  // If this file is corrupted, Domino can still start (we hardened loader), but this reduces noise.
  const sessionsPath = path.join(process.cwd(), 'data', 'sessions.json');
  try {
    if (fs.existsSync(sessionsPath)) fs.unlinkSync(sessionsPath);
  } catch {
    // Ignore.
  }

  const child = startDominoServer({ host, port });

  // Persist PID so teardown can reliably stop it.
  process.env.__DOMINO_SERVER_PID = String(child.pid);
  process.env.__FELIX_SERVER_PID = String(child.pid);

  await waitForPort({ host, port, timeoutMs: 45_000, intervalMs: 250 });
}
