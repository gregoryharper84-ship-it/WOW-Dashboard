-- WOW-V2-CAPPER-MIN-001: isolated research storage candidate.
-- NOT a production migration. Run only on a disposable database until reviewed.
-- Fresh install only: fail on collisions; never replace an existing schema/role.
CREATE ROLE wow_capper_research_issuer NOLOGIN NOBYPASSRLS;
CREATE ROLE wow_capper_research_ingest NOLOGIN NOBYPASSRLS;
CREATE ROLE wow_capper_research_reader NOLOGIN NOBYPASSRLS;
CREATE SCHEMA capper_research;
REVOKE ALL ON SCHEMA capper_research FROM PUBLIC;
GRANT USAGE ON SCHEMA capper_research TO
  wow_capper_research_issuer, wow_capper_research_ingest, wow_capper_research_reader;

CREATE DOMAIN capper_research.digest AS text CHECK (VALUE ~ '^[0-9a-f]{64}$');
CREATE DOMAIN capper_research.source_key AS text CHECK (VALUE ~ '^src_[a-f0-9]{16,64}$');
CREATE DOMAIN capper_research.record_key AS text CHECK (VALUE ~ '^rec_[a-f0-9]{16,64}$');
CREATE DOMAIN capper_research.token AS text CHECK (VALUE ~ '^[A-Za-z0-9_.:-]{1,96}$');
CREATE DOMAIN capper_research.finite_value AS numeric CHECK
  (VALUE BETWEEN -1000000000 AND 1000000000 AND scale(VALUE) <= 12);

