"""Integration tests for owner-scoped storage against disposable PostgreSQL."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from agent.models import VMPlan
from database import migrate
from persistence import ChatNotFound, LaunchConflict, PostgresStore, TurnConflict


@pytest.fixture
def store():
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("Set TEST_DATABASE_URL to an existing disposable PostgreSQL database")
    schema = "test_persistence_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    scoped = make_conninfo(dsn, options=f"-csearch_path={schema}")
    try:
        with psycopg.connect(scoped) as conn:
            assert migrate(conn) == [1, 2, 3]
        yield PostgresStore(scoped)
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def owner(store, subject):
    return store.for_owner(store.ensure_user(issuer="https://example.test/auth/v1", subject=subject))


def new_chat(store):
    alice = owner(store, "alice")
    cid = uuid4()
    alice.create_chat(cid, "I need a VM", {"type": "missing_detail", "question": "Which OS?"})
    return alice, cid


def test_identity_is_stable_across_sessions_and_scoped_to_the_issuer(store):
    identity = {"issuer": "https://one.test", "subject": "user"}
    email = "shared@example.test"
    first = store.ensure_user(**identity, email=email, name="Alice")
    assert store.ensure_user(**identity) == first
    assert store.ensure_user(issuer="https://two.test", subject="user", email=email) != first
    assert store.ensure_user(issuer=identity["issuer"], subject="other", email=email) != first
    with psycopg.connect(store.dsn) as conn:
        assert conn.execute("SELECT email, name FROM users WHERE id = %s", (first,)).fetchone() == (
            email, "Alice",
        )


def test_history_and_turn_replay_are_persistent_and_owner_scoped(store):
    alice, cid = new_chat(store)
    bob = owner(store, "bob")
    mine = alice.list_chats()
    assert [(x.id, x.title) for x in mine] == [(cid, "I need a VM")]
    assert bob.list_chats() == [] and not bob.owns_chat(cid)
    assert bob.get_messages(cid) is None and bob.get_turn(cid, "ask-os") is None

    req = {"action": "clarify", "message": "Ubuntu"}
    reply = {"type": "approval", "interrupt_id": "approve", "question": "Approve?", "plan": {"disk_gb": 20}}
    with alice.lock_chat(cid):
        alice.save_turn(cid, "ask-os", req, reply, "Ubuntu")
    other_process = PostgresStore(store.dsn).for_owner(alice.owner_id)
    assert other_process.get_turn(cid, "ask-os").reply == reply
    assert other_process.save_turn(cid, "ask-os", req, {"type": "message", "message": "ignored"}).reply == reply
    assert [(m.role, m.content) for m in other_process.get_messages(cid)] == [
        ("user", "I need a VM"), ("assistant", "Which OS?"),
        ("user", "Ubuntu"), ("assistant", "Approve?"),
    ]
    with pytest.raises(TurnConflict):
        alice.save_turn(cid, "ask-os", {"action": "clarify", "message": "Windows"}, reply)
    with pytest.raises(ChatNotFound):
        bob.save_turn(cid, "ask-os", req, reply)
    with pytest.raises(ChatNotFound), bob.lock_chat(cid):
        pytest.fail("foreign chats must not be lockable")
    assert bob.get_turn(cid, "ask-os") is None


def test_create_and_message_insert_are_atomic(store):
    alice = owner(store, "alice")
    cid = uuid4()
    with pytest.raises(KeyError):
        alice.create_chat(cid, "I need a VM", {"type": "missing_detail"})
    assert not alice.owns_chat(cid)


def test_concurrent_replies_do_not_create_competing_turns(store):
    alice, cid = new_chat(store)

    def attempt(value):
        try:
            alice.save_turn(cid, "ask-os", {"message": str(value)}, {"type": "message", "message": "OK"}, str(value))
            return True
        except TurnConflict:
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(attempt, range(4))) == 1
    assert len(alice.get_messages(cid)) == 4


def test_launch_replay_preserves_plan_token_and_resource(store):
    alice, cid = new_chat(store)
    bob = owner(store, "bob")
    plan = VMPlan(region="us-east-2", image_ssm_parameter="/ubuntu/example", instance_type="t3.micro", disk_gb=20, name="test")
    review = {"operating_system": "ubuntu", "disk_gb": 20}
    key = {"chat_id": cid, "interrupt_id": "approve"}
    saved = alice.save_pending_launch(**key, plan=plan, review=review)
    assert len(saved.request_id) == 32 and saved.resource_id is None
    assert alice.get_launch(**key) == saved and bob.get_launch(**key) is None
    assert alice.save_pending_launch(**key, plan=plan, review=review) == saved
    with pytest.raises(LaunchConflict):
        alice.save_pending_launch(**key, plan=plan.model_copy(update={"disk_gb": 40}), review=review)
    with pytest.raises(LaunchConflict):
        alice.save_pending_launch(chat_id=cid, interrupt_id="other", plan=plan, review=review)
    with pytest.raises(ChatNotFound):
        bob.save_pending_launch(**key, plan=plan, review=review)
    rid = uuid4()
    with pytest.raises(ChatNotFound):
        bob.mark_launch_accepted(**key, resource_id=rid)
    accepted = alice.mark_launch_accepted(**key, resource_id=rid)
    assert accepted.resource_id == rid and accepted.request_id == saved.request_id
    assert alice.mark_launch_accepted(**key, resource_id=rid) == accepted
    assert PostgresStore(store.dsn).for_owner(alice.owner_id).get_launch(**key) == accepted
    with pytest.raises(LaunchConflict):
        alice.mark_launch_accepted(**key, resource_id=uuid4())
