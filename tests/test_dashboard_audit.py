import json
import os
from datetime import UTC, datetime, timedelta

from swarm import dashboard_audit


def test_only_current_complete_host_journey_is_reported(tmp_path, monkeypatch):
    path = tmp_path / "browser.json"
    ref = "a" * 40
    monkeypatch.setattr(dashboard_audit, "HOST_UID", os.getuid())
    monkeypatch.setattr(dashboard_audit.settings, "dashboard_audit_file", path)
    monkeypatch.setattr(dashboard_audit.settings, "host_release_ref", ref)
    name = dashboard_audit.settings.rsi_project
    keys = ["discover", "focus", "seats", "width-390", "width-1280", "return"]
    checks = [dict(key=k, passed=k != "focus", description=k) for k in keys]
    valid = dict(state="checked", checks=checks, project=name, revision=ref, checked_at=datetime.now(UTC).isoformat())
    for change in ({"revision": "b" * 40}, {"project": "foreign"}, {"checks": checks[:-1]},
                   {"checked_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat()}, {"state": "unavailable"}):
        path.write_text(json.dumps({**valid, **change}))
        assert dashboard_audit.current(name)["state"] == "unavailable"
    path.write_text(json.dumps(valid))
    assert dashboard_audit.current(name)["checks"][1]["passed"] is False
    assert dashboard_audit.current("foreign") is None
    path.chmod(0o666)
    assert dashboard_audit.current(name)["state"] == "unavailable"


async def test_failed_project_journey_goes_to_lead_once(monkeypatch):
    from swarm import evolution_audit, rsi_strategy
    from swarm.db import Session, init_db
    from swarm.models import RsiCampaign

    await init_db()
    campaign = "browser-audit-routing"
    async with Session.begin() as session:
        session.add(RsiCampaign(id=campaign, goal="Keep team views usable"))
        await session.flush()
        await rsi_strategy.seed(session, campaign, "Keep team views usable", None, "base")
    monkeypatch.setattr(dashboard_audit, "current", lambda project: {
        "revision": "3" * 40, "checks": [{"key": "seats", "description": "Named seat missing", "passed": False}],
    })
    for _ in range(2):
        result = await evolution_audit.audit_once()
        assert any(f["key"] == "dashboard:seats" for f in result["findings"])
    repairs = [w for w in (await rsi_strategy.view(campaign))["items"] if w["blocker"]]
    assert len(repairs) == 1 and (await rsi_strategy.next_work(campaign))["key"] == repairs[0]["key"]
    assert repairs[0]["title"] == "Restore the project dashboard journey"
