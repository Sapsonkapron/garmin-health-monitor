CREATE TABLE IF NOT EXISTS health_food_history (
    owner text NOT NULL,
    received_at timestamptz NOT NULL,
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'array'),
    PRIMARY KEY (owner, received_at)
);
ALTER TABLE health_food_history ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE health_food_history FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON TABLE health_food_history TO service_role;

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
    INSERT INTO health_food_history (owner, received_at, metrics)
    VALUES ('serhii', p_received_at, p_metrics)
    ON CONFLICT (owner, received_at) DO NOTHING;
    INSERT INTO health_food_snapshot (owner, received_at, metrics)
    VALUES ('serhii', p_received_at, p_metrics)
    ON CONFLICT (owner) DO UPDATE
    SET received_at = EXCLUDED.received_at, metrics = EXCLUDED.metrics
    WHERE health_food_snapshot.received_at < EXCLUDED.received_at;
END;
$$;

CREATE OR REPLACE FUNCTION read_health_food_day(p_day date)
RETURNS TABLE (received_at timestamptz, metrics jsonb)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT history.received_at, history.metrics
    FROM health_food_history AS history
    WHERE history.owner = 'serhii'
      AND EXISTS (
          SELECT 1
          FROM jsonb_array_elements(history.metrics) AS metric
          CROSS JOIN LATERAL jsonb_array_elements(metric->'data') AS sample
          WHERE (replace(replace(sample->>'date', ' ', 'T'), 'T', ' '))::timestamptz >= (p_day::timestamp AT TIME ZONE 'Europe/Kyiv')
            AND (replace(replace(sample->>'date', ' ', 'T'), 'T', ' '))::timestamptz < ((p_day + 1)::timestamp AT TIME ZONE 'Europe/Kyiv')
      )
    ORDER BY history.received_at DESC
    LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION delete_legacy_food_data()
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    deleted_count integer;
BEGIN
    DELETE FROM food_entries WHERE user_id = 'serhii';
    GET DIAGNOSTICS deleted_count = ROW_COUNT;
    UPDATE assistant_state
    SET value = value - 'pending_food' - 'barcode_product' - 'bot_input_mode', updated_at = now()
    WHERE user_id = 'serhii' AND key = 'assistant';
    RETURN jsonb_build_object('deleted_entries', deleted_count);
END;
$$;

REVOKE ALL ON FUNCTION store_health_food_snapshot(timestamptz, jsonb) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION read_health_food_day(date) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION delete_legacy_food_data() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION store_health_food_snapshot(timestamptz, jsonb) TO service_role;
GRANT EXECUTE ON FUNCTION read_health_food_day(date) TO service_role;
GRANT EXECUTE ON FUNCTION delete_legacy_food_data() TO service_role;
