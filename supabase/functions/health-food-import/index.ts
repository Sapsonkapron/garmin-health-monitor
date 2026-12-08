const baseUrl = Deno.env.get("SUPABASE_URL");
const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
const tokenVerifier = Deno.env.get("HEALTH_FOOD_VERIFIER");

const allowedMetrics = new Map([
  ["dietary_energy", "kcal"],
  ["protein", "g"],
  ["total_fat", "g"],
  ["carbohydrates", "g"],
]);

class UnsupportedUnitError extends Error {
  metric: string;
  unit: string;

  constructor(metric: string, unit: unknown) {
    super("unsupported unit");
    this.metric = metric;
    this.unit = typeof unit === "string" && /^[\p{L}\p{N} /()._-]{1,32}$/u.test(unit) ? unit : "unknown";
  }
}

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

async function verified(token: string) {
  if (!token || !tokenVerifier || !/^[0-9a-f]{64}$/.test(tokenVerifier)) return false;
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token)));
  const expected = new Uint8Array(tokenVerifier.match(/../g)!.map((part) => parseInt(part, 16)));
  let difference = 0;
  for (let index = 0; index < digest.length; index++) difference |= digest[index] ^ expected[index];
  return difference === 0;
}

function sanitize(input: unknown) {
  if (!input || typeof input !== "object") throw new Error("invalid payload");
  const metrics = (input as any).data?.metrics;
  if (!Array.isArray(metrics) || metrics.length > 100) throw new Error("invalid metrics");
  const result = [];
  const seen = new Set();
  for (const metric of metrics) {
    if (!metric || typeof metric !== "object") throw new Error("invalid metric");
    const expectedUnit = allowedMetrics.get(metric.name);
    if (!expectedUnit) continue;
    if (seen.has(metric.name)) throw new Error("duplicate metric");
    seen.add(metric.name);
    const isKilojoules = metric.name === "dietary_energy" && metric.units === "kJ";
    if (metric.units !== expectedUnit && !isKilojoules) throw new UnsupportedUnitError(metric.name, metric.units);
    if (!Array.isArray(metric.data) || metric.data.length > 10000) throw new Error("invalid metric data");
    const samples = [];
    for (const sample of metric.data) {
      if (!sample || typeof sample !== "object") throw new Error("invalid sample");
      if (typeof sample.source !== "string" || sample.source.toLowerCase() !== "yazio") continue;
      if (typeof sample.qty !== "number" || !Number.isFinite(sample.qty) || sample.qty < 0) {
        throw new Error("invalid quantity");
      }
      const quantity = isKilojoules ? sample.qty / 4.184 : sample.qty;
      if (quantity > 10000) throw new Error("invalid quantity");
      if (typeof sample.date !== "string" || !/^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d[ T][+-]\d{4}$/.test(sample.date) ||
          !Number.isFinite(Date.parse(sample.date.replace(" ", "T").replace(/T(?=[+-])/, "")))) throw new Error("invalid date");
      if (sample.foodType !== undefined && (typeof sample.foodType !== "string" || sample.foodType.length > 200)) {
        throw new Error("invalid food type");
      }
      samples.push({ date: sample.date, qty: quantity, source: "Yazio", foodType: sample.foodType ?? null });
    }
    result.push({ name: metric.name, units: expectedUnit, data: samples });
  }
  if (result.length === 0) throw new Error("no supported metrics");
  return result;
}

Deno.serve(async (request) => {
  if (request.method !== "POST") return json({ ok: false }, 405);
  if (!baseUrl || !serviceKey || !await verified(request.headers.get("x-health-token") ?? "")) {
    return json({ ok: false }, 401);
  }
  try {
    const receivedAt = new Date().toISOString();
    const length = Number(request.headers.get("content-length") ?? 0);
    if (length > 524288) return json({ ok: false }, 413);
    const text = await request.text();
    if (new TextEncoder().encode(text).length > 524288) return json({ ok: false }, 413);
    const metrics = sanitize(JSON.parse(text));
    const response = await fetch(`${baseUrl}/rest/v1/rpc/store_health_food_snapshot`, {
      method: "POST",
      headers: {
        apikey: serviceKey,
        Authorization: `Bearer ${serviceKey}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ p_received_at: receivedAt, p_metrics: metrics }),
    });
    if (!response.ok) return json({ ok: false }, 503);
    return json({ ok: true });
  } catch (error) {
    if (error instanceof UnsupportedUnitError) {
      return json({ ok: false, reason: error.message, metric: error.metric, unit: error.unit }, 400);
    }
    const reasons = new Set([
      "invalid payload", "invalid metrics", "invalid metric", "duplicate metric", "unsupported unit",
      "invalid metric data", "invalid sample", "invalid quantity", "invalid date", "invalid food type",
      "no supported metrics",
    ]);
    const reason = error instanceof Error && reasons.has(error.message) ? error.message : "invalid request";
    return json({ ok: false, reason }, 400);
  }
});
