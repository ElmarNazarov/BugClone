-- BugClone fixture load script (engine: postgresql)
-- schema_hash: sha256:244e01d7dce972ae393a98cdd44a792b1052ec93c9b864106289f2f30742fca1
-- rows: 18; tables: 5
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
INSERT INTO "public"."products" ("id", "sku", "name") VALUES
  (7, 'SKU-0007', 'Frost Crate 07'),
  (17, 'SKU-0017', 'Brisk Basket 17'),
  (25, 'SKU-0025', 'Juniper Kettle 25'),
  (28, 'SKU-0028', 'Juniper Tile 28'),
  (39, 'SKU-0039', 'Granite Lantern 39'),
  (40, 'SKU-0040', 'Amber Basket 40');
INSERT INTO "public"."orders" ("id", "product_id", "quantity", "status", "placed_on") VALUES
  (4031, 17, 4, 'placed', '2026-11-07'),
  (4045, 39, 3, 'placed', '2026-11-09'),
  (4052, 7, 3, 'placed', '2026-11-10'),
  (4071, 17, 5, 'placed', '2026-11-13'),
  (4158, 25, 5, 'placed', '2026-11-28'),
  (4172, 28, 2, 'placed', '2026-11-30'),
  (4219, 40, 1, 'placed', '2026-12-08');
INSERT INTO "public"."outbox_events" ("id", "event_id", "order_id", "event_type", "status", "publish_attempts", "relay_fault") VALUES
  (52, 'evt-4052', 4052, 'order_placed', 'published', 1, 'none'),
  (71, 'evt-4071', 4071, 'order_placed', 'pending', 0, 'confirm_lost'),
  (219, 'evt-4219', 4219, 'order_placed', 'published', 1, 'none');
INSERT INTO "public"."stock_items" ("product_id", "on_hand", "reserved") VALUES
  (17, 10, 4);
INSERT INTO "public"."stock_reservations" ("id", "event_id", "order_id", "product_id", "quantity") VALUES
  ('rsv-00045', 'evt-4045', 4045, 39, 3);
