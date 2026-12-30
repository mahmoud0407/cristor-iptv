/**
 * Cloudflare Worker for Cristor Mini receivers.
 *
 * Serves ONE permanent URL backed by your auto-updating GitHub repository:
 *   - GET / or /playlist.m3u               -> Clean standard M3U
 *   - GET /lite.m3u                        -> Ultra-light M3U (no logos/tvg-id)
 *   - GET /get.php?username=U&password=P   -> Xtream Codes M3U download
 *   - GET /player_api.php?username=U&password=P[&action=...] -> Xtream Codes API
 *   - GET /live/:user/:pass/:id(.m3u8|.ts) -> 302 redirect to real stream URL
 *   - GET /health                          -> Status JSON
 *
 * Optional Cloudflare Worker Environment Variables (Settings -> Variables):
 *   - GITHUB_RAW_BASE : e.g. "https://raw.githubusercontent.com/USERNAME/REPO/main"
 *   - XTREAM_USER     : default "cristor"
 *   - XTREAM_PASS     : default "cristor"
 *   - CACHE_SECONDS   : default "1800" (30 minutes)
 */

const DEFAULT_GITHUB_RAW_BASE =
  "https://raw.githubusercontent.com/mahmoud0407/cristor-iptv/main";

function getConfig(env) {
  const rawBase = (env?.GITHUB_RAW_BASE || DEFAULT_GITHUB_RAW_BASE).replace(
    /\/+$/,
    ""
  );
  return {
    rawBase,
    user: env?.XTREAM_USER || "cristor",
    pass: env?.XTREAM_PASS || "cristor",
    cacheSeconds: Number(env?.CACHE_SECONDS || 1800),
  };
}

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Access-Control-Allow-Origin": "*",
      "Cache-Control": "public, max-age=300",
    },
  });
}

function authOk(user, pass, cfg) {
  return user === cfg.user && pass === cfg.pass;
}

async function fetchFromGitHub(url, cacheSeconds) {
  const res = await fetch(url, {
    cf: { cacheTtl: cacheSeconds, cacheEverything: true },
    headers: { "User-Agent": "CristorIPTVWorker/1.0" },
  });
  if (!res.ok) {
    throw new Error(`Upstream HTTP ${res.status} for ${url}`);
  }
  return res;
}

async function getChannelsData(cfg) {
  const res = await fetchFromGitHub(
    `${cfg.rawBase}/channels.json`,
    cfg.cacheSeconds
  );
  return await res.json();
}

function buildAuthPayload(url, cfg, status = 1) {
  const isHttps = url.protocol === "https:";
  const now = Math.floor(Date.now() / 1000);
  const exp = now + 365 * 24 * 3600 * 5; // 5 years ahead
  return {
    user_info: {
      username: cfg.user,
      password: cfg.pass,
      message: "Cristor Auto-Updating Free IPTV",
      auth: status,
      status: status === 1 ? "Active" : "Disabled",
      exp_date: String(exp),
      is_trial: "0",
      active_cons: "0",
      created_at: String(now - 86400),
      max_connections: "5",
      allowed_output_formats: ["m3u8", "ts"],
    },
    server_info: {
      url: url.hostname,
      port: url.port || (isHttps ? "443" : "80"),
      https_port: isHttps ? url.port || "443" : "443",
      server_protocol: isHttps ? "https" : "http",
      rtmp_port: "1935",
      timezone: "Africa/Algiers",
      timestamp_now: now,
      time_now: new Date().toISOString().replace("T", " ").slice(0, 19),
    },
  };
}

