from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, fields
from pathlib import Path
from threading import Lock
from typing import Any

from . import __version__
from .batch import read_jobs
from .config import load_codex_local, load_config
from .errors import CommandError
from .http_client import Codex2APIClient
from .image_info import image_info
from .images import final_output_path, image_sources_to_urls, save_asset_url, save_response_images
from .jobs import (
    DEFAULT_DOWNLOAD_TIMEOUT, DEFAULT_QUEUE_TIMEOUT, FAILED_JOB_STATUSES, TERMINAL_JOB_STATUSES,
    get_job, get_job_results, job_failure, job_params, job_snapshot, response_job, response_job_id, save_job_assets,
    validate_job_id, validate_timeout, wait_job,
)
from .paths import contained_output, ensure_distinct_outputs, is_output_link, output_targets, resolve_output
from .payloads import (
    ImageOptions, clean_background_prompt, edit_payload, generation_payload, job_payload,
    model_capabilities, parse_size, select_route,
)

ROUTES = {"generate": "/images/generations", "edit": "/images/edits", "job": "/images/jobs"}
_PROGRESS_LOCK = Lock()


@dataclass(frozen=True)
class PreparedRequest:
    mode: str
    payload: dict[str, Any]
    options: ImageOptions
    out: Path | None
    out_dir: Path | None
    auto_retry: bool
    route_reason: str


def print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def client_from_args(args: argparse.Namespace) -> Codex2APIClient:
    if args.codex_local:
        if args.env_file or args.base_url or args.api_key:
            raise CommandError("--codex-local cannot be combined with other connection options")
        return Codex2APIClient(load_codex_local())
    return Codex2APIClient(load_config(env_file=Path(args.env_file) if args.env_file else None,
                                      base_url=args.base_url, api_key=args.api_key))


def build_options(args: argparse.Namespace, row: dict[str, Any] | None = None) -> ImageOptions:
    row = row or {}
    defaults = ImageOptions()
    values: dict[str, Any] = {}
    for field in fields(ImageOptions):
        value = row[field.name] if field.name in row else getattr(args, field.name, getattr(defaults, field.name))
        if isinstance(getattr(defaults, field.name), str):
            if not isinstance(value, str):
                raise CommandError(f"{field.name} must be a string")
            value = value.strip()
            if field.name not in {"model", "style"}:
                value = value.lower()
            if field.name == "output_format" and value == "jpg":
                value = "jpeg"
        values[field.name] = value
    return ImageOptions(**values)


def row_bool(row: dict[str, Any], key: str, default: bool) -> bool:
    value = row.get(key, default)
    if type(value) is not bool:
        raise CommandError(f"{key} must be a JSON boolean")
    return value


def row_images(row: dict[str, Any]) -> tuple[str, ...]:
    if "images" in row and "input_images" in row:
        raise CommandError("use images or input_images, not both")
    raw = row.get("images", row.get("input_images", []))
    if not isinstance(raw, list) or any(not isinstance(value, str) for value in raw):
        raise CommandError("images/input_images must be an array of strings")
    return tuple(raw)


def load_manifest(path: str | None) -> object:
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CommandError("cannot read reference image manifest JSON") from exc


