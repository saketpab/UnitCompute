"""Exercise the signed-in HTTP flow against disposable PostgreSQL, without AWS."""

import os
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

import api
import database
import run_agent
from agent.agent_graph import build_agent_graph
from agent.checkpointing import create_postgres_checkpointer
from agent.planner import PlanBuilder
from agent.requirements import RequirementChecker
from agent.workflow import build_create_ec2_workflow
from auth import Identity
from test_api import CannedTranslator, CreateRouter


@pytest.fixture
def backend_db():
    target = os.environ["TEST_DATABASE_URL"]
    schema = "test_backend_" + uuid4().hex
    with psycopg.connect(target, autocommit=True) as conn:
        conn.execute(psycopg.sql.SQL("CREATE SCHEMA {}").format(psycopg.sql.Identifier(schema)))
    dsn = make_conninfo(target, options=f"-csearch_path={schema}")
    try:
        with database.connect(dsn) as conn:
            assert database.migrate(conn) == [1, 2, 3]
            assert database.migrate(conn) == []
        pool, saver = create_postgres_checkpointer(dsn)
        try:
            saver.setup()
        finally:
            pool.close()
        yield dsn
    finally:
        with psycopg.connect(target, autocommit=True) as conn:
            conn.execute(psycopg.sql.SQL("DROP SCHEMA {} CASCADE").format(psycopg.sql.Identifier(schema)))


class TestIdentityProvider:
    __test__ = False

    def identity(self, token):
        if token not in {"alice", "bob"}:
            raise HTTPException(401, "Invalid credentials.")
        return Identity("https://test.supabase.co/auth/v1", token)


def test_signed_in_chat_survives_restart_and_is_private(backend_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", backend_db)
    monkeypatch.setenv("UNICOMPUTE_LOCAL_CHAT_DEMO", "1")
    monkeypatch.setattr(api, "get_auth", TestIdentityProvider)

    def make_graph(*, checkpointer=None):
        workflow = build_create_ec2_workflow(
            CannedTranslator(), RequirementChecker(), PlanBuilder()
        )
        return build_agent_graph(CreateRouter(), workflow, checkpointer=checkpointer)

    monkeypatch.setattr(run_agent, "build_graph", make_graph)
    alice = {"Authorization": "Bearer alice"}
    bob = {"Authorization": "Bearer bob"}

    with TestClient(api.app) as client:
        body = {"message": "I need a VM for class."}
        assert client.post("/api/chats", json=body).status_code == 401
        start = client.post("/api/chats", json=body, headers=alice)
        assert start.status_code == 201, start.text
        question = start.json()
        history = f"/api/chats/{question['chat_id']}"
        assert client.get(history, headers=bob).status_code == 404
        assert client.get("/api/chats", headers=bob).json() == []
        assert client.get(history, headers=alice).json()["pending"] == question
        assert client.post(history + "/messages", headers=bob, json={
            "action": "clarify", "message": "Ubuntu", "interrupt_id": question["interrupt_id"],
        }).status_code == 404

    with TestClient(api.app) as restarted:
        assert restarted.get(history, headers=alice).json()["pending"] == question
        followup = {"action": "clarify", "message": "Ubuntu", "interrupt_id": question["interrupt_id"]}
        answer = restarted.post(history + "/messages", headers=alice, json=followup)
        assert answer.status_code == 200, answer.text
        review = answer.json()
        assert review["plan"]["operating_system"] == "ubuntu"
        assert restarted.post(history + "/messages", headers=alice, json=followup).json() == review
        assert restarted.post(history + "/messages", headers=alice, json={
            **followup, "message": "Windows",
        }).status_code == 409
        approved = restarted.post(history + "/messages", headers=alice, json={
            "action": "approve", "interrupt_id": review["interrupt_id"],
        })
        assert approved.status_code == 200, approved.text
        assert approved.json()["launch_status"] == "not_configured"
        assert approved.json()["resource_id"] is None

    with TestClient(api.app) as restarted:
        data = restarted.get(history, headers=alice).json()
        assert data["pending"] is None
        assert [m["role"] for m in data["messages"]] == ["user", "assistant"] * 3
        assert [c["id"] for c in restarted.get("/api/chats", headers=alice).json()] == [question["chat_id"]]
        retry = restarted.post(history + "/messages", headers=alice, json={
            "action": "approve", "interrupt_id": review["interrupt_id"],
        })
        assert retry.status_code == 200
        assert retry.json() == approved.json()
