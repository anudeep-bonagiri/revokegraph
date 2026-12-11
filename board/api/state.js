// Reads the simulated key service's record from Diagrid's key-value store and
// returns the parts the board shows. Read only. Cached for 3 seconds at the edge
// so many viewers still cost one upstream request every 3 seconds.
function trim(d) {
  return {
    incident: d.incident || null,
    credentials: d.credentials || {},
    keys: d.keys || {},
    services: d.services || {},
    requests: (d.requests || []).map(function (r) {
      return { n: r.n, at: r.at, op: r.op, target: r.target, outcome: r.outcome, run: r.run };
    }),
    audit: (d.audit || []).slice(-12),
  };
}

async function read(env) {
  const ep = env.DAPR_HTTP_ENDPOINT, tok = env.DAPR_API_TOKEN;
  if (!ep || !tok) return { live: false };
  const url = ep.replace(/\/$/, "") + "/v1.0/state/" + (env.WORLD_STORE_NAME || "kvstore") + "/" + (env.WORLD_KEY || "revokegraph-world");
  try {
    const r = await fetch(url, { headers: { "dapr-api-token": tok } });
    if (r.status !== 200) return { live: false, error: "store answered " + r.status };
    const text = await r.text();
    if (!text) return { live: false, error: "no record yet" };
    return { live: true, at: Date.now(), doc: trim(JSON.parse(text)) };
  } catch (e) {
    return { live: false, error: "store unreachable" };
  }
}

module.exports = async function (req, res) {
  res.setHeader("Cache-Control", "s-maxage=3, stale-while-revalidate=10");
  res.setHeader("Content-Type", "application/json");
  res.status(200).end(JSON.stringify(await read(process.env)));
};
module.exports.read = read;