def prepare_request(
    args: argparse.Namespace, mode: str, *, row: dict[str, Any] | None = None,
    out: Path | None = None, out_dir: Path | None = None,
) -> PreparedRequest:
    options = build_options(args, row)
    values = row or {}
    prompt = values.get("prompt", getattr(args, "prompt", ""))
    if not isinstance(prompt, str):
        raise CommandError("prompt must be a string")
    if row_bool(values, "clean_background", getattr(args, "clean_background", False)):
        prompt = clean_background_prompt(prompt)
    sources = row_images(values) if row is not None else tuple(getattr(args, "image", None) or ())
    manifest = values.get("input_images_manifest") if row is not None else load_manifest(getattr(args, "manifest", None))
    if mode not in {"auto", "generate", "edit", "job"}:
        raise CommandError(f"unknown mode: {mode}")
    if mode == "generate" and (sources or manifest):
        raise CommandError("generate does not accept reference images; use edit or job")
    if mode == "edit" and not sources:
        raise CommandError("edit requires reference images")
    route = values.get("route", getattr(args, "route", None))
    if route is not None and not isinstance(route, str):
        raise CommandError("route must be a string")
    if mode == "job" and route not in (None, "auto", "job"):
        raise CommandError("job mode cannot be combined with route=images")
    if route is None:
        route = "auto" if mode == "auto" else "images"
    if not sources and manifest:
        raise CommandError("a manifest requires reference images")
    mode, reason = select_route(options, "job" if mode == "job" else route,
                                edit=bool(sources), images_mode=args.images_mode)
    images = image_sources_to_urls(sources, queued=mode == "job")
    if mode == "generate":
        payload = generation_payload(prompt, options)
    elif mode == "edit":
        payload = edit_payload(prompt, images, options, manifest)
    else:
        payload = job_payload(prompt, images, options, manifest)
    if out is not None:
        resolve_output(out)
        out = final_output_path(out, options.output_format)
        output_targets(out, options.n)
    if out_dir is not None:
        out_dir = out_dir.expanduser()
        if out_dir.exists() and not out_dir.is_dir():
            raise CommandError("out_dir must be a directory")
        # The eventual filenames are resolved and checked again before any download/write.
        for path in (out_dir, *out_dir.parents):
            if is_output_link(path):
                raise CommandError("output directory must not traverse a link")
        out_dir = out_dir.resolve()
    return PreparedRequest(mode, payload, options, out, out_dir,
                           row_bool(values, "auto_retry", getattr(args, "auto_retry", False)), reason)


def dry_run_report(prepared: PreparedRequest) -> dict[str, Any]:
    payload = dict(prepared.payload)
    if "images" in payload:
        payload["images"] = [{"image_url": f"<image {index}>"} for index, _ in enumerate(payload["images"], 1)]
    if "input_images" in payload:
        payload["input_images"] = [f"<image {index}>" for index, _ in enumerate(payload["input_images"], 1)]
    return {"dry_run": True, "route": ROUTES[prepared.mode], "route_reason": prepared.route_reason,
            "mode": prepared.mode, "payload": payload,
            "planned_outputs": [str(path) for path in output_targets(prepared.out, prepared.options.n)] if prepared.out else [],
            "out_dir": str(prepared.out_dir) if prepared.out_dir else None}


def saved_report(saved: list[Path], *, model: str, requested_n: int, size: str = "auto", strict_size: bool = False, warning: str = "") -> dict[str, Any]:
    images = [image_info(path) for path in saved]
    warnings = [warning] if warning else []
    if requested_n != len(saved):
        warnings.append(f"requested {requested_n} images, saved {len(saved)}")
    expected = parse_size(size) if strict_size else None
    if expected and any((image["width"], image["height"]) != expected for image in images):
        warnings.append(f"actual output does not match requested canvas {size}; files retained, no local resizing")
    return {"ok": not warnings, "model": model, "saved": [str(path) for path in saved], "images": images,
            "requested_n": requested_n, "completed_n": len(saved), "warning": "; ".join(warnings)}


def record_observations(
    report: dict[str, Any], client: Codex2APIClient, response: dict[str, Any],
    *, options: ImageOptions | None = None, is_job: bool = False,
) -> None:
    """Keep requested parameters, gateway observations and physical files distinct."""
    def clean(value: Any) -> str | None:
        return client.redact(value.strip()) if isinstance(value, str) and value.strip() else None

    params = job_params(response) if is_job and options is None else {}
    requested_model = options.model if options else clean(params.get("model"))
    quality = options.quality if options else clean(params.get("quality"))
    size = options.size if options else clean(params.get("size"))
    items = response.get("assets" if is_job else "data") or []
    observations = []
    differences: list[str] = []
    quality_status = "not_requested" if quality in {None, "auto"} else "unreported"
    reported_qualities = []
    for index, item in enumerate(items, 1):
        item_quality = clean(item.get("quality"))
        measured = item_quality or clean(response.get("quality"))
        reported_qualities.append(measured)
        image_model = clean(item.get("image_model")) or clean(response.get("image_model"))
        image_model = image_model or clean(response.get("image_reported_model"))
        observations.append({
            "quality": measured, "image_model": image_model,
            "quality_source": ("asset" if is_job else "item") if item_quality else ("response" if measured else None),
            "asset_model": clean(item.get("model")) if is_job else None,
            "size": clean(item.get("actual_size")) or clean(item.get("size")) or clean(response.get("size")),
        })
        if quality not in {None, "auto"} and measured and measured != "auto" and measured != quality:
            quality_status = "mismatch"
            differences.append(f"image {index}: requested quality {quality}, recorded {measured}")
        if image_model and requested_model and image_model != requested_model:
            differences.append(f"image {index}: requested model {requested_model}, reported {image_model}")
    if quality_status == "unreported" and reported_qualities and all(q == quality for q in reported_qualities):
        quality_status = "matched"
    if size and size != "auto":
        for index, image in enumerate(report.get("images", []), 1):
            actual = f"{image['width']}x{image['height']}"
            if size != actual:
                differences.append(f"image {index}: requested {size}, saved {actual}")
    sent = clean(response.get("image_sent_model"))
    if requested_model and sent and sent != requested_model:
        differences.append(f"requested model {requested_model}, gateway sent {sent}")
    report.update({
        "requested_model": requested_model, "requested_quality": quality, "requested_size": size,
        "sent_model": sent,
        "driver_model": clean(response.get("image_driver_model")),
        "response_model": clean(response.get("upstream_response_model" if is_job else "model")),
        "quality_status": quality_status, "observations": observations, "differences": differences,
    })
    if is_job:
        report["route"] = ROUTES["job"]
        if isinstance(response.get("duration_ms"), int):
            report["server_duration_ms"] = response["duration_ms"]