-- Issuer-only authorization receipts. Actual authority/issuer verification is
-- an upstream integration gate; the caller cannot supply its own receipt.
CREATE TABLE capper_research.scope_receipts (
  scope_digest capper_research.digest PRIMARY KEY,
  source_id capper_research.source_key NOT NULL,
  mapping_version capper_research.token NOT NULL,
  purpose text NOT NULL CHECK (purpose IN ('RESEARCH','TRAINING')),
  UNIQUE (scope_digest, source_id, mapping_version, purpose)
);
CREATE TABLE capper_research.scope_revocations (
  scope_digest capper_research.digest PRIMARY KEY REFERENCES capper_research.scope_receipts,
  revoked_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Structured data only. Exact event/participant/market vocabularies and
-- cryptographic source/availability attestation must be validated by the issuer
-- before insertion; token shape alone is not a trusted registry.
CREATE TABLE capper_research.verified_captures (
  record_id capper_research.record_key PRIMARY KEY,
  source_id capper_research.source_key NOT NULL,
  mapping_version capper_research.token NOT NULL,
  slip_id text NOT NULL CHECK (slip_id ~ '^slip_[a-f0-9]{16,64}$'),
  leg_id text NOT NULL CHECK (leg_id ~ '^leg_[a-f0-9]{16,64}$'),
  revision integer NOT NULL CHECK (revision >= 0),
  platform capper_research.token NOT NULL,
  sport capper_research.token NOT NULL,
  event_id capper_research.token NOT NULL,
  player_id capper_research.token NOT NULL,
  market capper_research.token NOT NULL,
  period capper_research.token NOT NULL,
  game_date date NOT NULL,
  posted_at timestamptz NOT NULL,
  captured_at timestamptz NOT NULL,
  event_start_at timestamptz NOT NULL,
  is_live_play boolean NOT NULL,
  line capper_research.finite_value NOT NULL,
  direction text NOT NULL CHECK (direction IN ('OVER','UNDER')),
  comparator text NOT NULL CHECK (comparator IN ('GT','GE','LT','LE')),
  posted_implied_prob numeric CHECK (posted_implied_prob > 0 AND posted_implied_prob < 1),
  pricing_drag capper_research.finite_value CHECK (pricing_drag BETWEEN -1 AND 1),
  provenance_digest capper_research.digest NOT NULL UNIQUE,
  research_scope_digest capper_research.digest NOT NULL,
  research_purpose text GENERATED ALWAYS AS ('RESEARCH'::text) STORED,
  training_scope_digest capper_research.digest,
  training_purpose text GENERATED ALWAYS AS ('TRAINING'::text) STORED,
  CHECK (posted_at <= captured_at),
  CHECK (is_live_play OR captured_at < event_start_at),
  CHECK ((direction = 'OVER') = (comparator IN ('GT','GE'))),
  FOREIGN KEY (research_scope_digest, source_id, mapping_version, research_purpose)
    REFERENCES capper_research.scope_receipts(scope_digest,source_id,mapping_version,purpose),
  FOREIGN KEY (training_scope_digest, source_id, mapping_version, training_purpose)
    REFERENCES capper_research.scope_receipts(scope_digest,source_id,mapping_version,purpose),
  UNIQUE(record_id,source_id,slip_id,leg_id,revision)
);

-- Admission is a reference to a verifier-approved normalized record. The
-- ingest role cannot mint evidence, change a record or bypass its identity.
CREATE TABLE capper_research.admissions (
  record_id capper_research.record_key PRIMARY KEY,
  source_id capper_research.source_key NOT NULL,
  slip_id text NOT NULL,
  leg_id text NOT NULL,
  revision integer NOT NULL,
  admitted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY(record_id,source_id,slip_id,leg_id,revision)
    REFERENCES capper_research.verified_captures(record_id,source_id,slip_id,leg_id,revision),
  UNIQUE(source_id,slip_id,leg_id,revision)
);
-- An identity conflict is a separate immutable disposition. The authorized
-- issuer must append it on conflict detection; a uniqueness violation alone
-- does not establish that this has happened.
CREATE TABLE capper_research.exclusions (
  source_id capper_research.source_key NOT NULL,
  slip_id text NOT NULL CHECK (slip_id ~ '^slip_[a-f0-9]{16,64}$'),
  leg_id text NOT NULL CHECK (leg_id ~ '^leg_[a-f0-9]{16,64}$'),
  revision integer NOT NULL CHECK (revision >= 0),
  reason text NOT NULL CHECK (reason IN ('IDENTITY_CONFLICT','EVIDENCE_REVOKED')),
  excluded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(source_id,slip_id,leg_id,revision,reason)
);
CREATE TABLE capper_research.official_finals (
  record_id capper_research.record_key PRIMARY KEY REFERENCES capper_research.admissions,
  official_evidence_digest capper_research.digest NOT NULL,
  actual_value capper_research.finite_value NOT NULL,
  minutes_played capper_research.finite_value CHECK (minutes_played >= 0),
  graded_at timestamptz NOT NULL
);
CREATE TABLE capper_research.artifact_manifests (
  cohort_digest capper_research.digest PRIMARY KEY,
  can_execute boolean NOT NULL DEFAULT false CHECK (can_execute IS FALSE),
  probability_publishable boolean NOT NULL DEFAULT false CHECK (probability_publishable IS FALSE),
  promotion_authorized boolean NOT NULL DEFAULT false CHECK (promotion_authorized IS FALSE),
  terminal_reducer text NOT NULL DEFAULT 'V17_TERMINAL_REDUCER'
    CHECK (terminal_reducer = 'V17_TERMINAL_REDUCER')
);

-- No application role can modify or truncate originals, even if a later
-- table grant accidentally adds UPDATE/DELETE/TRUNCATE. Owners/superusers
-- remain privileged and must not be used for routine ingestion.
CREATE FUNCTION capper_research.reject_mutation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  RAISE EXCEPTION 'CAPPER_APPEND_ONLY' USING ERRCODE = '42501';
END;
$$;
REVOKE ALL ON FUNCTION capper_research.reject_mutation() FROM PUBLIC;

DO $$
DECLARE rel text;
BEGIN
  FOREACH rel IN ARRAY ARRAY['scope_receipts','scope_revocations','verified_captures',
    'admissions','exclusions','official_finals','artifact_manifests'] LOOP
    EXECUTE format('REVOKE ALL ON capper_research.%I FROM PUBLIC',rel);
    EXECUTE format('ALTER TABLE capper_research.%I ENABLE ROW LEVEL SECURITY',rel);
    EXECUTE format('CREATE POLICY research_read ON capper_research.%I FOR SELECT TO wow_capper_research_reader, wow_capper_research_issuer USING (true)',rel);
    EXECUTE format('GRANT SELECT ON capper_research.%I TO wow_capper_research_reader, wow_capper_research_issuer',rel);
    EXECUTE format('CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON capper_research.%I FOR EACH STATEMENT EXECUTE FUNCTION capper_research.reject_mutation()',rel);
    IF rel = 'admissions' THEN
      EXECUTE format('GRANT INSERT ON capper_research.%I TO wow_capper_research_ingest',rel);
      EXECUTE format('CREATE POLICY intake ON capper_research.%I FOR INSERT TO wow_capper_research_ingest WITH CHECK (true)',rel);
    ELSE
      EXECUTE format('GRANT INSERT ON capper_research.%I TO wow_capper_research_issuer',rel);
      EXECUTE format('CREATE POLICY issue_receipt ON capper_research.%I FOR INSERT TO wow_capper_research_issuer WITH CHECK (true)',rel);
    END IF;
  END LOOP;
END;
$$;

-- Only pregame, priced, scope-valid, unexcluded, independently graded
-- records appear in this research evaluation view. No production authority.
-- No platform financial grade is derived here.
CREATE VIEW capper_research.eligible_graded WITH (security_invoker = true) AS
SELECT v.record_id, v.source_id, v.mapping_version, v.slip_id, v.leg_id, v.revision,
       v.platform, v.sport, v.event_id, v.player_id, v.market, v.period, v.game_date,
       v.posted_at, v.captured_at, v.event_start_at, v.line, v.direction,
       v.comparator, v.posted_implied_prob, v.pricing_drag, v.provenance_digest,
       v.research_scope_digest, v.training_scope_digest,
       f.official_evidence_digest, f.actual_value, f.minutes_played, f.graded_at,
       CASE WHEN v.direction = 'OVER' THEN f.actual_value-v.line
            ELSE v.line-f.actual_value END AS margin_to_line,
       CASE WHEN (v.comparator='GT' AND f.actual_value>v.line)
              OR (v.comparator='GE' AND f.actual_value>=v.line)
              OR (v.comparator='LT' AND f.actual_value<v.line)
              OR (v.comparator='LE' AND f.actual_value<=v.line) THEN 'MET'
            WHEN f.actual_value=v.line THEN 'EQUAL' ELSE 'MISSED' END AS sporting_grade,
       false AS can_execute, false AS probability_publishable
FROM capper_research.admissions a
JOIN capper_research.verified_captures v USING(record_id,source_id,slip_id,leg_id,revision)
JOIN capper_research.official_finals f USING(record_id)
WHERE NOT v.is_live_play AND v.posted_implied_prob IS NOT NULL
  AND v.training_scope_digest IS NOT NULL AND f.graded_at >= v.event_start_at
  AND NOT EXISTS (SELECT 1 FROM capper_research.scope_revocations r
    WHERE r.scope_digest IN (v.research_scope_digest,v.training_scope_digest))
  AND NOT EXISTS (SELECT 1 FROM capper_research.exclusions x
    WHERE (x.source_id,x.slip_id,x.leg_id,x.revision) =
          (v.source_id,v.slip_id,v.leg_id,v.revision));
REVOKE ALL ON capper_research.eligible_graded FROM PUBLIC;
GRANT SELECT ON capper_research.eligible_graded TO wow_capper_research_reader;
