"""HTTP entry point for UniCompute."""
from agent.config import load_local_environment
load_local_environment()
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime
from os import getenv
from threading import Lock
from typing import Annotated, Callable, Literal, Protocol
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg import Error as PostgresError
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, StringConstraints

from agent.models import VMPlan
from auth import get_auth, get_bearer_token, router as auth_router
from cloud_service import CloudPlanError, CloudStateError, CloudUnavailable, get_cloud_service
from persistence import ChatNotFound, LaunchConflict, OwnerStore, PostgresStore, TurnConflict

# Allow browser requests from the frontend origins configured for this server.
def configure_cors(application: FastAPI) -> None:
    origins = [
        origin.strip()
        for origin in getenv("UNICOMPUTE_ALLOWED_ORIGINS", "").split(",")
        if origin.strip()
    ]
    if origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
        )


@asynccontextmanager
async def lifespan(application: FastAPI):
    try:
        yield
    finally:
        if pool := getattr(application.state, "checkpoint_pool", None):
            pool.close()
            del application.state.checkpoint_pool
        if hasattr(application.state, "graph"):
            del application.state.graph


app = FastAPI(title="UniCompute", lifespan=lifespan)
configure_cors(app)
app.include_router(auth_router)


@app.exception_handler(PostgresError)
async def database_unavailable(_request: Request, _error: PostgresError) -> JSONResponse:
    return JSONResponse({"detail": "PostgreSQL is unavailable."}, status_code=503)


@app.exception_handler(ChatNotFound)
async def missing_chat(_request: Request, _error: ChatNotFound) -> JSONResponse:
    return JSONResponse({"detail": "Chat not found."}, status_code=404)


@app.exception_handler(TurnConflict)
@app.exception_handler(LaunchConflict)
async def conflict(_request: Request, _error: Exception) -> JSONResponse:
    return JSONResponse({"detail": "This reply conflicts with a saved turn."}, status_code=409)

@app.exception_handler(CloudUnavailable)
async def cloud_unavailable(_request: Request, _error: CloudUnavailable) -> JSONResponse:
    return JSONResponse({"detail": "VM provider unavailable. Retry the same request."}, status_code=503)


@app.exception_handler(CloudPlanError)
async def unsupported_plan(_request: Request, error: CloudPlanError) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status_code=422)


@app.exception_handler(CloudStateError)
async def invalid_state(_request: Request, error: CloudStateError) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status_code=409)


graph_lock = Lock()
# Requests for the same chat share a lock while checking and resuming a checkpoint.
chat_locks = tuple(Lock() for _ in range(64))
MessageText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
_bearer = HTTPBearer(auto_error=False)


def demo_mode() -> bool:
    # A configured database always requires a verified account, even if demo mode was left on.
    return not getenv("DATABASE_URL") and getenv("UNICOMPUTE_LOCAL_CHAT_DEMO") == "1"


