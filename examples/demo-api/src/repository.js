import { AppError, notFound } from './errors.js';

const COUNT_SQL = 'SELECT COUNT(*)::int AS n FROM invoices WHERE ($1::text IS NULL OR status = $1::text)';
const LIST_SQL = `
  SELECT id, number, customer_id, to_char(issued_on, 'YYYY-MM-DD') AS issued_on, currency, status
    FROM invoices
   WHERE ($1::text IS NULL OR status = $1::text)
   ORDER BY id LIMIT $2 OFFSET $3`;
const HEAD_SQL = `
  SELECT i.id, i.number, i.customer_id, c.name AS customer_name,
         to_char(i.issued_on, 'YYYY-MM-DD') AS issued_on, i.currency, i.status
    FROM invoices i JOIN customers c ON c.id = i.customer_id
   WHERE i.id = $1`;
const LINES_SQL = `
  SELECT id, line_no, description, quantity, unit_price_cents, discount_cents
    FROM invoice_lines WHERE invoice_id = $1 ORDER BY line_no`;
const INSERT_LINE_SQL = `
  INSERT INTO invoice_lines (invoice_id, line_no, description, quantity, unit_price_cents, discount_cents)
  VALUES ($1, (SELECT COALESCE(MAX(line_no), 0) + 1 FROM invoice_lines WHERE invoice_id = $1), $2, $3, $4, $5)
  RETURNING id, line_no, description, quantity, unit_price_cents, discount_cents`;

export async function listInvoices(db, { status, limit, offset }) {
  const total = await db.query(COUNT_SQL, [status ?? null]);
  const rows = await db.query(LIST_SQL, [status ?? null, limit, offset]);
  return { items: rows.rows, total: total.rows[0].n, limit, offset };
}

export async function getLines(db, invoiceId) {
  const result = await db.query(LINES_SQL, [invoiceId]);
  return result.rows;
}

export async function getInvoice(db, id) {
  const head = await db.query(HEAD_SQL, [id]);
  if (head.rowCount === 0) throw notFound('invoice');
  const lines = await getLines(db, id);
  return { ...head.rows[0], lines };
}

export async function invoiceCurrency(db, id) {
  const result = await db.query('SELECT currency FROM invoices WHERE id = $1', [id]);
  if (result.rowCount === 0) throw notFound('invoice');
  return result.rows[0].currency;
}

export async function addLine(db, invoiceId, line) {
  const client = await db.connect();
  try {
    await client.query('BEGIN');
    const invoice = await client.query('SELECT status FROM invoices WHERE id = $1 FOR UPDATE', [invoiceId]);
    if (invoice.rowCount === 0) throw notFound('invoice');
    if (invoice.rows[0].status !== 'draft') {
      throw new AppError(409, 'INVOICE_NOT_DRAFT', 'lines can only be added to draft invoices');
    }
    const inserted = await client.query(INSERT_LINE_SQL, [
      invoiceId,
      line.description,
      line.quantity,
      line.unit_price_cents,
      line.discount_cents,
    ]);
    await client.query('COMMIT');
    return inserted.rows[0];
  } catch (err) {
    await client.query('ROLLBACK');
    throw err;
  } finally {
    client.release();
  }
}