export default {
  async fetch(request, env) {
    const cfg = getConfig(env);
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (request.method === "OPTIONS") {
      return new Response(null, {
        status: 204,
        headers: {
          "Access-Control-Allow-Origin": "*",
          "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        },
      });
    }

    try {
      // 1. Health / info
      if (path === "/health") {
        return jsonResponse({
          ok: true,
          raw_base: cfg.rawBase,
          endpoints: [
            "/playlist.m3u",
            "/lite.m3u",
            "/get.php?username=" + cfg.user + "&password=" + cfg.pass,
            "/player_api.php?username=" + cfg.user + "&password=" + cfg.pass,
          ],
        });
      }

      // 2. Clean M3U / Xtream M3U download
      if (
        path === "/" ||
        path === "/playlist.m3u" ||
        path === "/get.php" ||
        path === "/lite.m3u"
      ) {
        if (path === "/get.php") {
          const u = url.searchParams.get("username") || "";
          const p = url.searchParams.get("password") || "";
          if (!authOk(u, p, cfg)) {
            return new Response("Unauthorized", { status: 401 });
          }
        }
        const fileName =
          path === "/lite.m3u" ? "playlist_lite.m3u" : "playlist.m3u";
        const res = await fetchFromGitHub(
          `${cfg.rawBase}/${fileName}`,
          cfg.cacheSeconds
        );
        const body = await res.text();
        return new Response(body, {
          status: 200,
          headers: {
            "Content-Type": "audio/x-mpegurl; charset=utf-8",
            "Content-Disposition": `inline; filename="${fileName}"`,
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": `public, max-age=${cfg.cacheSeconds}`,
          },
        });
      }

      // 3. Xtream Codes API (player_api.php)
      if (path === "/player_api.php") {
        const u = url.searchParams.get("username") || "";
        const p = url.searchParams.get("password") || "";
        if (!authOk(u, p, cfg)) {
          return jsonResponse(buildAuthPayload(url, cfg, 0), 200);
        }

        const action = url.searchParams.get("action") || "";
        if (!action) {
          return jsonResponse(buildAuthPayload(url, cfg, 1));
        }

        const data = await getChannelsData(cfg);

        if (action === "get_live_categories") {
          return jsonResponse(data.categories || []);
        }

        if (action === "get_live_streams") {
          const catId = url.searchParams.get("category_id");
          let list = data.channels || [];
          if (catId) {
            list = list.filter((c) => String(c.category_id) === String(catId));
          }
          const streams = list.map((ch, idx) => ({
            num: idx + 1,
            name: ch.name,
            stream_type: "live",
            stream_id: ch.id,
            stream_icon: ch.logo || "",
            epg_channel_id: ch.tvg_id || "",
            added: "1700000000",
            is_adult: "0",
            category_id: String(ch.category_id),
            custom_sid: "",
            tv_archive: 0,
            direct_source: ch.url,
            tv_archive_duration: 0,
          }));
          return jsonResponse(streams);
        }

        if (
          action === "get_vod_categories" ||
          action === "get_vod_streams" ||
          action === "get_series_categories" ||
          action === "get_series"
        ) {
          return jsonResponse([]);
        }

        if (action === "get_short_epg" || action === "get_simple_data_table") {
          return jsonResponse({ epg_listings: [] });
        }

        return jsonResponse(buildAuthPayload(url, cfg, 1));
      }

      // 4. Xtream stream redirect: /live/:user/:pass/:id(.m3u8|.ts)?
      //    Also supports /:user/:pass/:id(.m3u8|.ts)? used by some boxes
      const liveMatch = path.match(
        /^(?:\/live)?\/([^/]+)\/([^/]+)\/(\d+)(?:\.(m3u8|ts))?$/i
      );
      if (liveMatch) {
        const [, u, p, idStr] = liveMatch;
        if (!authOk(u, p, cfg)) {
          return new Response("Unauthorized", { status: 401 });
        }
        const streamId = Number(idStr);
        const data = await getChannelsData(cfg);
        const ch = (data.channels || []).find((c) => Number(c.id) === streamId);
        if (!ch) {
          return new Response("Channel not found", { status: 404 });
        }
        return Response.redirect(ch.url, 302);
      }

      return new Response("Not Found", { status: 404 });
    } catch (err) {
      return jsonResponse({ error: String(err?.message || err) }, 502);
    }
  },
};