def print_job_progress(snapshot: dict[str, Any]) -> None:
    line = json.dumps({"event": "job_progress", **snapshot}, ensure_ascii=False)
    with _PROGRESS_LOCK:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()


def wait_for_job(client: Codex2APIClient, args: argparse.Namespace, job_id: int, *, auto_retry: bool,
                 requested_n: int | None = None) -> dict[str, Any]:
    try:
        return wait_job(client, job_id, args.timeout, args.poll_interval,
                        queue_timeout=args.queue_timeout, execution_timeout=args.execution_timeout,
                        on_progress=print_job_progress if args.progress else None, requested_n=requested_n,
                        auto_retry=auto_retry, max_attempts=args.max_attempts)
    except KeyboardInterrupt as exc:
        raise CommandError("client wait interrupted; server task was not cancelled", error_kind="job_interrupted",
                           job_id=job_id, details={"next_command": f"job wait {job_id}", "server_task_cancelled": False}) from exc


def download_job_report(
    client: Codex2APIClient, args: argparse.Namespace, job: dict[str, Any], out: Path | None, out_dir: Path | None, *,
    options: ImageOptions | None = None,
) -> dict[str, Any]:
    snapshot = job_snapshot(job)
    job_id, status = snapshot["job_id"], snapshot["status"]
    if status not in TERMINAL_JOB_STATUSES:
        raise CommandError("job is still active; wait for a terminal state before downloading", error_kind="job_active",
                           job_id=job_id, details={**snapshot, "next_command": f"job wait {job_id}"})
    terminal_error = job_failure(client, job) if status in FAILED_JOB_STATUSES else None
    if terminal_error is not None and not snapshot["asset_count"]:
        raise terminal_error
    params = job_params(job) if options is None else {}
    model = options.model if options is not None else params.get("model", "unknown")
    size = options.size if options is not None else params.get("size", "auto")
    strict = options.strict_size if options is not None else params.get("strict_size")
    if not isinstance(model, str) or not isinstance(size, str) or (strict is not None and type(strict) is not bool):
        raise CommandError("invalid job model, size or strict_size metadata", error_kind="invalid_response", job_id=job_id)
    if strict is not False:
        parse_size(size)
    requested = options.n if options is not None else snapshot["requested_outputs"]
    ack = getattr(args, "ack", False)
    if ack and (status != "succeeded" or not any(a.get("delete_after_read") for a in job.get("assets") or [])):
        raise CommandError("--ack requires a successful delete_after_read job", job_id=job_id)
    try:
        saved = save_job_assets(client, job, out, out_dir, args.download_timeout, request_timeout=args.timeout,
                                delivery=getattr(args, "delivery", "assets"))
    except CommandError as error:
        error.job_id = job_id
        if terminal_error is not None:
            error.details["job_error"] = terminal_error.as_dict()
        raise
    warnings = [client.redact(str(job.get("warning") or ""))]
    if snapshot["completed_outputs"] != len(saved):
        warnings.append(f"server reports {snapshot['completed_outputs']} completed outputs, saved {len(saved)}")
    if snapshot["requested_outputs"] != requested:
        warnings.append(f"server reports {snapshot['requested_outputs']} requested outputs, client requested {requested}")
    report = saved_report(saved, model=client.redact(model), requested_n=requested, size=size,
                          strict_size=strict is not False, warning="; ".join(w for w in warnings if w))
    report.update({**snapshot, "mode": "job"})
    record_observations(report, client, job, options=options, is_job=True)
    if ack:
        report["acknowledged"] = False
        if report["ok"] and not report["differences"]:
            try:
                client.request_json("POST", f"/images/jobs/{job_id}/ack", timeout=args.timeout)
                report["acknowledged"] = True
            except CommandError as error:
                report.update(ok=False, error=error.as_dict(), warning="files saved; acknowledgement not confirmed")
        elif report["ok"]:
            report.update(ok=False, warning="files saved with differences; acknowledgement withheld")
    if terminal_error is not None:
        report.update({"ok": False, "error": terminal_error.as_dict()})
    return report


