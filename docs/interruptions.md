# The seven interruptions

[Back to the README](../README.md)

Seven interruptions, December 11 2026, Pacific time. Six hit the agent running on Nasiko. In the
seventh a laptop worker was killed and the Nasiko pod finished the run. Every run finished under
the same Diagrid workflow id it started with. In every one the key service recorded **0 writes
applied more than once**.

| # | Time | Interrupted | Worker gone for | What the record shows |
|---|---|---|---|---|
| 1 | 2:11 PM | right after the key service applied the third service move, before Diagrid recorded it | about 40 s | `push payments-gateway`: sent 2, applied 1. 22 requests, 20 applied, one 503 retried |
| 2 | 2:31 PM | right after the replacement key was created, before Diagrid recorded it | about 30 s | `mint stripe_prod`: sent 2, applied 1. No third key version exists |
| 3 | 2:37 PM | same point as run 1, with 8 s timers between moves | 39 s | `push payments-gateway`: sent 2, applied 1 |
| 4 | 2:47 PM | same point as run 1. This is the run in the video and on the website | 49 s | `push payments-gateway`: sent 2, applied 1 |
| 5 | 2:53 PM | same point, and Nasiko did not restart the pod | 9 min 19 s | resumed 17 s after a manual `nasiko restart`. Sent 2, applied 1 |
| 6 | 3:05 PM | pod restarted during the model's triage call, and again while waiting for approval | n/a | the 90 s timer fired and the default order was used. The approval wait survived the second restart and then took the decision |
| 7 | 4:21 PM | the rotation was running on a laptop worker, which was killed from outside with `kill -9` after the first service move | 72 s | the pod on Nasiko, a different machine, resumed at `verify notifications-svc`. Sent 2, applied 1. 22 requests, 20 applied |

Runs 1 to 5 used the crash switch, which ends the process with `os._exit(1)` right after the key
service answered. Run 6 was an outside `nasiko restart`. Run 7 was an outside `kill -9` at a moment
nobody chose: it landed after the key service applied a health check and before Diagrid recorded
it. That run was started and approved from a laptop with the model step switched off, and it was
finished by the pod on Nasiko under the same id, `sre-cli_a7b43f51-070ff8fe`.

Run 1's id, the same before and after the kill:
`sre-ses_3e68bf2094884484a292528dac83f7f8-te8c96eda62be4ab0ae41e4fb9856814fsfa8f9d110b7244c3f01-cea65266`.

After each restart the new pod logs the step it resumed at and rebuilds the incident's graph
edges from the key service's record:

```
RECOVERY: resuming incident=sre-ses_9476...-b021ae3b at step [mint key-stripe-prod]; it was started by a process that is gone
[graph] incident memory rebuilt from the key service's record: 7 edges
```

Offline, `uv run pytest -q tests/test_kill_everywhere.py` kills the run at each of its 20 write
steps, once before and once after the key service applied the step, and once between the 503 and
its retry. All 41 end correctly and nothing is applied twice. It drives the real workflow function
with a small stand-in for Diagrid's replay.

These runs used commit [`c56012f`](https://github.com/anudeep-bonagiri/revokegraph/tree/c56012f). Later commits
fixed how the agent handles a failed health check and a failed store read. They have offline tests, and
the live runs have not been repeated on them.

## The recovery test

On the deployed agent. All three need an open incident that is waiting for approval. Without the
secret `CRASH_DEMO=1` the two crash switches are ignored and the approval goes through as normal.

| How | What it interrupts |
|---|---|
| `approve #crash` | The process exits right after the key service applied the third service move, before Diagrid recorded it |
| `approve #crash-mint` | The process exits right after the replacement key was created, before Diagrid recorded it. This is the moment a careless restart creates a second key |
| `approve slow`, then kill or restart the pod from outside | Any step you like |

What to look for afterwards:

- `status` in the chat: "Applied more than once: 0" and one row with 2 sent, 1 applied, 1 answered from record.
- Nasiko logs: a line starting `RECOVERY: resuming incident=` naming the step it resumed at.
- Diagrid Console, Workflows: one `revokegraph.incident` run with the same id before and after, and one step that took much longer than the others.
- The graph section of `status`: the same edges after the restart as before it.

Offline, with no accounts:

```bash
uv run pytest -q tests/test_kill_everywhere.py     # 41 kill points, 0 applied twice
uv run compare                                     # the careless responders next to RevokeGraph
```
