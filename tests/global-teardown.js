import process from 'node:process';

export default async function globalTeardown() {
  // If developer already had a server running, don't stop it.
  if (process.env.__DOMINO_SERVER_ALREADY_RUNNING === '1' || process.env.__FELIX_SERVER_ALREADY_RUNNING === '1') return;

  const pid = Number(process.env.__DOMINO_SERVER_PID || process.env.__FELIX_SERVER_PID);
  if (!pid || Number.isNaN(pid)) return;

  try {
    process.kill(pid, 'SIGTERM');
  } catch {
    // ignore
  }

  // Give uvicorn a moment to exit gracefully.
  await new Promise((r) => setTimeout(r, 750));

  try {
    process.kill(pid, 0);
    // Still running
    process.kill(pid, 'SIGKILL');
  } catch {
    // already stopped
  }
}