def run_prepared(client: Codex2APIClient, args: argparse.Namespace, prepared: PreparedRequest) -> dict[str, Any]:
    started = time.monotonic()
    deadline = started + args.timeout
    response, attempts = client.request_with_retry("POST", ROUTES[prepared.mode], prepared.payload, timeout=args.timeout,
                                                  auto_retry=prepared.auto_retry, max_attempts=args.max_attempts)
    job_id: int | None = None
    try:
        if prepared.mode == "job":
            job_id = response_job_id(response)
            job = wait_for_job(client, args, job_id, auto_retry=prepared.auto_retry, requested_n=prepared.options.n)
            report = download_job_report(client, args, job, prepared.out, prepared.out_dir, options=prepared.options)
        else:
            assert prepared.out is not None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CommandError("generation completed but download budget exhausted", outcome_unknown=True)
            saved = save_response_images(client, response, prepared.out, remaining)
            report = saved_report(saved, model=prepared.options.model, requested_n=prepared.options.n,
                                  warning=client.redact(str(response.get("warning") or "")))
            record_observations(report, client, response, options=prepared.options)
            if isinstance(response.get("usage"), dict):
                report["usage"] = response["usage"]
        report.update({"mode": prepared.mode, "attempts": attempts, "route": ROUTES[prepared.mode],
                       "route_reason": prepared.route_reason, "elapsed_ms": round(1000 * (time.monotonic() - started))})
        return report
    except CommandError as error:
        if job_id is not None:
            error.job_id = job_id
        error.details.setdefault("attempts", attempts)
        raise


def read_models(client: Codex2APIClient, args: argparse.Namespace) -> list[str]:
    response, _ = client.request_with_retry("GET", "/models", timeout=args.timeout, auto_retry=args.auto_retry, max_attempts=args.max_attempts)
    data = response.get("data")
    if not isinstance(data, list):
        raise CommandError("models response does not contain a data array")
    return [client.redact(item["id"]) for item in data if isinstance(item, dict) and isinstance(item.get("id"), str)]


def image_catalog(names: list[str]) -> list[dict[str, Any]]:
    return [model_capabilities(name) for name in names if name.lower().startswith(("gpt-image-", "grok-imagine"))]


def cmd_models(args: argparse.Namespace) -> int:
    names = read_models(client_from_args(args), args)
    if args.details:
        print_json({"models": image_catalog(names), "generation_verified": False})
    else:
        for name in names:
            print(name)
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    defaults = ImageOptions()
    pillow = importlib.metadata.version("Pillow")
    try:
        installed = importlib.metadata.version("codex2api-image")
    except importlib.metadata.PackageNotFoundError:
        installed = None
    environment_ok = installed == __version__ and pillow.split(".")[0] == "13"
    report: dict[str, Any] = {
        "ok": False, "version": __version__, "python": platform.python_version(),
        "venv": sys.prefix != sys.base_prefix, "pillow": pillow, "installed_version": installed,
        "environment_ok": environment_ok,
        "default_model": defaults.model, "default_quality": defaults.quality,
        "route": "auto", "images_mode_assumption": args.images_mode,
        "health": None, "authenticated": None, "generation_verified": False,
    }
    try:
        client = client_from_args(args)
        report["health"] = client.health(args.timeout)
        names = read_models(client, args)
        report.update(authenticated=True, image_models=len(image_catalog(names)), default_visible=defaults.model in names)
        report["ok"] = environment_ok and report["health"] and report["default_visible"]
    except CommandError as error:
        if error.status_code in (401, 403):
            report["authenticated"] = False
        report["error"] = {"kind": error.error_kind or "configuration", "message": error.message,
                           "status_code": error.status_code}
    print_json(report)
    return 0 if report["ok"] else 1


