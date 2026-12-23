-- Demo events schema: an order service and an inventory service that share one PostgreSQL instance
-- (fictional data only). Business rules such as "an event is applied once" and "reserved <= on_hand" are
-- enforced by the services, not by constraints, exactly like many real systems.

CREATE TABLE public.products (
    id integer NOT NULL,
    sku text NOT NULL,
    name text NOT NULL,
    CONSTRAINT products_pkey PRIMARY KEY (id),
    CONSTRAINT products_sku_key UNIQUE (sku)
);

-- order service ------------------------------------------------------------------------------------
CREATE TABLE public.orders (
    id integer NOT NULL,
    product_id integer NOT NULL,
    quantity integer NOT NULL,
    status text NOT NULL,
    placed_on date NOT NULL,
    CONSTRAINT orders_pkey PRIMARY KEY (id),
    CONSTRAINT orders_product_id_fkey FOREIGN KEY (product_id) REFERENCES public.products (id),
    CONSTRAINT orders_quantity_check CHECK (quantity > 0),
    CONSTRAINT orders_status_check CHECK (status IN ('placed', 'cancelled'))
);

-- Transactional outbox of the order service: one row per order_placed event, published at least once.
CREATE TABLE public.outbox_events (
    id integer NOT NULL,
    event_id text NOT NULL,
    order_id integer NOT NULL,
    event_type text NOT NULL,
    status text NOT NULL,
    publish_attempts integer NOT NULL DEFAULT 0,
    CONSTRAINT outbox_events_pkey PRIMARY KEY (id),
    CONSTRAINT outbox_events_event_id_key UNIQUE (event_id),
    CONSTRAINT outbox_events_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.orders (id),
    CONSTRAINT outbox_events_event_type_check CHECK (event_type IN ('order_placed')),
    CONSTRAINT outbox_events_status_check CHECK (status IN ('pending', 'published')),
    CONSTRAINT outbox_events_publish_attempts_check CHECK (publish_attempts >= 0)
);

-- inventory service --------------------------------------------------------------------------------
CREATE TABLE public.stock_items (
    product_id integer NOT NULL,
    on_hand integer NOT NULL,
    reserved integer NOT NULL DEFAULT 0,
    CONSTRAINT stock_items_pkey PRIMARY KEY (product_id),
    CONSTRAINT stock_items_product_id_fkey FOREIGN KEY (product_id) REFERENCES public.products (id),
    CONSTRAINT stock_items_on_hand_check CHECK (on_hand >= 0),
    CONSTRAINT stock_items_reserved_check CHECK (reserved >= 0)
);

-- One row per applied order_placed event (event_id is the event's stable id; no unique constraint).
CREATE TABLE public.stock_reservations (
    id text NOT NULL,
    event_id text NOT NULL,
    order_id integer NOT NULL,
    product_id integer NOT NULL,
    quantity integer NOT NULL,
    CONSTRAINT stock_reservations_pkey PRIMARY KEY (id),
    CONSTRAINT stock_reservations_product_id_fkey FOREIGN KEY (product_id) REFERENCES public.products (id),
    CONSTRAINT stock_reservations_quantity_check CHECK (quantity > 0)
);

CREATE INDEX stock_reservations_event_id_idx ON public.stock_reservations (event_id);
