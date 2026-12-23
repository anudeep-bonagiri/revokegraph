# Running the live agent

[Back to the README](../README.md). The offline tests and the comparison need none of this.

The live agent needs the four `DAPR_*` values from a Diagrid agent identity in `.env` (see
`.env.example`), and a Nasiko account for the hosted version. Setup is the same as the
[starter](https://github.com/jpadams/durable-agents-starter-repo). To use the crash switches
locally, add `CRASH_DEMO=1` to `.env`.

```bash
uv run world reset          # put the simulated key service back to its starting state
uv run ask "alert: Bram Lindqvist was phished"
uv run ask "approve"        # or "approve #crash" with CRASH_DEMO=1, then:
uv run ask "status wait"
uv run world                # key versions, request log and audit trail
```

On Nasiko, upload the folder, add the `DAPR_*` secrets, then run `nasiko restart <agent id>`
(secrets only apply on restart, not on stop and start). In the chat: `reset`, the alert, `approve`
or `approve slow`, `status`. The agent still answers the starter's on-call questions too.

Status board: `node board/local.js .env`, then open http://127.0.0.1:8793/board.html. It reads the key
service every two seconds and draws the people, keys and services as a map: red is what the
stolen account can still use, black is on a replacement key.

## Good to know

- Send `reset` before a new alert, and never while a rotation is running. A write already in flight can
  land on the fresh state.
- If the pod is killed during triage, the workflow waits 90 seconds and then uses the graph's default
  order. A kill after approval needs nothing from you.
- After five kills in about 45 minutes Nasiko stopped restarting the pod. `nasiko restart <agent id>`
  brought it back, and the run resumed by itself.
- Diagrid's free plan allows 50 workflows. Each incident uses two.
