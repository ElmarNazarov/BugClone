import { readFileSync } from 'node:fs';
import express from 'express';

import { AppError } from './errors.js';
import { computeInvoiceTotal, parseId, validateNewLine } from './invoices.js';
import { addLine, getInvoice, getLines, invoiceCurrency, listInvoices } from './repository.js';

const OPENAPI = JSON.parse(readFileSync(new URL('../openapi.json', import.meta.url), 'utf8'));
const STATUSES = new Set(['draft', 'issued', 'paid', 'void']);

function pageParam(raw, fallback, max) {
  if (raw === undefined) return fallback;
  if (typeof raw !== 'string' || !/^[0-9]{1,6}$/.test(raw)) {
    throw new AppError(422, 'VALIDATION_FAILED', 'invalid paging parameters');
  }
  return Math.min(Number.parseInt(raw, 10), max);
}

export function createApp(db) {
  const app = express();
  app.disable('x-powered-by');
  app.use(express.json({ limit: '16kb' }));

  app.get('/healthz', async (_req, res) => {
    await db.query('SELECT 1');
    res.json({ status: 'ok', database: 'ok' });
  });

  app.get('/openapi.json', (_req, res) => {
    res.json(OPENAPI);
  });

  app.get('/invoices', async (req, res) => {
    const status = req.query.status;
    if (status !== undefined && (typeof status !== 'string' || !STATUSES.has(status))) {
      throw new AppError(422, 'VALIDATION_FAILED', 'invalid status filter');
    }
    const limit = Math.max(pageParam(req.query.limit, 50, 200), 1);
    const offset = pageParam(req.query.offset, 0, 1_000_000);
    res.json(await listInvoices(db, { status, limit, offset }));
  });

  app.get('/invoices/:id', async (req, res) => {
    res.json(await getInvoice(db, parseId(req.params.id, 'invoice')));
  });

  app.get('/invoices/:id/total', async (req, res) => {
    const id = parseId(req.params.id, 'invoice');
    const currency = await invoiceCurrency(db, id);
    const totals = computeInvoiceTotal(await getLines(db, id));
    res.json({ invoice_id: id, currency, ...totals });
  });

  app.post('/invoices/:id/lines', async (req, res) => {
    const id = parseId(req.params.id, 'invoice');
    const line = validateNewLine(req.body);
    res.status(201).json(await addLine(db, id, line));
  });

  app.use((_req, _res, next) => next(new AppError(404, 'NOT_FOUND', 'route not found')));

  // eslint-disable-next-line no-unused-vars
  app.use((err, _req, res, _next) => {
    if (err instanceof AppError) {
      res.status(err.status).json({ error: { code: err.code, message: err.message } });
      return;
    }
    if (err?.type === 'entity.parse.failed' || err?.type === 'entity.too.large') {
      res.status(400).json({ error: { code: 'INVALID_JSON', message: 'request body is not acceptable JSON' } });
      return;
    }
    if (err?.code === 'ECONNREFUSED' || err?.code === '57P01' || err?.code === 'ETIMEDOUT') {
      res.status(503).json({ error: { code: 'DATABASE_UNAVAILABLE', message: 'database unavailable' } });
      return;
    }
    console.error(`unhandled error: ${err?.name ?? 'Error'}`);
    res.status(500).json({ error: { code: 'INTERNAL', message: 'internal error' } });
  });

  return app;
}
