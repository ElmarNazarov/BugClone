import { AppError } from './errors.js';

/** Largest invoice total (in cents) the billing backend accepts. */
export const MAX_TOTAL_CENTS = 9_000_000_000_000;

/**
 * Compute invoice totals from line rows as returned by node-postgres
 * (bigint columns arrive as decimal strings, integer columns as numbers).
 */
export function computeInvoiceTotal(lines) {
  let subtotal = 0;
  let discount = 0;
  for (const line of lines) {
    const quantity = Number.parseInt(line.quantity, 10);
    const unitPrice = Number.parseInt(line.unit_price_cents, 10);
    const lineDiscount = Number.parseInt(line.discount_cents, 10);
    subtotal += quantity * unitPrice;
    discount += lineDiscount;
  }
  const total = subtotal - discount;
  if (!Number.isSafeInteger(total) || total > MAX_TOTAL_CENTS) {
    throw new AppError(500, 'TOTAL_OVERFLOW', 'invoice total is outside the supported range');
  }
  return {
    line_count: lines.length,
    subtotal_cents: subtotal,
    discount_cents: discount,
    total_cents: total,
  };
}

/** Parse a positive 32-bit integer path parameter; anything else is "not found". */
export function parseId(raw, what) {
  if (typeof raw !== 'string' || !/^[1-9][0-9]{0,9}$/.test(raw)) {
    throw new AppError(404, `${what.toUpperCase()}_NOT_FOUND`, `${what} not found`);
  }
  const value = Number.parseInt(raw, 10);
  if (value > 2147483647) {
    throw new AppError(404, `${what.toUpperCase()}_NOT_FOUND`, `${what} not found`);
  }
  return value;
}

const LINE_FIELDS = new Set(['description', 'quantity', 'unit_price_cents', 'discount_cents']);

/** Validate a new invoice line payload. discount_cents is optional and may be null. */
export function validateNewLine(body) {
  const errors = [];
  const isInt = (v) => Number.isSafeInteger(v);
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    throw new AppError(422, 'VALIDATION_FAILED', 'request body must be a JSON object');
  }
  if (Object.keys(body).some((key) => !LINE_FIELDS.has(key))) {
    throw new AppError(422, 'VALIDATION_FAILED', 'unknown fields in request body');
  }
  if (typeof body.description !== 'string' || body.description.length < 1 || body.description.length > 200) {
    errors.push('description');
  }
  if (!isInt(body.quantity) || body.quantity < 1 || body.quantity > 100000) errors.push('quantity');
  if (!isInt(body.unit_price_cents) || body.unit_price_cents < 0 || body.unit_price_cents > 100_000_000) {
    errors.push('unit_price_cents');
  }
  const hasDiscount = body.discount_cents !== undefined && body.discount_cents !== null;
  if (hasDiscount && (!isInt(body.discount_cents) || body.discount_cents < 0)) errors.push('discount_cents');
  if (errors.length > 0) {
    throw new AppError(422, 'VALIDATION_FAILED', `invalid fields: ${errors.join(', ')}`);
  }
  return {
    description: body.description,
    quantity: body.quantity,
    unit_price_cents: body.unit_price_cents,
    discount_cents: hasDiscount ? body.discount_cents : null,
  };
}
