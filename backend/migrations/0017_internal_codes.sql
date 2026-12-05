-- Internal codes: the company can let Complanning number items and machines itself (RM-00001, MC-00001 …) and keep
-- its own (customer / ERP) code beside them. The customer code is free text and need not be unique: messy codes are
-- flagged, not refused.

ALTER TABLE items ADD COLUMN customer_code text CHECK (customer_code IS NULL OR length(trim(customer_code)) BETWEEN 1 AND 60);
ALTER TABLE resources ADD COLUMN customer_code text CHECK (customer_code IS NULL OR length(trim(customer_code)) BETWEEN 1 AND 60);
CREATE INDEX items_customer_code_idx ON items (tenant_id, upper(customer_code)) WHERE customer_code IS NOT NULL;
CREATE INDEX resources_customer_code_idx ON resources (tenant_id, upper(customer_code)) WHERE customer_code IS NOT NULL;

-- {"enabled": bool, "separator": "-", "digits": 5, "items": {"raw_material": "RM", …}, "resources": {"machine": "MC", …}}
ALTER TABLE tenants ADD COLUMN code_settings jsonb NOT NULL DEFAULT '{}'::jsonb;

-- The next number per kind of code. Numbers are company-wide, so machine codes are unique across sites too.
CREATE TABLE code_sequences (
  tenant_id    uuid NOT NULL REFERENCES tenants(id),
  entity       text NOT NULL CHECK (entity IN ('item', 'resource')),
  kind         text NOT NULL CHECK (length(kind) BETWEEN 1 AND 20),
  next_number  integer NOT NULL CHECK (next_number BETWEEN 1 AND 99999999),
  PRIMARY KEY (tenant_id, entity, kind)
);

DO $$
BEGIN
  ALTER TABLE code_sequences ENABLE ROW LEVEL SECURITY;
  CREATE POLICY code_sequences_tenant ON code_sequences USING (cp_tenant_only(tenant_id)) WITH CHECK (cp_tenant_only(tenant_id));
  GRANT SELECT, INSERT, UPDATE, DELETE ON code_sequences TO cp_app;
END $$;

-- Converting existing codes to internal ones is recorded as an event as well as row by row.
CREATE OR REPLACE FUNCTION cp_audit_event(
  p_action text, p_entity text, p_record_id text, p_record_label text,
  p_details jsonb, p_tenant uuid, p_user uuid, p_user_name text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  IF p_action NOT IN ('LOGIN', 'LOGIN_FAILED', 'LOGOUT', 'LOCKED', 'UNLOCKED',
                      'SESSION_TIMEOUT', 'PASSWORD_CHANGED', 'PASSWORD_RESET',
                      'EXPORT', 'IMPORT', 'BOOTSTRAP', 'SAMPLE_DATA', 'SIGNATURE_FAILED', 'CODES_CONVERTED') THEN
    RAISE EXCEPTION 'Unknown audit event: %', p_action;
  END IF;
  INSERT INTO audit_log (tenant_id, user_id, user_name, action, entity,
                         record_id, record_label, details)
  VALUES (p_tenant, p_user, coalesce(p_user_name, 'system'), p_action, p_entity,
          p_record_id, p_record_label, p_details);
END $$;
