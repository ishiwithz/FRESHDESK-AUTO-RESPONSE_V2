-- Step 3 of 3. Run as the "kb" role, connected to the "kb" database:
--   psql -U kb -d kb -v ON_ERROR_STOP=1 -f 03_schema.sql
-- Every table and index of Alembic migration 0001 (docs/design.md section 7), with no data,
-- then stamps Alembic at 0001 so later changes apply with: uv run alembic upgrade head
-- Run it once on an empty database. The extensions are created by 02_extensions.sql.
-- Keep this file identical to migrations/versions/0001_initial_schema.py (a test checks it).

CREATE TABLE modules (
  code  text PRIMARY KEY,
  name  text NOT NULL
);

CREATE TABLE kb_documents (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_type   text NOT NULL CHECK (source_type IN ('guide','ticket')),
  source_id     text NOT NULL,             -- guide file name, or Freshdesk ticket ID
  version       int  NOT NULL DEFAULT 1,
  title         text NOT NULL,
  module_code   text REFERENCES modules(code),
  company_id    bigint,                    -- Freshdesk company; NULL for guides
  content_hash  text NOT NULL,             -- guides: file SHA-256; tickets: cleaned description + public replies
  status        text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active','inactive','skipped','held')),
  status_reason text,                      -- 'reopened','merged','spam','deleted','age_limit','not_useful','leak_check','superseded','file_removed'
  metadata      jsonb NOT NULL DEFAULT '{}',
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_type, source_id, version)
);
CREATE UNIQUE INDEX kb_documents_one_active
  ON kb_documents (source_type, source_id) WHERE status = 'active';

CREATE TABLE kb_chunks (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  document_id     uuid NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
  chunk_index     int  NOT NULL,
  chunk_type      text NOT NULL CHECK (chunk_type IN ('section','error_messages','table_rows','ticket')),
  heading_path    text,
  section_number  text,
  page_from       int,
  page_to         int,
  embed_text      text NOT NULL,
  content         text NOT NULL,
  module_code     text,
  company_id      bigint,
  closed_at       date,                    -- tickets only; drives the 5-year limit
  is_active       boolean NOT NULL DEFAULT true,
  embedding       vector(1024) NOT NULL,
  embedding_model text NOT NULL,           -- e.g. 'text-embedding-3-large@1024'
  tsv             tsvector GENERATED ALWAYS AS
                  (to_tsvector('english', coalesce(heading_path,'') || ' ' || content)) STORED,
  metadata        jsonb NOT NULL DEFAULT '{}',
  UNIQUE (document_id, chunk_index)
);
CREATE INDEX kb_chunks_embedding ON kb_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX kb_chunks_tsv       ON kb_chunks USING gin (tsv);
CREATE INDEX kb_chunks_filter    ON kb_chunks (module_code, company_id) WHERE is_active;

CREATE TABLE kb_images (
  image_hash   text PRIMARY KEY,
  kind         text NOT NULL CHECK (kind IN ('screenshot','icon','decorative')),
  description  text,
  file_path    text NOT NULL,
  model        text,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE kb_chunk_images (
  chunk_id    uuid REFERENCES kb_chunks(id) ON DELETE CASCADE,
  image_hash  text REFERENCES kb_images(image_hash),
  position    int NOT NULL,
  PRIMARY KEY (chunk_id, image_hash, position)
);

CREATE TABLE kb_document_links (
  from_document uuid REFERENCES kb_documents(id) ON DELETE CASCADE,
  target_code   text NOT NULL,
  link_text     text,
  PRIMARY KEY (from_document, target_code)
);

CREATE TABLE sync_state (
  name        text PRIMARY KEY,            -- 'freshdesk_daily'
  watermark   timestamptz,
  cursor      jsonb,                       -- {"last_completed_day": "2026-10-06"}
  updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ingestion_runs (
  id           bigserial PRIMARY KEY,
  service      text NOT NULL,              -- 'guide','ticket'
  mode         text NOT NULL,              -- 'scan','daily','day','cleanup','backfill'
  started_at   timestamptz NOT NULL DEFAULT now(),
  finished_at  timestamptz,
  status       text NOT NULL DEFAULT 'running',
  stats        jsonb NOT NULL DEFAULT '{}',
  error        text
);
CREATE TABLE ingestion_items (
  run_id       bigint REFERENCES ingestion_runs(id),
  source_type  text NOT NULL,
  source_id    text NOT NULL,
  outcome      text NOT NULL,              -- 'indexed','unchanged','skipped','held','inactivated','failed'
  detail       text,
  PRIMARY KEY (run_id, source_type, source_id)
);

-- Alembic bookkeeping: tells "alembic upgrade head" that migration 0001 is already applied.
CREATE TABLE alembic_version (
  version_num varchar(32) NOT NULL,
  CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);
INSERT INTO alembic_version VALUES ('0001');
