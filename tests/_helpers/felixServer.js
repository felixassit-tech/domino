import net from 'node:net';
import { spawn } from 'node:child_process';

function canConnect(host, port) {
  return new Promise((resolve) => {
    const socket = net.createConnection({ host, port });
    socket.on('connect', () => {
      socket.destroy();
      resolve(true);
    });
    socket.on('error', () => {
      resolve(false);
    });
  });
}

export async function waitForPort({ host, port, timeoutMs = 30_000, intervalMs = 200 }) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    // eslint-disable-next-line no-await-in-loop
    const ok = await canConnect(host, port);
    if (ok) return;
    // eslint-disable-next-line no-await-in-loop
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  throw new Error(`Timed out waiting for ${host}:${port} to accept connections`);
}

export function startFelixServer({ host = '127.0.0.1', port = 8000 } = {}) {
  // Use python from PATH/venv. If uvicorn isn't installed in the active env, this will fail fast.
  // Keep this minimal and deterministic: no --reload.
  const child = spawn(
    'python',
    ['-m', 'uvicorn', 'server.main:app', '--host', host, '--port', String(port)],
    {
      stdio: ['ignore', 'pipe', 'pipe'],
      env: {
        ...process.env,
        // Ensure Python finds the local package when launched from repo root
        PYTHONUNBUFFERED: '1',
        // Let the server know it's running under Playwright so it can reduce noisy logs
        // from optional integrations (LLM backends, embeddings, etc.).
        PLAYWRIGHT: '1',
        FELIX_TEST_MODE: '1',
      },
    },
  );

  // Surface server logs in Playwright output for debugging.
  child.stdout.on('data', (b) => process.stdout.write(`[felix] ${b.toString()}`));
  child.stderr.on('data', (b) => process.stderr.write(`[felix] ${b.toString()}`));

  return child;
}
