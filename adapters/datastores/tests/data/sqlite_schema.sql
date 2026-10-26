-- Fictional schema used by the SQLite adapter tests.
-- Covers: rowid alias + AUTOINCREMENT, composite PK/FK, self-reference, deferrable cycle,
-- non-deferrable NOT NULL cycle (still loadable with defer_foreign_keys), generated columns,
-- named and unnamed CHECKs (parsed and unparsed), unique and partial unique index, trigger.
CREATE TABLE customers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL UNIQUE,
  name VARCHAR(100) NOT NULL CHECK (length(name) >= 1),
  region CHAR(2) NOT NULL DEFAULT 'EU' CONSTRAINT customers_region_chk CHECK (region IN ('EU', 'US', 'AP')),
  credit NUMERIC(12, 2) NOT NULL DEFAULT 0 CHECK (credit >= 0),
  vip BOOLEAN NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  referred_by INTEGER REFERENCES customers (id)
);

CREATE TABLE warehouses (
  region CHAR(2) NOT NULL,
  code VARCHAR(10) NOT NULL,
  name TEXT NOT NULL,
  manager_id INTEGER REFERENCES employees (id) DEFERRABLE INITIALLY DEFERRED,
  PRIMARY KEY (region, code),
  CONSTRAINT warehouses_code_upper CHECK (upper(code) = code)
);

CREATE TABLE employees (
  id INTEGER PRIMARY KEY,
  warehouse_region CHAR(2) NOT NULL,
  warehouse_code VARCHAR(10) NOT NULL,
  manager_id INTEGER REFERENCES employees (id),
  CONSTRAINT employees_warehouse_fk FOREIGN KEY (warehouse_region, warehouse_code)
    REFERENCES warehouses (region, code) DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE orders (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers (id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'paid', 'shipped', 'cancelled')),
  ordered INTEGER NOT NULL CHECK (ordered > 0),
  shipped INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  meta JSON,
  external_ref UUID,
  CONSTRAINT orders_shipped_le_ordered CHECK (shipped <= ordered)
);

CREATE UNIQUE INDEX orders_external_ref_uq ON orders (external_ref) WHERE external_ref IS NOT NULL;

CREATE TABLE order_items (
  order_id INTEGER NOT NULL REFERENCES orders (id),
  line_no INTEGER NOT NULL,
  sku TEXT NOT NULL CHECK (sku GLOB '[A-Z][A-Z][A-Z]-[0-9]*'),
  quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 1000),
  unit_price REAL NOT NULL CHECK (unit_price >= 0),
  total REAL GENERATED ALWAYS AS (quantity * unit_price) STORED,
  PRIMARY KEY (order_id, line_no)
);

CREATE TABLE shipments (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL,
  line_no INTEGER NOT NULL,
  qty INTEGER NOT NULL,
  payload BLOB,
  CONSTRAINT shipments_item_fk FOREIGN KEY (order_id, line_no) REFERENCES order_items (order_id, line_no)
);

CREATE TABLE ping (id INTEGER PRIMARY KEY, pong_id INTEGER NOT NULL REFERENCES pong (id));
CREATE TABLE pong (id INTEGER PRIMARY KEY, ping_id INTEGER NOT NULL REFERENCES ping (id));

CREATE TRIGGER orders_touch AFTER UPDATE ON orders BEGIN SELECT 1; END;
