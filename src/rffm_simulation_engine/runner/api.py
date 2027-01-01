"""The runner's side of the RFFM API (rffm-backend-api, routes under /api/runner)."""

import http.client
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

from rffm_simulation_engine import __version__

TIMEOUT_SECONDS = 20
# The kinds of work besides a model run and a plain calibration. The API gives a runner no job
# that needs something it does not name here.
# "provenance": the results of a run_model of WetSpa name the SHA-256 of its inputs, and its options
# can ask for analysis points and for certain inputs.
# "ensemble": a run_model of WetSpa can have many parameter sets.
FEATURES = ("inspection", "calibration_setup", "uploads", "provenance", "ensemble")


class ApiUnavailable(Exception):
    """No usable answer: the network is down, or the API is. Trying again can help."""


class AttemptEnded(Exception):
    """The API no longer wants this attempt: it was cancelled, or given to another runner."""


class ApiRefused(Exception):
    """The API refused the message. Sending it again would not help."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Job:
    id: str
    attempt_id: str
    type: str
    config_path: str
    # What the modeler chose, or the run config of a model run. Checked before use.
    options: Any = None


class Api:
    # http.client follows no redirects and uses no proxy, so data only goes to this address.
    def __init__(self, url: str, token: str) -> None:
        parts = urlsplit(url)
        https = parts.scheme == "https"
        # HTTPSConnection checks the certificate and the host name.
        self._connection = http.client.HTTPSConnection if https else http.client.HTTPConnection
        self._host = parts.hostname
        self._port = parts.port or (443 if https else 80)
        self._headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}

    def take_next(self, more: tuple[str, ...] = (), wetspa: str | None = None) -> Job | None:
        """``more`` names what this computer can do besides ``FEATURES``, and ``wetspa`` the
        installed package of WetSpa."""
        about = {"version": __version__, "features": (*FEATURES, *more), "wetspa": wetspa}
        data = self._send("POST", "/api/runner/jobs/next", about)
        if data is None:
            return None
        try:
            return Job(
                **{key: str(data[key]) for key in ("id", "attempt_id", "type", "config_path")},
                options=data.get("options"),
            )
        except (KeyError, TypeError, AttributeError):
            raise ApiUnavailable("The answer is not a job. Is this the RFFM API?") from None

    def heartbeat(self, job: Job, log: list[str], news: dict | None = None) -> dict:
        """Report that the job still runs. The answer tells if it was cancelled."""
        data = self._send("POST", self._attempt(job, "heartbeat"), {"log": log} | (news or {}))
        return data if isinstance(data, dict) else {}

    def send_failure(self, job: Job, error: str, log: list[str], code: str | None = None) -> None:
        body = {"error": error[:2000], "log": log} | ({"code": code} if code else {})
        self._send("POST", self._attempt(job, "failure"), body)

    def send_results(self, job: Job, content: bytes) -> None:
        self._send("PUT", self._attempt(job, "results"), content)

    def send_basins(self, basins: dict) -> None:
        self._send("PUT", "/api/runner/basins", basins)

    def remove_basins(self) -> None:
        self._send("DELETE", "/api/runner/basins", b"")

    def send_projects(self, projects: dict) -> None:
        self._send("PUT", "/api/runner/projects", projects)

    def remove_projects(self) -> None:
        self._send("DELETE", "/api/runner/projects", b"")

    def boundary_file(self, sha256: str, max_bytes: int) -> bytes:
        """A file that a person uploaded, and that the active run of this computer names."""
        path = f"/api/runner/boundary-files/{quote(sha256, safe='')}"
        status, content = self._request("GET", path, None, max_bytes)
        if status == 200:
            return content
        raise self._problem(status, content)

    @staticmethod
    def _attempt(job: Job, message: str) -> str:
        job_id, attempt_id = quote(job.id, safe=""), quote(job.attempt_id, safe="")
        return f"/api/runner/jobs/{job_id}/attempts/{attempt_id}/{message}"

    def _send(self, method: str, path: str, body: Any) -> Any:
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        status, answer = self._request(method, path, content)
        if status == 204:
            return None
        if status == 200 and (data := _json(answer)) is not None:
            return data
        raise self._problem(status, answer)

    def _request(
        self, method: str, path: str, content: bytes | None, max_bytes: int | None = None
    ) -> tuple[int, bytes]:
        connection = self._connection(self._host, self._port, timeout=TIMEOUT_SECONDS)
        try:
            connection.request(method, path, content, self._headers)
            response = connection.getresponse()
            return response.status, response.read(max_bytes and max_bytes + 1)
        except (OSError, http.client.HTTPException) as error:
            raise ApiUnavailable(f"No connection to the API ({error}).") from None
        finally:
            connection.close()

    @staticmethod
    def _problem(status: int, answer: bytes) -> Exception:
        data = _json(answer)
        detail = data.get("detail") if isinstance(data, dict) else None
        if status == 409:
            return AttemptEnded(detail or "The API no longer wants this attempt.")
        if 400 <= status < 500 and status not in (408, 429):
            return ApiRefused(
                f"The API refused the message ({status}): {detail or 'no reason given'}",
                status,
            )
        return ApiUnavailable(f"The API answered with status {status}.")


def _json(content: bytes) -> Any:
    try:
        return json.loads(content)
    except ValueError:
        return None
