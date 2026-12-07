"""Exercise the HTTP chat contract with real LangGraph checkpoints."""

from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api
from agent.agent_graph import build_agent_graph
from agent.checkpointing import create_development_checkpointer
from agent.models import AgentIntent, VMRequest
from agent.planner import PlanBuilder
from agent.requirements import RequirementChecker
from agent.workflow import build_create_ec2_workflow


# Check that browser preflight permits configured origins and rejects an unrelated origin.
def test_cors_preflight(monkeypatch):
    frontend = "http://localhost:3000"
    other_frontend = "http://localhost:5173"
    monkeypatch.setenv("UNICOMPUTE_ALLOWED_ORIGINS", f"{frontend}, {other_frontend}")
    application = FastAPI()
    api.configure_cors(application)
    headers = {
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type, authorization",
    }

    with TestClient(application) as client:
        for origin in (frontend, other_frontend):
            response = client.options("/api/chats", headers={**headers, "Origin": origin})
            assert response.status_code == 200
            assert response.headers["Access-Control-Allow-Origin"] == origin

        response = client.options(
            "/api/chats", headers={**headers, "Origin": "http://localhost:9000"}
        )
        assert response.status_code == 400
        assert "Access-Control-Allow-Origin" not in response.headers


# Route the test prompt to the real EC2 planning workflow without Gemini.
class CreateRouter:
    # Return the create intent for the prompt this test sends.
    def route(self, message: str) -> AgentIntent:
        assert message == "I need a VM for class."
        return AgentIntent(action="create", resource="ec2")


# Supply predictable model outputs for the prompt, clarification, and revision.
class CannedTranslator:
    # Look up the structured VM request that corresponds to this turn.
    def translate(self, message: str) -> VMRequest:
        return {
            "I need a VM for class.": VMRequest(compute_size="small", region="us-east-2"),
            "Ubuntu": VMRequest(operating_system="ubuntu"),
            "Increase the disk to 40 GB.": VMRequest(disk_gb=40),
        }[message]


# Record submitted plans without using PostgreSQL or AWS.
class FakeProvisioningService:
    # Start with empty launch storage and fail the first submission.
    def __init__(self):
        self.records = {}
        self.submissions = []
        self.resource_id = UUID("498b1ce6-a1d0-471b-bbca-f6f6e1c3e2df")

    # Return the saved record for this approval.
    def get_launch(self, *, chat_id: UUID, interrupt_id: str) -> api.LaunchRecord | None:
        return self.records.get((chat_id, interrupt_id))

    # Save the plan once for the chat and approval pair.
    def save_pending_launch(
        self, *, chat_id: UUID, interrupt_id: str, launch: api.LaunchRecord
    ) -> api.LaunchRecord:
        return self.records.setdefault((chat_id, interrupt_id), launch)

    # Simulate a transient failure followed by durable acceptance.
    def submit_launch(self, *, chat_id: UUID, interrupt_id: str, request_id: str) -> UUID:
        key = (chat_id, interrupt_id)
        launch = self.records[key]
        self.submissions.append((chat_id, launch.plan, request_id))
        if len(self.submissions) == 1:
            raise api.LaunchUnavailable
        self.records[key] = launch.model_copy(update={"resource_id": self.resource_id})
        return self.resource_id


# Verify every follow-up checks ownership before touching the graph, even without AWS.
def test_followups_require_ownership(monkeypatch):
    monkeypatch.delenv("UNICOMPUTE_LOCAL_CHAT_DEMO", raising=False)

    # Fail immediately if a denied request tries to read the graph.
    def unexpected_graph():
        pytest.fail("A denied request accessed the graph.")

    monkeypatch.setattr(api, "get_graph", unexpected_graph)
    path = "/api/chats/498b1ce6-a1d0-471b-bbca-f6f6e1c3e2df/messages"
    with TestClient(api.app) as client:
        body = {"action": "approve", "interrupt_id": "review"}
        assert client.post(path, json=body).status_code == 503
        monkeypatch.setitem(
            api.app.dependency_overrides, api.get_chat_ownership, lambda: lambda chat_id: False
        )
        for action in (
            {"action": "clarify", "message": "Ubuntu"},
            {"action": "change", "changes": "40 GB"},
            {"action": "approve"},
        ):
            assert client.post(path, json={"interrupt_id": "review", **action}).status_code == 404