def cmd_job_results(args: argparse.Namespace) -> int:
    report = get_job_results(client_from_args(args), args.ids, args.timeout)
    print_json(report)
    return 0 if report["ok"] else 1


def cmd_image(args: argparse.Namespace) -> int:
    prepared = prepare_request(args, args.command, out=Path(args.out) if args.out else None,
                               out_dir=Path(args.out_dir) if getattr(args, "out_dir", None) else None)
    if args.dry_run:
        print_json(dry_run_report(prepared))
        return 0
    report = run_prepared(client_from_args(args), args, prepared)
    print_json(report)
    return 0 if report["ok"] else 1


def cmd_job_submit(args: argparse.Namespace) -> int:
    prepared = prepare_request(args, "job")
    if args.dry_run:
        print_json(dry_run_report(prepared))
        return 0
    client = client_from_args(args)
    response, attempts = client.request_with_retry("POST", "/images/jobs", prepared.payload, timeout=args.timeout,
                                                  auto_retry=prepared.auto_retry, max_attempts=args.max_attempts)
    job_id = response_job_id(response)
    try:
        job = response_job(response)
        if "requested_outputs" not in job and not job.get("params_json"):
            job = {**job, "requested_outputs": prepared.options.n}
        snapshot = job_snapshot(job)
    except CommandError as error:
        error.job_id = job_id
        error.details["next_command"] = f"job status {job_id}"
        raise
    print_json({**snapshot, "attempts": attempts, "route": ROUTES["job"],
                "requested_model": prepared.options.model, "requested_quality": prepared.options.quality,
                "requested_size": prepared.options.size})
    return 0


def cmd_job_wait(args: argparse.Namespace) -> int:
    out = resolve_output(Path(args.out)) if args.out else None
    out_dir = Path(args.out_dir) if args.out_dir else None
    client = client_from_args(args)
    job = wait_for_job(client, args, args.job_id, auto_retry=args.auto_retry)
    try:
        report = download_job_report(client, args, job, out, out_dir)
        print_json(report)
        return 0 if report["ok"] else 1
    except CommandError as error:
        error.job_id = args.job_id
        raise


def cmd_job_status(args: argparse.Namespace) -> int:
    client = client_from_args(args)
    job = get_job(client, args.job_id, args.timeout, auto_retry=args.auto_retry, max_attempts=args.max_attempts)
    snapshot = job_snapshot(job)
    warnings = [client.redact(str(job.get("warning") or ""))]
    if snapshot["status"] == "succeeded":
        if snapshot["completed_outputs"] != snapshot["requested_outputs"]:
            warnings.append(f"requested {snapshot['requested_outputs']} outputs, completed {snapshot['completed_outputs']}")
        if snapshot["asset_count"] != snapshot["completed_outputs"]:
            warnings.append(f"server reports {snapshot['completed_outputs']} completed outputs, lists {snapshot['asset_count']} assets")
    warning = "; ".join(w for w in warnings if w)
    report = {"ok": not warning, **snapshot, "warning": warning}
    record_observations(report, client, job, is_job=True)
    if snapshot["status"] in FAILED_JOB_STATUSES:
        report.update({"ok": False, "error": job_failure(client, job).as_dict()})
    print_json(report)
    return 0 if report["ok"] else 1


def cmd_job_download(args: argparse.Namespace) -> int:
    out = resolve_output(Path(args.out)) if args.out else None
    out_dir = Path(args.out_dir) if args.out_dir else None
    client = client_from_args(args)
    job = get_job(client, args.job_id, args.timeout, auto_retry=args.auto_retry, max_attempts=args.max_attempts)
    try:
        report = download_job_report(client, args, job, out, out_dir)
        print_json(report)
        return 0 if report["ok"] else 1
    except CommandError as error:
        error.job_id = args.job_id
        raise


def cmd_asset_save(args: argparse.Namespace) -> int:
    target = resolve_output(Path(args.out))
    saved = save_asset_url(client_from_args(args), args.url, target, args.timeout)
    print_json({"ok": True, "saved": [str(saved)], "images": [image_info(saved)]})
    return 0


