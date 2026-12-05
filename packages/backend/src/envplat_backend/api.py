"""HTTP API: FastAPI routes behind the API Gateway JWT authorizer."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from functools import cache
from typing import Annotated, Any, Literal

import boto3
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from mangum import Mangum
from pydantic import AwareDatetime, Field, ValidationError

from envplat_backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ProvisioningDisabledError,
    describe,
)
from envplat_backend.identity import Caller, caller_from_claims
from envplat_backend.service import EnvironmentService
from envplat_backend.store import Store
from envplat_backend.views import EnvironmentView, environment_view
from envplat_contracts.errors import (
    ApprovalExpiredError,
    ApprovalMismatchError,
    ContractError,
    InvalidTransitionError,
    PolicyViolationError,
    SelfApprovalError,
)
from envplat_contracts.models import (
    Contract,
    EnvironmentId,
    Sha256,
)
from envplat_contracts.states import EnvironmentState


class Health(Contract):
    status: Literal["ok"]


# Allowed values are checked by the service, which records every refusal.
Name = Annotated[str, Field(min_length=1, max_length=64)]


class CreateEnvironment(Contract):
    environment_id: EnvironmentId
    request_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{1,64}$")]
    template: Name
    template_version: Name
    size: Name
    expires_at: AwareDatetime


class Revision(Contract):
    size: Name | None = None
    expires_at: AwareDatetime | None = None


class ApproveBody(Contract):
    plan_sha256: Sha256
    request_revision: int


class ProvisioningSetting(Contract):
    enabled: bool


app = FastAPI(title="Environment platform API", version="1.0.0")

_STATUS = {
    ForbiddenError: 403,
    SelfApprovalError: 403,
    NotFoundError: 404,
    ConflictError: 409,
    InvalidTransitionError: 409,
    ApprovalMismatchError: 409,
    ApprovalExpiredError: 409,
    ProvisioningDisabledError: 409,
    PolicyViolationError: 422,
}


@app.exception_handler(ContractError)
@app.exception_handler(ForbiddenError)
@app.exception_handler(NotFoundError)
@app.exception_handler(ConflictError)
@app.exception_handler(ProvisioningDisabledError)
async def _decision_error(_request: Request, error: Exception) -> JSONResponse:
    status = next((code for kind, code in _STATUS.items() if isinstance(error, kind)), 409)
    body: dict[str, Any] = {"error": str(error)}
    if isinstance(error, PolicyViolationError):
        body["reasons"] = error.reasons
    return JSONResponse(status_code=status, content=body)


@app.exception_handler(ValidationError)
async def _validation_error(_request: Request, error: ValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422, content={"error": "invalid request", "detail": describe(error)}
    )


@cache
def _default_service() -> EnvironmentService:
    store = Store(boto3.client("dynamodb"), os.environ["CONTROL_TABLE"])
    return EnvironmentService(store, lambda: datetime.now(UTC))


def get_service() -> EnvironmentService:
    return _default_service()


def get_caller(request: Request) -> Caller:
    """Read the claims API Gateway validated; requests without them never reach a route."""
    event = request.scope.get("aws.event") or {}
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims")
    if not claims:
        raise HTTPException(status_code=401, detail="missing identity")
    return caller_from_claims(claims)


CallerDep = Annotated[Caller, Depends(get_caller)]
ServiceDep = Annotated[EnvironmentService, Depends(get_service)]


@app.get("/health")
def health() -> Health:
    return Health(status="ok")


@app.post("/environments", status_code=201)
def create_environment(
    body: CreateEnvironment, caller: CallerDep, service: ServiceDep, response: Response
) -> EnvironmentView:
    environment, created = service.request(caller, **body.model_dump())
    if not created:
        response.status_code = 200
    return environment_view(environment)


@app.get("/environments")
def list_environments(
    caller: CallerDep, service: ServiceDep, state: EnvironmentState | None = None
) -> list[EnvironmentView]:
    return [environment_view(e) for e in service.list(caller, state)]


@app.get("/environments/{environment_id}")
def get_environment(environment_id: str, caller: CallerDep, service: ServiceDep) -> EnvironmentView:
    return environment_view(service.get(caller, environment_id))


@app.get("/environments/{environment_id}/audit")
def get_audit(environment_id: str, caller: CallerDep, service: ServiceDep) -> list[dict[str, Any]]:
    return service.audit_events(caller, environment_id)


@app.post("/environments/{environment_id}/plan")
def plan_environment(
    environment_id: str, caller: CallerDep, service: ServiceDep, body: Revision | None = None
) -> EnvironmentView:
    revision = body.model_dump(exclude_none=True) if body else None
    return environment_view(service.plan(caller, environment_id, revision or None))


@app.post("/environments/{environment_id}/approve")
def approve_environment(
    environment_id: str, body: ApproveBody, caller: CallerDep, service: ServiceDep
) -> EnvironmentView:
    return environment_view(service.approve(caller, environment_id, **body.model_dump()))


@app.post("/environments/{environment_id}/reject")
def reject_environment(
    environment_id: str, caller: CallerDep, service: ServiceDep
) -> EnvironmentView:
    return environment_view(service.reject(caller, environment_id))


@app.post("/environments/{environment_id}/destroy")
def destroy_environment(
    environment_id: str, caller: CallerDep, service: ServiceDep
) -> EnvironmentView:
    return environment_view(service.destroy(caller, environment_id))


@app.post("/environments/{environment_id}/drift-check", status_code=202)
def request_drift_check(
    environment_id: str, caller: CallerDep, service: ServiceDep
) -> EnvironmentView:
    return environment_view(service.request_drift_check(caller, environment_id))


@app.put("/admin/provisioning", status_code=204)
def set_provisioning(body: ProvisioningSetting, caller: CallerDep, service: ServiceDep) -> None:
    service.set_provisioning(caller, body.enabled)


handle = Mangum(app, lifespan="off")
