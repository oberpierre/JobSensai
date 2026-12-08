"""Reads a mapping or overlay learning task off its queue, before any lease is taken."""

import json
from dataclasses import dataclass

from llm.mapping_learning import budget_chars


@dataclass(frozen=True)
class MappingTask:
    """A mapping or overlay task whose every field has been validated."""

    domain: str
    url: str
    document: dict | list
    mapping_type: str
    overlay_key: str | None


@dataclass(frozen=True)
class DroppedTask:
    """Why a task is dropped, as the arguments its caller logs the drop with."""

    log_args: tuple


def _overlay_task_problem(task: dict, host: str, queue_name: str) -> str | None:
    """Why *task* is malformed in its overlay keys, or None when it is well formed."""
    carries = [key for key in ("extends", "company_key") if task.get(key)]
    if task["artifact"] == "mapping":
        return f"a mapping carries {carries}" if carries else None
    if len(carries) < 2:
        return "an overlay needs extends and company_key"
    if queue_name != "extraction_learning_tasks":
        return "an overlay rides only extraction_learning_tasks"
    if str(task["company_key"]).split("/")[0].lower() != host.lower():
        return "company_key is not on the task's domain"
    return None


def read_mapping_task(task: dict, queue_name: str) -> MappingTask | DroppedTask:
    """Validate *task*, which carries an ``artifact`` key, as it rode *queue_name*."""
    # A JSON null is a present key with a wrong value, and must be
    # dropped here: task.get() would return None for this and for an
    # absent key alike, routing a null artifact to the adapter path.
    if task["artifact"] not in ("mapping", "overlay"):
        return DroppedTask(
            (
                "Dropping task on %s: artifact=%r is not 'mapping' or 'overlay'"
                " (domain=%s url=%s)",
                queue_name,
                task.get("artifact"),
                task.get("domain"),
                task.get("url"),
            )
        )

    # Never the netloc fallback the adapter path uses: the registry looks up by
    # hostname, and a raw netloc can carry a port the registry
    # never registered a mapping under.
    domain = task.get("domain") or None
    if not domain:
        return DroppedTask(
            (
                "Dropping %s task on %s: no domain (url=%s)",
                task["artifact"],
                queue_name,
                task.get("url"),
            )
        )

    url = task.get("url") or None
    if not url:
        return DroppedTask(
            (
                "Dropping %s task on %s: no url (domain=%s)",
                task["artifact"],
                queue_name,
                domain,
            )
        )

    body = task.get("body") or None
    if not body:
        return DroppedTask(
            (
                "Dropping %s task on %s: no body (domain=%s url=%s)",
                task["artifact"],
                queue_name,
                domain,
                url,
            )
        )

    problem = _overlay_task_problem(task, domain, queue_name)
    if problem:
        return DroppedTask(
            (
                "Dropping %s task on %s: %s (domain=%s url=%s)",
                task["artifact"],
                queue_name,
                problem,
                domain,
                url,
            )
        )
    overlay_key = task["company_key"] if task["artifact"] == "overlay" else None

    if queue_name == "discovery_learning_tasks":
        mapping_type = "index"
    elif queue_name == "extraction_learning_tasks":
        mapping_type = "detail"
    else:
        # LLMWorker consumes only those two queues, so this is a
        # guard against a caller's bug rather than a real path.
        return DroppedTask(
            (
                "Dropping %s task for %s: %s is not a learning queue",
                task["artifact"],
                domain,
                queue_name,
            )
        )

    # Knowable without inspecting the task, so it runs here rather
    # than before any task is read, where it would drop every
    # HTML discovery and extraction task too on a misconfigured knob.
    knob = "INDEX_NUM_CTX" if mapping_type == "index" else "EXTRACTION_NUM_CTX"
    budget = budget_chars(mapping_type)
    if budget <= 0:
        return DroppedTask(
            (
                "Dropping %s task for %s: %s yields a budget of %d chars; fix %s",
                task["artifact"],
                domain,
                knob,
                budget,
                knob,
            )
        )

    # The data axis, separate from the configuration checks above:
    # a producer that already parsed the body lands here rather than
    # in the generic handler, which would report "Unexpected error".
    try:
        document = json.loads(body)
    except (json.JSONDecodeError, TypeError) as exc:
        return DroppedTask(
            (
                "Dropping %s task for %s: body is not JSON: %s",
                task["artifact"],
                domain,
                exc,
            )
        )
    if not isinstance(document, (dict, list)):
        return DroppedTask(
            (
                "Dropping %s task for %s: body is %s, not an object or array",
                task["artifact"],
                domain,
                type(document).__name__,
            )
        )

    return MappingTask(domain, url, document, mapping_type, overlay_key)
