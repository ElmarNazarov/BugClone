import assert from 'node:assert/strict';
import { test } from 'node:test';

import { AppError } from '../src/errors.js';
import { computeInvoiceTotal, parseId, validateNewLine } from '../src/invoices.js';

test('totals of lines with explicit discounts', () => {
  const totals = computeInvoiceTotal([
    { quantity: 2, unit_price_cents: '1250', discount_cents: '0' },
    { quantity: 1, unit_price_cents: '999', discount_cents: '100' },
  ]);
  assert.deepEqual(totals, { line_count: 2, subtotal_cents: 3499, discount_cents: 100, total_cents: 3399 });
});

test('an empty invoice totals zero', () => {
  assert.equal(computeInvoiceTotal([]).total_cents, 0);
});

test('totals beyond the supported range are rejected', () => {
  assert.throws(
    () => computeInvoiceTotal([{ quantity: 100000, unit_price_cents: '100000000', discount_cents: '0' }]),
    (err) => err instanceof AppError && err.code === 'TOTAL_OVERFLOW',
  );
});

test('ids must be positive 32-bit integers', () => {
  assert.equal(parseId('2077', 'invoice'), 2077);
  for (const bad of ['0', '-1', 'abc', '99999999999', '1e3']) {
    assert.throws(() => parseId(bad, 'invoice'), (err) => err.status === 404);
  }
});

test('new line validation keeps a missing discount as null', () => {
  const line = validateNewLine({ description: 'Fictional item', quantity: 1, unit_price_cents: 500 });
  assert.equal(line.discount_cents, null);
  assert.throws(() => validateNewLine({ description: '', quantity: 0 }), (err) => err.status === 422);
});
