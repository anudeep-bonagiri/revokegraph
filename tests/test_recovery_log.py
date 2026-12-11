"""The RECOVERY log line: once per resumed turn, never for a turn this process started."""

import logging

from sre_agent import durable


def test_resumed_turn_is_logged_once(caplog):
    caplog.set_level(logging.WARNING, logger="sre_agent.durable")
    durable._note_resumed("sre-s-t-resumed1", "execute_tool_activity")
    durable._note_resumed("sre-s-t-resumed1", "call_llm_activity")
    lines = [r.getMessage() for r in caplog.records if "RECOVERY" in r.getMessage()]
    assert len(lines) == 1
    assert "resuming workflow=sre-s-t-resumed1 at execute_tool_activity" in lines[0]


def test_turn_started_here_is_not_logged(caplog):
    caplog.set_level(logging.WARNING, logger="sre_agent.durable")
    durable._begun_here.add("sre-s-t-mine")
    durable._note_resumed("sre-s-t-mine", "call_llm_activity")
    assert not [r for r in caplog.records if "RECOVERY" in r.getMessage()]
