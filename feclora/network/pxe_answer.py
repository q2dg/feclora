"""Validate declarative PXE answer documents.

Answer documents contain a repository ID, never credentials. For coordinated
restore the coordinator resolves and reads that repository; Clients receive
the verified image through the deployment data plane and do not access the
restore origin.
"""
from __future__ import annotations

import json


class PXEAnswerError(ValueError):
    """An uploaded or downloaded PXE answer document is invalid."""


MAX_ANSWER_BYTES = 64 * 1024


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PXEAnswerError(f"duplicate answer field: {key}")
        result[key] = value
    return result


def validate_pxe_answer(value: object) -> dict[str, object]:
    """Validate the single supported shared DeploymentJob answer contract."""
    if not isinstance(value, dict):
        raise PXEAnswerError("PXE answer document must be a JSON object")
    from feclora.deployment.job import DeploymentJob, JobValidationError
    try:
        job = DeploymentJob.from_dict(value)
    except JobValidationError as exc:
        raise PXEAnswerError(f"invalid shared DeploymentJob: {exc}") from exc
    if (job.operation != "restore"
            or job.transport not in {"unicast", "multicast", "auto"}
            or job.start_policy != "automatic"
            or job.confirm_destructive is not True):
        raise PXEAnswerError(
            "shared answer requires an explicitly confirmed automatic image restore DeploymentJob"
        )
    if (job.boot_method == "pxe"
            and (job.admission_mode != "unattended"
                 or job.authorized_clients or job.target_bindings
                 or "target_bindings" in value)):
        raise PXEAnswerError(
            "PXE shared answers require unattended dynamic admission without MAC allowlists or per-client targets"
        )
    return job.to_dict()

def parse_pxe_answer(raw: bytes | str) -> dict[str, object]:
    """Parse bounded UTF-8 JSON, rejecting duplicate keys and non-object roots."""
    if isinstance(raw, str):
        try:
            encoded = raw.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise PXEAnswerError("PXE answer is not valid UTF-8") from exc
    elif isinstance(raw, bytes):
        encoded = raw
    else:
        raise PXEAnswerError("PXE answer must be bytes or text")
    if not encoded or len(encoded) > MAX_ANSWER_BYTES:
        raise PXEAnswerError("PXE answer must be non-empty and at most 64 KiB")
    try:
        value = json.loads(encoded.decode("utf-8"), object_pairs_hook=_unique_object)
    except PXEAnswerError:
        raise
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise PXEAnswerError(f"PXE answer is not valid UTF-8 JSON: {exc}") from exc
    return validate_pxe_answer(value)