@pytest.mark.parametrize("launch_enabled,lose_checkpoint", [(False, False), (True, False), (True, True)])
# Verify the full chat workflow both with and without a configured provisioning service.
def test_chat_clarify_revise_and_approve(monkeypatch, launch_enabled, lose_checkpoint):
    monkeypatch.setenv("UNICOMPUTE_LOCAL_CHAT_DEMO", "1")
    workflow = build_create_ec2_workflow(CannedTranslator(), RequirementChecker(), PlanBuilder())
    graph = build_agent_graph(
        CreateRouter(), workflow, checkpointer=create_development_checkpointer()
    )
    monkeypatch.setattr(api, "get_graph", lambda: graph)
    monkeypatch.setitem(
        api.app.dependency_overrides, api.get_chat_ownership, lambda: lambda chat_id: True
    )
    provisioning = FakeProvisioningService()
    if launch_enabled:
        monkeypatch.setitem(
            api.app.dependency_overrides, api.get_provisioning_service, lambda: provisioning
        )

    with TestClient(api.app) as client:
        response = client.post("/api/chats", json={"message": "I need a VM for class."})
        assert response.status_code == 201, response.text
        question = response.json()
        assert question["type"] == "missing_detail"
        assert question["field"] == "operating_system"
        path = f"/api/chats/{question['chat_id']}/messages"

        response = client.post(path, json={
            "action": "clarify",
            "interrupt_id": question["interrupt_id"],
            "message": "Ubuntu",
        })
        assert response.status_code == 200, response.text
        review = response.json()
        assert review["type"] == "approval"
        assert review["plan"]["operating_system"] == "ubuntu"
        assert review["plan"]["disk_gb"] == 30

        response = client.post(path, json={
            "action": "change",
            "interrupt_id": review["interrupt_id"],
            "changes": "Increase the disk to 40 GB.",
        })
        assert response.status_code == 200, response.text
        revised = response.json()
        assert revised["type"] == "approval"
        assert revised["plan"]["disk_gb"] == 40

        response = client.post(path, json={
            "action": "approve", "interrupt_id": review["interrupt_id"],
        })
        assert response.status_code == 409, response.text
        assert provisioning.submissions == []

        approval = {"action": "approve", "interrupt_id": revised["interrupt_id"]}
        if launch_enabled:
            assert client.post(path, json=approval).status_code == 503
            chat_id = UUID(question["chat_id"])
            assert graph.get_state({"configurable": {"thread_id": str(chat_id)}}).values[
                "approval_status"
            ] == "approved"
            assert provisioning.records[(chat_id, revised["interrupt_id"])].resource_id is None
            if lose_checkpoint:
                fresh_graph = build_agent_graph(
                    CreateRouter(), workflow, checkpointer=create_development_checkpointer()
                )
                monkeypatch.setattr(api, "get_graph", lambda: fresh_graph)

        response = client.post(path, json=approval)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "chat_id": question["chat_id"],
            "type": "approved",
            "plan": revised["plan"],
            "launch_status": "accepted" if launch_enabled else "not_configured",
            "resource_id": str(provisioning.resource_id) if launch_enabled else None,
            "provider": None,
            "simulated": False,
        }
        replay = client.post(path, json=approval)
        if launch_enabled:
            assert replay.status_code == 200
            assert replay.json() == response.json()
            chat_id = UUID(question["chat_id"])
            expected_plan = PlanBuilder().build(VMRequest(
                operating_system="ubuntu", compute_size="small", region="us-east-2", disk_gb=40
            ))
            assert provisioning.submissions == [(chat_id, expected_plan, chat_id.hex)] * 2
        else:
            assert replay.status_code == 409
            assert provisioning.submissions == []


# Provide one dashboard instance and record accepted requests without making AWS calls.
class FakeInstanceService:
    # Set up the dashboard entry and the list of submitted actions.
    def __init__(self):
        self.instance = api.InstanceSummary(
            id=UUID("483039ee-356f-4e40-a432-dda7dc92848f"),
            name="Class VM",
            region="us-east-2",
            status="running",
        )
        self.actions = []

    # Return the fake instance to the dashboard.
    def list_instances(self):
        return [self.instance]

    # Accept actions for the fake instance and reject unknown IDs.
    def submit_action(self, instance_id, action):
        if instance_id != self.instance.id:
            return False
        self.actions.append(action)
        return True


# Check that the routes report service unavailability until an adapter is configured.
def test_instance_service_unavailable():
    with TestClient(api.app) as client:
        assert client.get("/api/instances").status_code == 503
        response = client.post(
            "/api/instances/483039ee-356f-4e40-a432-dda7dc92848f/actions",
            json={"action": "stop"},
        )
        assert response.status_code == 503


# Check listing, action dispatch, and request validation through the REST routes.
def test_instance_routes_with_service(monkeypatch):
    service = FakeInstanceService()
    monkeypatch.setitem(api.app.dependency_overrides, api.get_instance_service, lambda: service)

    with TestClient(api.app) as client:
        response = client.get("/api/instances")
        assert response.status_code == 200
        assert response.json() == [service.instance.model_dump(mode="json")]

        path = f"/api/instances/{service.instance.id}/actions"
        actions = ["start", "stop", "reboot", "terminate"]
        for action in actions:
            response = client.post(path, json={"action": action})
            assert response.status_code == 202
            assert response.content == b""

        assert client.post(path, json={"action": "unknown"}).status_code == 422
        assert client.post("/api/instances/invalid/actions", json={"action": "stop"}).status_code == 422
        response = client.post(
            "/api/instances/00000000-0000-0000-0000-000000000000/actions",
            json={"action": "stop"},
        )
        assert response.status_code == 404
        assert service.actions == actions


def test_public_config_does_not_expose_secrets(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://private-user:private-password@localhost/unitcompute")
    monkeypatch.setenv("SUPABASE_URL", "https://abcdefghijklmnopqrst.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_example")
    monkeypatch.setenv("GOOGLE_API_KEY", "private-google-key")
    monkeypatch.setenv("UNICOMPUTE_CLOUD_MODE", "simulated")
    with TestClient(api.app) as client:
        response = client.get("/api/config")
    assert response.status_code == 200
    body = response.json()
    assert body["auth_required"] is True
    assert body["auth_configured"] is True
    assert body["ai_configured"] is True
    assert body["cloud_mode"] == "simulated"
    assert "private-password" not in response.text
    assert "private-google-key" not in response.text
    assert "sb_publishable_example" not in response.text
