-- Demo data-only scenario (sales reporting). Fictional data only.

CREATE TABLE public.customers (
    id integer NOT NULL,
    name text NOT NULL,
    segment text NOT NULL,
    CONSTRAINT customers_pkey PRIMARY KEY (id),
    CONSTRAINT customers_segment_check CHECK (segment IN ('retail', 'wholesale', 'online'))
);

CREATE TABLE public.orders (
    id integer NOT NULL,
    customer_id integer NOT NULL,
    order_date date NOT NULL,
    total_cents bigint NOT NULL,
    status text NOT NULL,
    CONSTRAINT orders_pkey PRIMARY KEY (id),
    CONSTRAINT orders_customer_id_fkey FOREIGN KEY (customer_id) REFERENCES public.customers (id),
    CONSTRAINT orders_total_cents_check CHECK (total_cents >= 0),
    CONSTRAINT orders_status_check CHECK (status IN ('pending', 'paid', 'refunded'))
);

CREATE TABLE public.payments (
    id integer NOT NULL,
    order_id integer NOT NULL,
    amount_cents bigint NOT NULL,
    method text NOT NULL,
    paid_at timestamptz NOT NULL,
    CONSTRAINT payments_pkey PRIMARY KEY (id),
    CONSTRAINT payments_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.orders (id),
    CONSTRAINT payments_amount_cents_check CHECK (amount_cents > 0),
    CONSTRAINT payments_method_check CHECK (method IN ('card', 'transfer', 'voucher'))
);

CREATE INDEX orders_customer_id_idx ON public.orders (customer_id);
CREATE INDEX payments_order_id_idx ON public.payments (order_id);
