-- Fictional schema used by the MySQL adapter tests (recorded introspection + Docker tests).
-- Covers: AUTO_INCREMENT, composite PK/FK, self-reference, nullable cycle, NOT NULL cycle,
-- generated columns, ENUM, JSON, CHECK constraints (parsed and unparsed), unique keys, trigger.
CREATE TABLE customers (
  id BIGINT NOT NULL AUTO_INCREMENT,
  email VARCHAR(190) NOT NULL,
  name VARCHAR(100) NOT NULL,
  region CHAR(2) NOT NULL DEFAULT 'EU',
  credit DECIMAL(12, 2) NOT NULL DEFAULT 0.00,
  vip TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  referred_by BIGINT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY customers_email_uq (email),
  CONSTRAINT customers_region_chk CHECK (region IN ('EU', 'US', 'AP')),
  CONSTRAINT customers_credit_chk CHECK (credit >= 0),
  CONSTRAINT customers_referred_fk FOREIGN KEY (referred_by) REFERENCES customers (id)
) ENGINE = InnoDB;

CREATE TABLE warehouses (
  region CHAR(2) NOT NULL,
  code VARCHAR(10) NOT NULL,
  name VARCHAR(200) NOT NULL,
  PRIMARY KEY (region, code),
  CONSTRAINT warehouses_code_upper CHECK (upper(code) = code)
) ENGINE = InnoDB;

CREATE TABLE orders (
  id INT NOT NULL AUTO_INCREMENT,
  customer_id BIGINT NOT NULL,
  status ENUM('new', 'paid', 'shipped', 'cancelled') NOT NULL DEFAULT 'new',
  warehouse_region CHAR(2) NULL,
  warehouse_code VARCHAR(10) NULL,
  ordered INT NOT NULL,
  shipped INT NOT NULL DEFAULT 0,
  note TEXT NULL,
  meta JSON NULL,
  placed_at TIMESTAMP NULL,
  PRIMARY KEY (id),
  CONSTRAINT orders_ordered_chk CHECK (ordered > 0),
  CONSTRAINT orders_shipped_chk CHECK (shipped <= ordered),
  CONSTRAINT orders_customer_fk FOREIGN KEY (customer_id) REFERENCES customers (id) ON DELETE CASCADE,
  CONSTRAINT orders_wh_fk FOREIGN KEY (warehouse_region, warehouse_code) REFERENCES warehouses (region, code)
) ENGINE = InnoDB;

CREATE TABLE order_items (
  order_id INT NOT NULL,
  line_no SMALLINT NOT NULL,
  sku VARCHAR(32) NOT NULL,
  quantity INT NOT NULL,
  unit_price DECIMAL(10, 2) NOT NULL,
  total DECIMAL(12, 2) GENERATED ALWAYS AS (quantity * unit_price) STORED,
  PRIMARY KEY (order_id, line_no),
  CONSTRAINT order_items_qty_chk CHECK (quantity BETWEEN 1 AND 1000),
  CONSTRAINT order_items_sku_chk CHECK (regexp_like(sku, '^[A-Z]{3}-[0-9]+$', 'c')),
  CONSTRAINT order_items_order_fk FOREIGN KEY (order_id) REFERENCES orders (id)
) ENGINE = InnoDB;

CREATE TABLE shipments (
  id BIGINT NOT NULL AUTO_INCREMENT,
  order_id INT NOT NULL,
  line_no SMALLINT NOT NULL,
  qty INT NOT NULL,
  carrier VARCHAR(10) NULL,
  PRIMARY KEY (id),
  CONSTRAINT shipments_carrier_chk CHECK (carrier IN ('dhl', 'ups')),
  CONSTRAINT shipments_item_fk FOREIGN KEY (order_id, line_no) REFERENCES order_items (order_id, line_no)
) ENGINE = InnoDB;

CREATE TABLE departments (
  id INT NOT NULL,
  name VARCHAR(100) NOT NULL,
  head_team_id INT NULL,
  PRIMARY KEY (id)
) ENGINE = InnoDB;

CREATE TABLE teams (
  id INT NOT NULL,
  department_id INT NOT NULL,
  label VARCHAR(100) NOT NULL,
  PRIMARY KEY (id),
  CONSTRAINT teams_department_fk FOREIGN KEY (department_id) REFERENCES departments (id)
) ENGINE = InnoDB;

ALTER TABLE departments ADD CONSTRAINT departments_head_team_fk FOREIGN KEY (head_team_id) REFERENCES teams (id);

CREATE TABLE ping (id INT NOT NULL PRIMARY KEY, pong_id INT NOT NULL) ENGINE = InnoDB;
CREATE TABLE pong (
  id INT NOT NULL PRIMARY KEY,
  ping_id INT NOT NULL,
  CONSTRAINT pong_ping_fk FOREIGN KEY (ping_id) REFERENCES ping (id)
) ENGINE = InnoDB;
ALTER TABLE ping ADD CONSTRAINT ping_pong_fk FOREIGN KEY (pong_id) REFERENCES pong (id);

CREATE TRIGGER orders_touch BEFORE UPDATE ON orders FOR EACH ROW SET NEW.note = NEW.note;
