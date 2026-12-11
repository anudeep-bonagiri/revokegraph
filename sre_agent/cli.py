"""Ask the durable agent one question from the terminal.

    uv run ask "Who is on call for the team that owns checkout-api?"

Needs the same 4 DAPR_* values as the server (see .env.example). The turn runs
as a workflow on Diagrid; watch it under Monitor -> Workflows.
"""

import asyncio
import os
import sys
import uuid

from . import revoke
from .durable import DurableAgent
from .logs import setup_logging

DEFAULT_PROMPT = "Orders are stuck in 'preparing' again. What happened last time and which runbook applies?"


def main() -> None:
    setup_logging()
    prompt = " ".join(sys.argv[1:]).strip() or os.environ.get("PROMPT") or DEFAULT_PROMPT
    agent = DurableAgent()
    try:
        agent.start()
    except RuntimeError as e:
        sys.exit(f"\n✖ {e}")
    try:
        print(f"\n> {prompt}\n")
        session = f"cli-{uuid.uuid4().hex[:8]}"
        cmd = revoke.parse_message([prompt])  # alert / approve / deny / status / reset drive the incident workflow
        if cmd:
            print(asyncio.run(revoke.handle(agent, cmd, session, None, agent.new_instance_id(session, None))))
        else:
            print(asyncio.run(agent.ask(prompt, session)))
    finally:
        agent.shutdown()


if __name__ == "__main__":
    main()
