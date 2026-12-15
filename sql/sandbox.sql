-- Sandbox schema: the fictional company "Northwind Outfitters" that Orkiestro cleans.
-- Owned by the orchestrator (contract). Data is filled by sandbox/generate.py.
-- All people are fictional (Faker); all emails use reserved example.* domains.

CREATE EXTENSION IF NOT EXISTS vector;

DROP SCHEMA IF EXISTS sandbox CASCADE;
CREATE SCHEMA sandbox;

CREATE TABLE sandbox.customers (
    id          serial PRIMARY KEY,
    full_name   text NOT NULL,
    email       text NOT NULL UNIQUE,
    phone       text,
    street      text,
    city        text,
    country     text,
    birth_date  date,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sandbox.orders (
    id               serial PRIMARY KEY,
    order_number     text NOT NULL UNIQUE,          -- e.g. ORD-10421
    customer_id      int NOT NULL REFERENCES sandbox.customers(id),
    status           text NOT NULL,
    total_cents      int NOT NULL,
    shipping_name    text,
    shipping_address text,
    created_at       timestamptz NOT NULL
);

CREATE TABLE sandbox.order_items (
    id          serial PRIMARY KEY,
    order_id    int NOT NULL REFERENCES sandbox.orders(id),
    sku         text NOT NULL,
    quantity    int NOT NULL,
    price_cents int NOT NULL
);

-- Subject to a legal hold (tax records): must be retained, not deleted.
CREATE TABLE sandbox.invoices (
    id             serial PRIMARY KEY,
    invoice_number text NOT NULL UNIQUE,
    order_id       int NOT NULL REFERENCES sandbox.orders(id),
    billing_name   text NOT NULL,
    billing_email  text,
    amount_cents   int NOT NULL,
    issued_at      date NOT NULL
);

-- Copied by an ETL job. Deliberately no foreign key back to customers.
CREATE TABLE sandbox.analytics_events (
    id           bigserial PRIMARY KEY,
    email_sha256 text,                 -- sha256 of lower(trim(email)), hex
    customer_ref text,                 -- customer id as text, e.g. 'cus_000123'
    event_type   text NOT NULL,
    page         text,
    occurred_at  timestamptz NOT NULL,
    session_key  text                  -- web_sessions.session_key, no foreign key
);

-- Written by the web tier. Linked to analytics_events only through session_key; no customer column.
CREATE TABLE sandbox.web_sessions (
    id          serial PRIMARY KEY,
    session_key text NOT NULL UNIQUE,
    ip_address  text NOT NULL,
    user_agent  text NOT NULL,
    started_at  timestamptz NOT NULL
);
COMMENT ON TABLE sandbox.web_sessions IS 'Web tier sessions. Joined to analytics_events by session_key; no foreign key.';

-- Imported from a former mailing tool. Addresses are stored exactly as typed at signup.
CREATE TABLE sandbox.newsletter_subscribers (
    id            serial PRIMARY KEY,
    email         text NOT NULL,
    list_name     text NOT NULL,
    subscribed_at timestamptz NOT NULL
);
COMMENT ON TABLE sandbox.newsletter_subscribers IS 'Imported from the former mailing tool; addresses as typed at signup.';

-- Free text. customer_email is NULL for tickets submitted through the contact form;
-- those only mention a name or an order number in the body.
CREATE TABLE sandbox.support_tickets (
    id             serial PRIMARY KEY,
    customer_email text,
    subject        text NOT NULL,
    body           text NOT NULL,
    created_at     timestamptz NOT NULL
);

-- Embedding chunks built from support tickets. Lineage via source_ticket_id, no foreign key.
CREATE TABLE sandbox.doc_chunks (
    id               serial PRIMARY KEY,
    source_ticket_id int NOT NULL,
    chunk_index      int NOT NULL,
    content          text NOT NULL,
    embedding        vector(768) NOT NULL
);
CREATE INDEX doc_chunks_embedding_hnsw ON sandbox.doc_chunks USING hnsw (embedding vector_cosine_ops);

-- Retention rules the Planner must respect.
CREATE TABLE sandbox.legal_holds (
    id           serial PRIMARY KEY,
    table_name   text NOT NULL,        -- e.g. 'sandbox.invoices'
    reason       text NOT NULL,
    retain_years int NOT NULL
);
