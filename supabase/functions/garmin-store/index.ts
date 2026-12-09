const baseUrl = Deno.env.get("SUPABASE_URL");
const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
const monitorVerifier = Deno.env.get("MONITOR_STORE_VERIFIER");

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
}

async function rest(path: string, method = "GET", body?: unknown, extraHeaders: Record<string, string> = {}) {
  const response = await fetch(`${baseUrl}/rest/v1/${path}`, {
    method,
    headers: {
      apikey: serviceKey!,
      Authorization: `Bearer ${serviceKey}`,
      "Content-Type": "application/json",
      ...extraHeaders,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  if (!response.ok) {
    console.error("Database request failed", response.status);
    throw new Error("database request failed");
  }
  return text ? JSON.parse(text) : [];
}

Deno.serve(async (request) => {
  if (request.method !== "POST") return json({ ok: false }, 405);
  const authorization = request.headers.get("Authorization") ?? "";
  const token = authorization.startsWith("Bearer ") ? authorization.slice(7) : "";
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
  const verifier = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
  if (!baseUrl || !serviceKey || !token || !monitorVerifier || verifier !== monitorVerifier) {
    return json({ ok: false }, 401);
  }
  try {
    const length = Number(request.headers.get("content-length") ?? 0);
    if (length > 200000) return json({ ok: false }, 413);
    const text = await request.text();
    if (new TextEncoder().encode(text).length > 200000) return json({ ok: false }, 413);
    const input = JSON.parse(text);
    const action = input.action;
    let data: unknown = null;
    if (action === "state") {
      if (!["assistant", "alerts", "weekly"].includes(input.key)) throw new Error("invalid key");
      const rows = await rest(`assistant_state?select=value&key=eq.${input.key}&limit=1`);
      data = rows[0]?.value ?? {};
    } else if (action === "merge") {
      if (!input.changes || typeof input.changes !== "object" || JSON.stringify(input.changes).length > 100000) throw new Error("invalid changes");
      data = await rest("rpc/merge_assistant_state", "POST", { p_key: input.key, p_changes: input.changes });
    } else if (action === "claim" || action === "release") {
      if (typeof input.kind !== "string" || !/^[a-z0-9_-]{1,80}$/.test(input.kind)) throw new Error("invalid kind");
      let day = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Kyiv", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
      if (/^weekly_\d{4}-w\d{2}$/.test(input.kind)) {
        const localDate = new Date(`${day}T00:00:00Z`);
        localDate.setUTCDate(localDate.getUTCDate() - ((localDate.getUTCDay() + 6) % 7));
        day = localDate.toISOString().slice(0, 10);
      }
      if (action === "claim") {
        const rows = await rest("notification_delivery?on_conflict=user_id,kind,local_date", "POST", { user_id: "serhii", kind: input.kind, local_date: day }, { Prefer: "resolution=ignore-duplicates,return=representation" });
        data = rows.length > 0;
      } else {
        await rest(`notification_delivery?kind=eq.${input.kind}&local_date=eq.${day}`, "DELETE");
        data = true;
      }
    } else if (action === "health_food") {
      const rows = await rest("health_food_snapshot?select=received_at,metrics&owner=eq.serhii&limit=1");
      data = rows[0] ?? null;
    } else if (action === "health_food_day") {
      if (typeof input.day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(input.day)) throw new Error("invalid day");
      const rows = await rest("rpc/read_health_food_day", "POST", { p_day: input.day });
      data = rows[0] ?? null;
    } else if (action === "health_food_summary") {
      data = await rest("rpc/read_health_food_summary", "POST", {});
    } else if (action === "ai_message") {
      if (!["user", "assistant"].includes(input.role) || !["text", "voice", "photo"].includes(input.kind) ||
          typeof input.content !== "string" || !input.content.trim() || input.content.length > 20000 ||
          (input.message_id !== null && (!Number.isSafeInteger(input.message_id) || input.message_id < 1))) throw new Error("invalid message");
      const rows = await rest("rpc/append_ai_message", "POST", {
        p_message_id: input.message_id, p_role: input.role, p_kind: input.kind, p_content: input.content,
      });
      data = { id: rows };
    } else if (action === "ai_history_recent" || action === "ai_history_search") {
      if (action === "ai_history_recent") {
        const limit = Math.min(Math.max(Number(input.limit) || 24, 1), 100);
        const rows = await rest(`ai_messages?select=id,role,kind,content,created_at&owner=eq.serhii&order=id.desc&limit=${limit}`);
        data = rows.reverse();
      } else {
        if (typeof input.query !== "string" || input.query.length > 4000) throw new Error("invalid query");
        data = await rest("rpc/search_ai_messages", "POST", {
          p_query: input.query, p_before_id: input.before_id ?? null, p_limit: input.limit ?? 12,
        });
      }
    } else if (action === "ai_history_clear") {
      await rest("ai_messages?owner=eq.serhii", "DELETE");
      await rest("voice_replies?owner=eq.serhii", "DELETE");
      data = true;
    } else if (action === "voice_create") {
      if (typeof input.content !== "string" || !input.content.trim() || input.content.length > 20000) throw new Error("invalid voice text");
      const rows = await rest("voice_replies", "POST", {
        owner: "serhii", content: input.content, expires_at: new Date(Date.now() + 7 * 86400000).toISOString(),
      }, { Prefer: "return=representation" });
      data = { id: rows[0].id };
    } else if (action === "voice_get") {
      if (typeof input.id !== "string" || !/^[0-9a-f-]{36}$/.test(input.id)) throw new Error("invalid voice id");
      const rows = await rest(
        `voice_replies?select=content&owner=eq.serhii&id=eq.${input.id}&expires_at=gt.${new Date().toISOString()}`,
        "DELETE", undefined, { Prefer: "return=representation" },
      );
      data = rows[0] ?? null;
    } else if (action === "garmin_day_set") {
      if (typeof input.day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(input.day) || !Number.isFinite(Date.parse(`${input.day}T00:00:00Z`)) ||
          !input.data || typeof input.data !== "object" || Array.isArray(input.data) || JSON.stringify(input.data).length > 100000) throw new Error("invalid Garmin day");
      const rows = await rest("garmin_daily?on_conflict=owner,day", "POST", {
        owner: "serhii", day: input.day, data: input.data, synced_at: new Date().toISOString(),
      }, { Prefer: "resolution=merge-duplicates,return=representation" });
      data = rows[0] ?? {};
    } else if (action === "garmin_history") {
      data = await rest("garmin_daily?select=day,data,synced_at&owner=eq.serhii&order=day.asc&limit=10000");
    } else if (action === "profile") {
      const rows = await rest("user_profile?select=sex,age_years,height_cm,target_weight_kg,activity_factor,restrictions,confirmed_at&limit=1");
      data = rows[0] ?? {};
    } else if (action === "profile_set") {
      const sex = input.sex;
      const age = Number(input.age_years);
      const height = Number(input.height_cm);
      const target = Number(input.target_weight_kg);
      const activity = Number(input.activity_factor);
      if (!["male", "female"].includes(sex) || !Number.isInteger(age) || age < 18 || age > 120 ||
          !Number.isInteger(height) || height < 100 || height > 250 || !Number.isFinite(target) || target < 35 || target > 300 ||
          !Number.isFinite(activity) || activity < 1 || activity > 2.5) throw new Error("invalid profile");
      const rows = await rest("user_profile?on_conflict=user_id", "POST", {
        user_id: "serhii", sex, age_years: age, height_cm: height,
        target_weight_kg: target, activity_factor: activity, confirmed_at: new Date().toISOString(),
      }, { Prefer: "resolution=merge-duplicates,return=representation" });
      data = rows[0] ?? {};
    } else {
      return json({ ok: false }, 400);
    }
    return json({ ok: true, data });
  } catch (error) {
    console.error("Monitor store error", error);
    return json({ ok: false }, 500);
  }
});