def prepare_batch(args: argparse.Namespace) -> list[PreparedRequest]:
    rows = read_jobs(Path(args.input))
    if not rows:
        raise CommandError("batch must contain at least one job")
    allowed = {field.name for field in fields(ImageOptions)} | {
        "mode", "route", "prompt", "out", "images", "input_images", "input_images_manifest", "auto_retry", "clean_background",
    }
    prepared: list[PreparedRequest] = []
    planned_paths: list[Path] = []
    for index, row in enumerate(rows, 1):
        try:
            if set(row) - allowed:
                raise CommandError("unknown batch field(s): " + ", ".join(sorted(set(row) - allowed)))
            mode = row.get("mode", "auto")
            if not isinstance(mode, str):
                raise CommandError("batch mode must be a string")
            name = row.get("out", f"{index:03d}.png")
            if not isinstance(name, str):
                raise CommandError("batch out must be a relative filename")
            out = contained_output(Path(args.out_dir), name)
            item = prepare_request(args, mode.strip().lower(), row=row, out=out)
            prepared.append(item)
            assert item.out is not None
            planned_paths.extend(output_targets(item.out, item.options.n))
        except CommandError as error:
            error.details["index"] = index
            raise
    ensure_distinct_outputs(planned_paths)
    return prepared


def cmd_batch(args: argparse.Namespace) -> int:
    if args.concurrency < 1:
        raise CommandError("concurrency must be at least 1")
    prepared = prepare_batch(args)
    if args.dry_run:
        print_json({"dry_run": True, "jobs": [dry_run_report(item) for item in prepared]})
        return 0
    client = client_from_args(args)
    results: list[dict[str, Any]] = [{} for _ in prepared]
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {pool.submit(run_prepared, client, args, item): index for index, item in enumerate(prepared)}
        for future in as_completed(futures):
            index = futures[future]
            try:
                result = future.result()
            except CommandError as error:
                result = {"ok": False, "error": error.as_dict()}
            except Exception as error:
                result = {"ok": False, "error": {"message": client.redact(str(error)), "error_kind": "unexpected_error"}}
            result["index"] = index + 1
            results[index] = result
    failed = sum(not item["ok"] for item in results)
    print_json({"results": results, "failed": failed})
    return 1 if failed else 0


def cmd_info(args: argparse.Namespace) -> int:
    print_json([image_info(Path(path)) for path in args.image])
    return 0


def add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--codex-local", action="store_true", help="Use the active loopback Codex provider in memory")
    parser.add_argument("--base-url")
    parser.add_argument("--api-key", help="Prefer CODEX2API_API_KEY in the env file; never place keys in shell history")
    parser.add_argument("--env-file")
    parser.add_argument("--timeout", type=float, default=900,
                        help="HTTP/retry budget in seconds; not the total job wait budget (default: 900)")
    parser.add_argument("--auto-retry", action="store_true")
    parser.add_argument("--max-attempts", type=int, default=3)


def add_download_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--download-timeout", type=float, default=DEFAULT_DOWNLOAD_TIMEOUT,
                        help="Separate total job asset download budget in seconds (default: 900)")


def add_wait_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--poll-interval", type=float, default=2)
    parser.add_argument("--queue-timeout", type=float, default=DEFAULT_QUEUE_TIMEOUT,
                        help="Client queue wait budget in seconds (default: 900)")
    parser.add_argument("--execution-timeout", type=float,
                        help="Execution wait budget from first observed running state (default: 900 x requested outputs)")
    parser.add_argument("--progress", action=argparse.BooleanOptionalAction, default=True,
                        help="Emit status/count changes as JSON lines to stderr; stdout remains the final result")
    add_download_options(parser)