def get_owner(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> OwnerStore | None:
    if not (dsn := getenv("DATABASE_URL")):
        return None
    token = get_bearer_token(credentials)
    identity = get_auth().identity(token)
    store = PostgresStore(dsn)
    return store.for_owner(store.ensure_user(
        issuer=identity.issuer, subject=identity.subject, email=identity.email, name=identity.name,
    ))


OwnerDependency = Annotated[OwnerStore | None, Depends(get_owner)]



# Validate the initial prompt that starts a chat.
class ChatRequest(BaseModel):
    message: MessageText


# Require each follow-up to identify the question or plan it answers.
class ChatAction(BaseModel):
    interrupt_id: str


# Validate the user's answer to a clarification question.
class Clarify(ChatAction):
    action: Literal["clarify"]
    message: MessageText


# Validate the changes the user wants to make to a proposed plan.
class RevisePlan(ChatAction):
    action: Literal["change"]
    changes: MessageText


# Represent the user's approval of the pending plan.
class ApprovePlan(ChatAction):
    action: Literal["approve"]


# Include the conversation ID in every agent reply.
class ChatReply(BaseModel):
    chat_id: UUID


# Tell the frontend which detail the agent needs and what question to display.
class MissingDetail(ChatReply):
    type: Literal["missing_detail"]
    interrupt_id: str
    field: str
    question: str


# Return the proposed plan and its approval question for the frontend to display.
class PlanReview(ChatReply):
    type: Literal["approval"]
    interrupt_id: str
    question: str
    plan: dict[str, str | int | None]


# Return a plain text response from the agent.
class AgentMessage(ChatReply):
    type: Literal["message"]
    message: str


# Return the plan after the user approves it.
class ApprovedPlan(ChatReply):
    type: Literal["approved"]
    plan: dict[str, str | int | None]
    launch_status: Literal["not_configured", "accepted"] = "not_configured"
    resource_id: UUID | None = None
    provider: str | None = None
    simulated: bool = False


# The frontend uses "type" to choose between a question, plan review, and message.
InitialReply = Annotated[
    MissingDetail | PlanReview | AgentMessage, Field(discriminator="type")
]
FollowUpReply = Annotated[
    MissingDetail | PlanReview | AgentMessage | ApprovedPlan,
    Field(discriminator="type"),
]

InstanceAction = Literal["start", "stop", "reboot", "terminate"]


# Store the exact plan and review so approval retries can outlive the graph checkpoint.
class LaunchRecord(BaseModel):
    plan: VMPlan
    review: dict[str, str | int | None]
    resource_id: UUID | None = None


# Signal that a launch submission should be retried using the same approval.
class LaunchUnavailable(Exception):
    pass


# Define the durable storage and submission operations used by the approval route.
class ProvisioningService(Protocol):
    # Look up the pending or accepted launch created for this exact approval.
    def get_launch(self, *, chat_id: UUID, interrupt_id: str) -> LaunchRecord | None: ...

    # Persist the pending launch atomically and return the existing record on a retry.
    def save_pending_launch(
        self, *, chat_id: UUID, interrupt_id: str, launch: LaunchRecord
    ) -> LaunchRecord: ...

    # Submit the saved launch idempotently and persist its resource ID before returning.
    def submit_launch(self, *, chat_id: UUID, interrupt_id: str, request_id: str) -> UUID: ...


# Leave approval available for local demos until the real service is wired in.
def get_provisioning_service(owner: OwnerDependency) -> ProvisioningService | None:
    return get_cloud_service(owner)


ProvisioningServiceDependency = Annotated[
    ProvisioningService | None, Depends(get_provisioning_service)
]


# Provide a caller-scoped ownership check once authentication is connected.
def get_chat_ownership(owner: OwnerDependency) -> Callable[[UUID], bool] | None:
    return owner.owns_chat if owner is not None else None


ChatOwnershipDependency = Annotated[
    Callable[[UUID], bool] | None, Depends(get_chat_ownership)
]


# Represent one instance in the dashboard using its UniCompute resource ID.
class InstanceSummary(BaseModel):
    id: UUID
    name: str
    region: str
    status: str
    provider: str | None = None
    simulated: bool = False
    operating_system: str | None = None
    vcpus: int | None = None
    memory_mib: int | None = None
    storage_gb: int | None = None


# Define the lifecycle action requested by the dashboard.
class InstanceActionRequest(BaseModel):
    action: InstanceAction


# Define what the REST routes need from a service scoped to the current user.
class InstanceService(Protocol):
    # Return the instances visible to the caller.
    def list_instances(self) -> list[InstanceSummary]: ...

    # Submit an action and return False if the instance is unavailable to the caller.
    def submit_action(self, instance_id: UUID, action: InstanceAction) -> bool: ...


# Provide the service through FastAPI dependency injection once it is wired up.
def get_instance_service(owner: OwnerDependency) -> InstanceService:
    if service := get_cloud_service(owner):
        return service
    raise HTTPException(status_code=503, detail="Instance management is not configured.")


InstanceServiceDependency = Annotated[InstanceService, Depends(get_instance_service)]


@app.get("/api/instances", responses={503: {"description": "Instance service unavailable"}})
# Return the instance summaries used by the dashboard.
def list_instances(service: InstanceServiceDependency) -> list[InstanceSummary]:
    return service.list_instances()


@app.post(
    "/api/instances/{instance_id}/actions",
    status_code=202,
    response_class=Response,
    responses={
        404: {"description": "Instance not found"},
        503: {"description": "Instance service unavailable"},
    },
)
# Submit a lifecycle action and acknowledge it once the service accepts it.
def perform_instance_action(
    instance_id: UUID,
    request: InstanceActionRequest,
    service: InstanceServiceDependency,
) -> Response:
    if not service.submit_action(instance_id, request.action):
        raise HTTPException(status_code=404, detail="Instance not found.")
    return Response(status_code=202)


# Load and reuse one agent graph per server process.
def get_graph():
    """Initialize the agent once per server process, on the first chat request."""
    # Lazy loading lets health checks and API docs work without Gemini credentials.
    from run_agent import build_graph

    with graph_lock:
        if not hasattr(app.state, "graph"):
            try:
                if dsn := getenv("DATABASE_URL"):
                    from agent.checkpointing import create_postgres_checkpointer

                    pool, saver = create_postgres_checkpointer(dsn)
                    try:
                        app.state.graph = build_graph(checkpointer=saver)
                    except BaseException:
                        pool.close()
                        raise
                    app.state.checkpoint_pool = pool
                else:
                    app.state.graph = build_graph()
            except KeyError as exc:
                if exc.args != ("GOOGLE_API_KEY",):
                    raise
                raise HTTPException(
                    status_code=503, detail="The AI agent is not configured."
                ) from exc
        return app.state.graph


@app.get("/health")
# Return a simple response callers can use to check that the API is running.
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/config")
def public_config() -> dict[str, bool | str]:
    """Expose feature availability only; never return credentials or account secrets."""
    cloud_mode = getenv("UNICOMPUTE_CLOUD_MODE", "")
    return {
        "ai_configured": bool(getenv("GOOGLE_API_KEY")),
        "auth_required": bool(getenv("DATABASE_URL")),
        "auth_configured": bool(getenv("SUPABASE_URL") and getenv("SUPABASE_PUBLISHABLE_KEY")),
        "aws_profile_configured": bool(getenv("UNICOMPUTE_AWS_PROFILE")),
        "aws_configured": cloud_mode == "aws",
        "cloud_mode": cloud_mode or "not_configured",
        "aws_region": getenv("AWS_DEFAULT_REGION", "us-east-2"),
        "local_demo": demo_mode(),
    }


@app.post("/api/chats", status_code=201, response_model=InitialReply)
# Start a new agent conversation and return its first reply.
def create_chat(request: ChatRequest, owner: OwnerDependency) -> dict:
    if owner is None and not demo_mode():
        raise HTTPException(503, "Chat persistence is not configured.")
    # LangGraph uses the chat ID to keep each conversation's checkpoints separate.
    chat_id = uuid4()
    result = get_graph().invoke(
        {"user_request": request.message},
        {"configurable": {"thread_id": str(chat_id)}},
    )
    reply = format_reply(chat_id, result)
    if owner is not None:
        owner.create_chat(chat_id, request.message, jsonable_encoder(reply))
    return reply


class ChatSummaryResponse(BaseModel):
    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ChatMessageResponse(BaseModel):
    id: UUID
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime


class ChatHistoryResponse(BaseModel):
    messages: list[ChatMessageResponse]
    pending: MissingDetail | PlanReview | None = None
    latest_reply: FollowUpReply | None = None


def persistent_owner(owner: OwnerStore | None) -> OwnerStore:
    if owner is None:
        raise HTTPException(503, "Chat persistence is not configured.")
    return owner


@app.get("/api/chats", response_model=list[ChatSummaryResponse])
def list_chats(owner: OwnerDependency):
    return persistent_owner(owner).list_chats()


@app.get("/api/chats/{chat_id}", response_model=ChatHistoryResponse)
def chat_history(chat_id: UUID, owner: OwnerDependency):
    messages = persistent_owner(owner).get_messages(chat_id)
    if messages is None:
        raise ChatNotFound()
    graph = get_graph()
    snapshot = graph.get_state({"configurable": {"thread_id": str(chat_id)}})
    interrupts = [pending for task in snapshot.tasks for pending in task.interrupts]
    pending = format_reply(chat_id, {"__interrupt__": interrupts}) if interrupts else None
    last = owner.latest_reply(chat_id)
    return {"messages": messages, "pending": pending, "latest_reply": last}


# Convert a LangGraph result into the JSON response the frontend expects.
def format_reply(chat_id: UUID, result: dict) -> dict:
    if pending := result.get("__interrupt__"):
        current = pending[0]
        return {"chat_id": chat_id, "interrupt_id": current.id, **current.value}
    if result.get("approval_status") == "approved":
        return {"chat_id": chat_id, "type": "approved", "plan": result["plan_review"]}
    if message := result.get("response"):
        return {"chat_id": chat_id, "type": "message", "message": message}
    raise HTTPException(status_code=502, detail="The AI agent returned no reply.")


# Return an existing resource or retry submission with the original cloud request ID.
def submit_approved_launch(
    provisioning: ProvisioningService, chat_id: UUID, interrupt_id: str, launch: LaunchRecord
) -> dict:
    try:
        resource_id = launch.resource_id or provisioning.submit_launch(
            chat_id=chat_id, interrupt_id=interrupt_id, request_id=chat_id.hex
        )
    except LaunchUnavailable as exc:
        raise HTTPException(
            status_code=503, detail="Launch submission unavailable. Retry the same approval."
        ) from exc
    return {
        "chat_id": chat_id,
        "type": "approved",
        "plan": launch.review,
        "launch_status": "accepted",
        "resource_id": resource_id,
        "provider": getattr(provisioning, "mode", None),
        "simulated": getattr(provisioning, "mode", None) == "simulated",
    }


@app.post("/api/chats/{chat_id}/messages", response_model=FollowUpReply)
# Validate the reply against the pending question or plan and resume the conversation.
def continue_chat(
    chat_id: UUID,
    request: Annotated[Clarify | RevisePlan | ApprovePlan, Field(discriminator="action")],
    provisioning: ProvisioningServiceDependency,
    owns_chat: ChatOwnershipDependency,
    owner: OwnerDependency,
) -> dict:
    from langgraph.types import Command

    # Only an explicitly enabled local demo can proceed without an ownership provider.
    if owns_chat is None:
        if provisioning is not None or not demo_mode():
            raise HTTPException(status_code=503, detail="Chat ownership is not configured.")
    elif not owns_chat(chat_id):
        raise HTTPException(status_code=404, detail="Chat not found.")

    config = {"configurable": {"thread_id": str(chat_id)}}
    request_payload = request.model_dump(mode="json")
    owned_lock = owner.lock_chat(chat_id) if owner is not None else nullcontext()
    with chat_locks[chat_id.int % len(chat_locks)], owned_lock:
        if owner is not None and (previous := owner.get_turn(chat_id, request.interrupt_id)):
            if previous.request != request_payload:
                raise TurnConflict()
            return previous.reply

        def retain(reply: dict) -> dict:
            if owner is None:
                return reply
            user_text = (
                request.message if isinstance(request, Clarify)
                else request.changes if isinstance(request, RevisePlan)
                else "Approve plan"
            )
            return owner.save_turn(
                chat_id, request.interrupt_id, request_payload, jsonable_encoder(reply), user_text,
            ).reply

        launch = (
            provisioning.get_launch(chat_id=chat_id, interrupt_id=request.interrupt_id)
            if provisioning is not None else None
        )
        if launch is not None and not isinstance(request, ApprovePlan):
            raise HTTPException(status_code=409, detail="This plan was already approved.")
        if launch is not None and launch.resource_id is not None:
            return retain(submit_approved_launch(provisioning, chat_id, request.interrupt_id, launch))

        graph = get_graph()
        snapshot = graph.get_state(config, subgraphs=provisioning is not None)
        paused_task = next(
            (task for task in snapshot.tasks if any(
                interrupt.id == request.interrupt_id for interrupt in task.interrupts
            )),
            None,
        )
        # A saved approval can still be submitted if its graph already advanced or expired.
        if launch is not None and paused_task is None:
            return retain(submit_approved_launch(provisioning, chat_id, request.interrupt_id, launch))
        if (owner is not None and provisioning is None and isinstance(request, ApprovePlan)
                and paused_task is None and snapshot.values.get("approval_status") == "approved"):
            saved = owner.get_launch(chat_id=chat_id, interrupt_id=request.interrupt_id)
            if saved is not None:
                return retain({"chat_id": chat_id, "type": "approved", "plan": saved.review,
                               "launch_status": "not_configured", "resource_id": None})
        if not snapshot.values:
            raise HTTPException(status_code=404, detail="Chat not found.")

        # Match the pending interrupt so an old form cannot approve a revised plan.
        if paused_task is None:
            raise HTTPException(status_code=409, detail="This reply is no longer current.")
        pending = next(item for item in paused_task.interrupts if item.id == request.interrupt_id)

        if pending.value["type"] == "missing_detail" and isinstance(request, Clarify):
            answer = request.message
        elif pending.value["type"] == "approval" and not isinstance(request, Clarify):
            answer = request.model_dump(exclude={"interrupt_id"})
        else:
            raise HTTPException(status_code=409, detail="That action does not match the current question.")

        # Record the exact approval before advancing, even with cloud launch disabled.
        if isinstance(request, ApprovePlan) and launch is None:
            if provisioning is not None:
                launch = provisioning.save_pending_launch(
                    chat_id=chat_id, interrupt_id=request.interrupt_id,
                    launch=LaunchRecord(
                        plan=paused_task.state.values["vm_plan"], review=pending.value["plan"]
                    ),
                )
            elif owner is not None:
                # Ask for nested state only at an actual approval, not on every turn.
                approval = graph.get_state(config, subgraphs=True)
                task = next(t for t in approval.tasks
                            if any(i.id == request.interrupt_id for i in t.interrupts))
                owner.save_pending_launch(
                    chat_id=chat_id, interrupt_id=request.interrupt_id,
                    plan=task.state.values["vm_plan"], review=pending.value["plan"],
                )

        result = graph.invoke(Command(resume=answer), config)
        if launch is not None and result.get("approval_status") == "approved":
            return retain(submit_approved_launch(provisioning, chat_id, request.interrupt_id, launch))
        return retain(format_reply(chat_id, result))
