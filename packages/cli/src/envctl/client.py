"""Calls to the platform API, with its error responses turned into one exception."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx2


class ApiError(Exception):
    def __init__(self, status: int, message: str, reasons: list[str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.reasons = reasons or []


def _error(response: httpx2.Response) -> ApiError:
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if response.status_code == 401:
        return ApiError(401, "not signed in or session expired: run `envctl login`")
    # The backend says "error"; FastAPI validation says "detail"; API Gateway says "message".
    message = (
        body.get("error") or body.get("detail") or body.get("message") or response.reason_phrase
    )
    if not isinstance(message, str):
        message = "invalid request: " + "; ".join(str(item.get("msg", item)) for item in message)
    return ApiError(response.status_code, message, body.get("reasons"))


class Api:
    def __init__(self, http: httpx2.Client, token: Callable[[], str]) -> None:
        self._http = http
        self._token = token

    def _call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> Any:
        response = self._http.request(
            method,
            path,
            json=body,
            params=params,
            headers={"Authorization": f"Bearer {self._token()}"},
        )
        if response.status_code >= 400:
            raise _error(response)
        return response.json() if response.content else None

    def create(
        self,
        environment_id: str,
        request_id: str,
        template: str,
        template_version: str,
        size: str,
        expires_at: datetime,
    ) -> dict[str, Any]:
        return dict(
            self._call(
                "POST",
                "/environments",
                {
                    "environment_id": environment_id,
                    "request_id": request_id,
                    "template": template,
                    "template_version": template_version,
                    "size": size,
                    "expires_at": expires_at.isoformat(),
                },
            )
        )

    def get(self, environment_id: str) -> dict[str, Any]:
        return dict(self._call("GET", f"/environments/{environment_id}"))

    def list_environments(self, state: str | None = None) -> list[dict[str, Any]]:
        return list(self._call("GET", "/environments", params={"state": state} if state else None))

    def audit(self, environment_id: str) -> list[dict[str, Any]]:
        return list(self._call("GET", f"/environments/{environment_id}/audit"))

    def plan(self, environment_id: str, revision: dict[str, str]) -> dict[str, Any]:
        return dict(self._call("POST", f"/environments/{environment_id}/plan", revision))

    def approve(
        self, environment_id: str, plan_sha256: str, request_revision: int
    ) -> dict[str, Any]:
        body = {"plan_sha256": plan_sha256, "request_revision": request_revision}
        return dict(self._call("POST", f"/environments/{environment_id}/approve", body))

    def reject(self, environment_id: str) -> dict[str, Any]:
        return dict(self._call("POST", f"/environments/{environment_id}/reject"))

    def destroy(self, environment_id: str) -> dict[str, Any]:
        return dict(self._call("POST", f"/environments/{environment_id}/destroy"))

    def request_drift_check(self, environment_id: str) -> dict[str, Any]:
        return dict(self._call("POST", f"/environments/{environment_id}/drift-check"))

    def set_provisioning(self, enabled: bool) -> None:
        self._call("PUT", "/admin/provisioning", {"enabled": enabled})
