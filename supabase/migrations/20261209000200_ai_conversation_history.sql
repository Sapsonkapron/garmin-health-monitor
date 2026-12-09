CREATE TABLE IF NOT EXISTS ai_messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner text NOT NULL,
    telegram_message_id bigint,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    kind text NOT NULL CHECK (kind IN ('text', 'voice', 'photo')),
    content text NOT NULL CHECK (char_length(content) BETWEEN 1 AND 20000),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ai_messages_telegram_idx
    ON ai_messages (owner, telegram_message_id) WHERE telegram_message_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ai_messages_search_idx
    ON ai_messages USING gin (to_tsvector('simple', content));
ALTER TABLE ai_messages ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE ai_messages FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, DELETE ON TABLE ai_messages TO service_role;

CREATE TABLE IF NOT EXISTS voice_replies (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner text NOT NULL,
    content text NOT NULL CHECK (char_length(content) BETWEEN 1 AND 20000),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
ALTER TABLE voice_replies ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE voice_replies FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, DELETE ON TABLE voice_replies TO service_role;

CREATE TABLE IF NOT EXISTS garmin_daily (
    owner text NOT NULL,
    day date NOT NULL,
    data jsonb NOT NULL CHECK (jsonb_typeof(data) = 'object' AND pg_column_size(data) <= 131072),
    synced_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner, day)
);
ALTER TABLE garmin_daily ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE garmin_daily FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE garmin_daily TO service_role;

CREATE OR REPLACE FUNCTION append_ai_message(p_message_id bigint, p_role text, p_kind text, p_content text)
RETURNS bigint
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = public AS $$
DECLARE new_id bigint;
BEGIN
    INSERT INTO ai_messages (owner, telegram_message_id, role, kind, content)
    VALUES ('serhii', p_message_id, p_role, p_kind, p_content)
    ON CONFLICT (owner, telegram_message_id) WHERE telegram_message_id IS NOT NULL DO NOTHING
    RETURNING id INTO new_id;
    RETURN new_id;
END;
$$;
REVOKE ALL ON FUNCTION append_ai_message(bigint, text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION append_ai_message(bigint, text, text, text) TO service_role;

CREATE OR REPLACE FUNCTION search_ai_messages(p_query text, p_before_id bigint, p_limit integer)
RETURNS TABLE (id bigint, role text, kind text, content text, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT m.id, m.role, m.kind, m.content, m.created_at
    FROM ai_messages AS m
    WHERE m.owner = 'serhii'
      AND (p_before_id IS NULL OR m.id < p_before_id)
      AND p_query <> ''
      AND to_tsvector('simple', m.content) @@ websearch_to_tsquery('simple', p_query)
    ORDER BY m.id DESC LIMIT LEAST(GREATEST(p_limit, 1), 30);
$$;
REVOKE ALL ON FUNCTION search_ai_messages(text, bigint, integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION search_ai_messages(text, bigint, integer) TO service_role;

CREATE OR REPLACE FUNCTION read_health_food_summary()
RETURNS TABLE (day date, received_at timestamptz, kcal double precision,
               protein double precision, fat double precision, carbs double precision, item_count bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    WITH expanded AS (
        SELECT history.received_at, history.metrics,
               ((sample.value->>'date')::timestamptz AT TIME ZONE 'Europe/Kyiv')::date AS local_day
        FROM health_food_history AS history
        CROSS JOIN LATERAL jsonb_array_elements(history.metrics) AS metric
        CROSS JOIN LATERAL jsonb_array_elements(metric.value->'data') AS sample
        WHERE history.owner = 'serhii'
    ), latest AS (
        SELECT DISTINCT ON (local_day) local_day, received_at, metrics
        FROM expanded ORDER BY local_day, received_at DESC
    )
    SELECT latest.local_day,
           latest.received_at,
           SUM((sample.value->>'qty')::double precision) FILTER (WHERE metric.value->>'name' = 'dietary_energy'),
           SUM((sample.value->>'qty')::double precision) FILTER (WHERE metric.value->>'name' = 'protein'),
           SUM((sample.value->>'qty')::double precision) FILTER (WHERE metric.value->>'name' = 'total_fat'),
           SUM((sample.value->>'qty')::double precision) FILTER (WHERE metric.value->>'name' = 'carbohydrates'),
           COUNT(*) FILTER (WHERE metric.value->>'name' = 'dietary_energy')
    FROM latest
    CROSS JOIN LATERAL jsonb_array_elements(latest.metrics) AS metric
    CROSS JOIN LATERAL jsonb_array_elements(metric.value->'data') AS sample
    WHERE metric.value->>'name' IN ('dietary_energy', 'protein', 'total_fat', 'carbohydrates')
    GROUP BY latest.local_day, latest.received_at ORDER BY latest.local_day;
$$;
REVOKE ALL ON FUNCTION read_health_food_summary() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION read_health_food_summary() TO service_role;
