import pg from 'pg';

/** Connection pool from discrete env vars; the password is runtime-injected and never logged. */
export function createPool(env = process.env) {
  return new pg.Pool({
    host: env.DB_HOST ?? 'db',
    port: Number.parseInt(env.DB_PORT ?? '5432', 10),
    database: env.DB_NAME ?? 'invoices',
    user: env.DB_USER ?? 'invoices',
    password: env.POSTGRES_PASSWORD || undefined,
    max: 10,
    connectionTimeoutMillis: 5000,
    idleTimeoutMillis: 30000,
    application_name: 'demo-api',
  });
}
