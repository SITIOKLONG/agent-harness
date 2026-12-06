# Handoff ownership audit

Run `swarm audit-handoffs` against an initialized database, or add
`--run-id RUN_ID` to inspect a single claimed run. This read-only lens does
not change run outcomes. The event's persisted run supplies the claimed
project. Each slot assignment ID supplies its owning run and project, even
after the slot is released and reused. Slot names are labels, not keys.
Only structured handoffs are checked. Slotless orchestration endpoints
need no assignment. Legacy handoffs that name a slot without an assignment
ID are unresolved, not evidence of a project mismatch.

Each confirmed mismatch has one entry per event ID, with the claimed and
resolved endpoint projects and all conflicting sides. Unresolved endpoints
are listed separately, so a known conflict is still visible if the other
endpoint cannot be checked. The report omits message content. Follow up on
unresolved new events by tracing the named event's producer for a missing
assignment ID. Follow up on confirmed conflicts by tracing how the producer
selected the assignment for each conflicting side.

## Disposable regression case

Save the Python block as `test_handoff_ownership.py` in a fresh temporary
directory outside the repo. From the repo root, point `case_dir` at that
directory and run the following with the project's development dependencies
installed.

```sh
DATABASE_URL="sqlite+aiosqlite:///$case_dir/audit.db" RUNS_DIR="$case_dir/runs" \
PYTHONPATH="$PWD/src" python -m pytest -p no:cacheprovider "$case_dir/test_handoff_ownership.py"
```

```python
import pytest

from swarm.db import Session, init_db
from swarm.events import bus
from swarm.handoff_audit import audit_handoffs
from swarm.messages import handoff
from swarm.models import AgentRow, Run


@pytest.mark.asyncio
async def test_handoff_ownership():
    await init_db()
    async with Session() as session:
        session.add_all([
            Run(id="run-a", project="alpha"),
            Run(id="run-b", project="beta"),
            AgentRow(id="slot-a", run_id="run-a", name="builder-1"),
            AgentRow(id="slot-b", run_id="run-b", name="builder-1"),
        ])
        await session.commit()

    queue = bus.subscribe()
    try:
        for sender, recipient in [("slot-b", "slot-b"), ("slot-a", "slot-a")]:
            await handoff(
                "run-a", "build#0.0", "build#0.1", "candidate", "private content",
                from_slot="builder-1", to_slot="builder-1",
                from_agent_id=sender, to_agent_id=recipient,
            )
        cross, valid = queue.get_nowait(), queue.get_nowait()
        assert cross.data["to_agent_id"] == "slot-b"
        assert valid.data["to_agent_id"] == "slot-a"
        chat = await bus.publish("run-a", kind="message", data=cross.data)
        await handoff("run-a", "build#0.0", "verify", "candidate",
                      "private content", from_slot="builder-1")
        queue.get_nowait()  # ordinary chat
        legacy = queue.get_nowait()
    finally:
        bus.unsubscribe(queue)

    report = await audit_handoffs("run-a")
    assert report == {
        "cross_project": [{
            "event_id": cross.id, "claimed_project": "alpha",
            "sender_project": "beta", "recipient_project": "beta", "sides": ["from", "to"],
        }],
        "unresolved": [{
            "event_id": legacy.id, "claimed_project": "alpha",
            "sender_project": None, "recipient_project": None, "sides": ["from"],
        }],
    }
    assert not {valid.id, chat.id} & {
        finding["event_id"] for findings in report.values() for finding in findings
    }
    assert await audit_handoffs() == report
    assert await audit_handoffs("run-b") == {"cross_project": [], "unresolved": []}
```
