import { createApp } from './app.js';
import { createPool } from './db.js';

const port = Number.parseInt(process.env.PORT ?? '3000', 10);
const pool = createPool();
const server = createApp(pool).listen(port, '0.0.0.0', () => {
  console.log(`demo-api listening on :${port}`);
});

function shutdown() {
  server.close(() => {
    pool.end().finally(() => process.exit(0));
  });
  setTimeout(() => process.exit(1), 10000).unref();
}

process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
