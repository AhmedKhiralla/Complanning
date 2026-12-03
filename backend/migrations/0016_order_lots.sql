-- Material lots on production orders: who supplied each stock lot, the company's own QC (receiving) number,
-- rules for picking lots onto orders, and the lots picked for each order line.

ALTER TABLE stock_lots ADD COLUMN supplier text CHECK (supplier IS NULL OR length(trim(supplier)) BETWEEN 1 AND 120);
ALTER TABLE stock_lots ADD COLUMN supplier_lot text CHECK (supplier_lot IS NULL OR length(trim(supplier_lot)) BETWEEN 1 AND 60);
ALTER TABLE stock_lots ADD COLUMN qc_number text CHECK (qc_number IS NULL OR length(trim(qc_number)) BETWEEN 1 AND 40);

-- A shipment is told apart by its batch number or its QC number: packaging lots often share or lack a batch number.
DROP INDEX stock_lots_unique_idx;
CREATE UNIQUE INDEX stock_lots_unique_idx ON stock_lots (site_id, item_id, coalesce(lot_no, ''), coalesce(qc_number, ''), status);

-- Rules for picking lots onto orders: one default per material type, and exceptions per item.
CREATE TABLE order_lot_rules (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      uuid NOT NULL REFERENCES tenants(id),
  item_type      text CHECK (item_type IN ('raw_material', 'packaging')),
  item_id        uuid REFERENCES items(id) ON DELETE CASCADE,
  mix_suppliers  boolean NOT NULL DEFAULT true,
  max_shipments  integer CHECK (max_shipments IS NULL OR max_shipments BETWEEN 1 AND 50),
  notes          text,
  created_at  timestamptz NOT NULL DEFAULT now(), created_by uuid,
  updated_at  timestamptz NOT NULL DEFAULT now(), updated_by uuid,
  CHECK ((item_type IS NULL) <> (item_id IS NULL))
);
CREATE UNIQUE INDEX order_lot_rules_type_idx ON order_lot_rules (tenant_id, item_type) WHERE item_type IS NOT NULL;
CREATE UNIQUE INDEX order_lot_rules_item_idx ON order_lot_rules (tenant_id, item_id) WHERE item_id IS NOT NULL;

-- Lots picked for each material of an order. stock_lot_id NULL with quantity 0 marks a line the planner emptied on purpose.
-- Rows go when the stock lot goes (a new stock import): draft orders then pick again; issued orders keep their printed copy.
CREATE TABLE order_lot_picks (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL REFERENCES tenants(id),
  order_id      uuid NOT NULL REFERENCES production_orders(id) ON DELETE CASCADE,
  item_id       uuid NOT NULL REFERENCES items(id),
  stock_lot_id  uuid REFERENCES stock_lots(id) ON DELETE CASCADE,
  quantity      numeric(18, 3) NOT NULL CHECK (quantity >= 0),
  picked_by     text NOT NULL DEFAULT 'auto' CHECK (picked_by IN ('auto', 'user')),
  created_at    timestamptz NOT NULL DEFAULT now(),
  created_by    uuid
);
CREATE INDEX order_lot_picks_order_idx ON order_lot_picks (order_id, item_id);
CREATE INDEX order_lot_picks_lot_idx ON order_lot_picks (stock_lot_id);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['order_lot_rules', 'order_lot_picks'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY %I ON %I USING (cp_tenant_only(tenant_id)) WITH CHECK (cp_tenant_only(tenant_id))', t || '_tenant', t);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO cp_app', t);
    EXECUTE format('CREATE TRIGGER %I AFTER INSERT OR UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION cp_audit_row()', t || '_audit', t);
  END LOOP;
  EXECUTE 'CREATE TRIGGER order_lot_rules_stamp BEFORE INSERT OR UPDATE ON order_lot_rules FOR EACH ROW EXECUTE FUNCTION cp_stamp()';
END $$;
