CREATE TABLE IF NOT EXISTS health_food_snapshot (
    owner text PRIMARY KEY,
    received_at timestamptz NOT NULL,
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'array')
);

ALTER TABLE health_food_snapshot ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE health_food_snapshot FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE health_food_snapshot TO service_role;

CREATE OR REPLACE FUNCTION store_health_food_snapshot(p_received_at timestamptz, p_metrics jsonb)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
    IF p_received_at IS NULL OR jsonb_typeof(p_metrics) <> 'array' OR pg_column_size(p_metrics) > 524288 THEN
        RAISE EXCEPTION 'invalid health snapshot';
    END IF;
    INSERT INTO health_food_snapshot (owner, received_at, metrics)
    VALUES ('serhii', p_received_at, p_metrics)
    ON CONFLICT (owner) DO UPDATE
    SET received_at = EXCLUDED.received_at, metrics = EXCLUDED.metrics
    WHERE health_food_snapshot.received_at < EXCLUDED.received_at;
END;
$$;

REVOKE ALL ON FUNCTION store_health_food_snapshot(timestamptz, jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION store_health_food_snapshot(timestamptz, jsonb) TO service_role;