def add_image_options(parser: argparse.ArgumentParser) -> None:
    defaults = ImageOptions()
    for name in ("model", "size", "quality", "output_format", "response_format", "background", "moderation", "style", "upscale", "upscale_fit"):
        parser.add_argument("--" + name.replace("_", "-"), default=getattr(defaults, name))
    parser.add_argument("--output-compression", type=int)
    parser.add_argument("--storage-mode", choices=("legacy", "temporary", "delete_after_read"), default="")
    parser.add_argument("--retention-seconds", type=int)
    parser.add_argument("--n", type=int, default=1)
    parser.add_argument("--strict-size", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--clean-background", action="store_true")


def add_output(parser: argparse.ArgumentParser) -> None:
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--out")
    output.add_argument("--out-dir")


def add_routing(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--route", choices=("auto", "images", "job"), help="Choose the endpoint before submission")
    parser.add_argument("--images-mode", choices=("native", "bridge"), default="native",
                        help="Validation profile for synchronous Images; never changes the server")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="codex2api image CLI (v3.2.9 Images and queued jobs)")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    models = sub.add_parser("models")
    add_common(models)
    models.add_argument("--details", action="store_true", help="List visible image IDs and client capabilities as JSON")
    models.set_defaults(func=cmd_models)
    doctor = sub.add_parser("doctor", help="Check runtime, health, authentication and visible models without generating")
    add_common(doctor)
    doctor.add_argument("--images-mode", choices=("native", "bridge"), default="native")
    doctor.set_defaults(func=cmd_doctor, timeout=10)
    for name in ("auto", "generate", "edit"):
        command = sub.add_parser(name)
        add_common(command)
        add_image_options(command)
        add_routing(command)
        add_wait_options(command)
        command.add_argument("--prompt", required=True)
        command.add_argument("--out", required=True)
        command.add_argument("--dry-run", action="store_true")
        if name in ("auto", "edit"):
            command.add_argument("--image", action="append", required=name == "edit")
            command.add_argument("--manifest")
        command.set_defaults(func=cmd_image)
    batch = sub.add_parser("batch")
    add_common(batch)
    add_image_options(batch)
    add_routing(batch)
    batch.add_argument("--input", required=True)
    batch.add_argument("--out-dir", required=True)
    batch.add_argument("--concurrency", type=int, default=2)
    add_wait_options(batch)
    batch.add_argument("--dry-run", action="store_true")
    batch.set_defaults(func=cmd_batch)
    jobs = sub.add_parser("job").add_subparsers(dest="job_command", required=True)
    for name in ("submit", "run"):
        command = jobs.add_parser(name)
        add_common(command)
        add_image_options(command)
        command.add_argument("--prompt", required=True)
        command.add_argument("--image", action="append")
        command.add_argument("--manifest")
        command.add_argument("--dry-run", action="store_true")
        if name == "run":
            add_output(command)
            add_wait_options(command)
        command.set_defaults(func=cmd_job_submit if name == "submit" else cmd_image, images_mode="native")
    results = jobs.add_parser("results", help="Query 1–500 existing jobs without downloading any assets")
    add_common(results)
    results.add_argument("ids", nargs="+", type=int)
    results.set_defaults(func=cmd_job_results)
    wait = jobs.add_parser("wait")
    add_common(wait)
    wait.add_argument("job_id", type=int)
    add_output(wait)
    add_wait_options(wait)
    wait.set_defaults(func=cmd_job_wait)
    status = jobs.add_parser("status", help="Read job metadata once, without downloading or submitting")
    add_common(status)
    status.add_argument("job_id", type=int)
    status.set_defaults(func=cmd_job_status)
    download = jobs.add_parser("download", help="Download existing assets from a terminal job; never submit or wait")
    add_common(download)
    download.add_argument("job_id", type=int)
    add_output(download)
    delivery = download.add_mutually_exclusive_group()
    delivery.add_argument("--delivery", choices=("assets", "output"), default="assets",
                          help="Download via signed assets or the non-consuming job output endpoint")
    delivery.add_argument("--ack", action="store_true",
                          help="Consume delete_after_read assets only after complete verified local delivery")
    add_download_options(download)
    download.set_defaults(func=cmd_job_download)
    save = sub.add_parser("asset").add_subparsers(dest="asset_command", required=True).add_parser("save")
    add_common(save)
    save.add_argument("--url", required=True)
    save.add_argument("--out", required=True)
    save.set_defaults(func=cmd_asset_save)
    info = sub.add_parser("info")
    info.add_argument("image", nargs="+")
    info.set_defaults(func=cmd_info)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        for name in ("timeout", "poll_interval", "queue_timeout", "execution_timeout", "download_timeout"):
            value = getattr(args, name, None)
            if value is not None:
                validate_timeout(value, name.replace("_", " "))
        if hasattr(args, "job_id"):
            validate_job_id(args.job_id)
        if getattr(args, "max_attempts", 1) < 1:
            raise CommandError("max_attempts must be at least 1")
        return args.func(args)
    except CommandError as error:
        print(json.dumps({"ok": False, "error": error.as_dict()}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, UnicodeError, ValueError) as error:
        print(json.dumps({"ok": False, "error": {"message": str(error), "error_kind": "local_error"}}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
