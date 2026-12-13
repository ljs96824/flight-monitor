"""Create a private, verifiable backup of flight-monitor runtime state."""

from __future__ import annotations

from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from typing import Callable
from uuid import uuid4

from atomic_json_store import JSON_READ_ERRORS, parse_json_text
from backup_status import record_backup_created
from config_loader import RuntimeConfigError, validate_runtime_config
from collection_singleflight import (
    acquire_collection_singleflight,
    resolve_collection_lock_path,
)
from local_file_lock import file_lock
from readonly_snapshot import SQLITE_FILENAMES, create_readonly_snapshot, sha256_file


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DATA_ROOT = PROJECT_ROOT / "data"
MANIFEST_VERSION = "runtime_backup_manifest_v1"
FORENSIC_MANIFEST_VERSION = "runtime_forensic_manifest_v1"
SQLITE_SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")
_MANAGED_SQLITE_SIDECARS = frozenset(
    f"{db}{suffix}" for db in SQLITE_FILENAMES for suffix in SQLITE_SIDECAR_SUFFIXES
)
_FORENSIC_TRANSIENT_PATTERNS = ("*.lock", "*.tmp", "*.partial-*")

RUNTIME_BACKUP_SPEC = {
    "version": "runtime_backup_v2",
    "required_core": (
        "prices.db",
        "observations.sqlite3",
        "subscriptions.json",
        "api_usage.json",
        "runtime_config.yaml",
    ),
    "business_state": (
        "feedback.json",
        "price_calendar",
        "pushed_plans",
        "basket_state.json",
        "basket_sentinel.json",
        "signals_history.jsonl",
        "delivery_receipts.json",
        "low_price_notice_state.json",
        "api_usage_conflict.log",
    ),
    "evidence": (
        "payloads",
        "logs/rounds",
    ),
    "diagnostics": (
        "monitor.log",
        "analysis_log.jsonl",
        "notifications_log.txt",
    ),
    "excluded_exact": (
        "backup_status.json",
        "ops_alert_state.json",
        "basket.log",
        "debug_response.json",
        "form_normalization_baseline_before_ux31.json",
        "last_signals.json",
        "live_run_console.txt",
        "monitor_stdout.log",
        "p7_form_capture_candidate.json",
        "page_results.json",
        "raw_responses.jsonl",
        "run_latest.lo",
        "run_latest.log",
        "serpapi_audit_dry_run.json",
        "serpapi_capability_audit_20260814.json",
        "source_health.json",
        "two_phase_basket_final_20260722.log",
        "two_phase_live_20260722.log",
        "two_phase_live_final_20260722.log",
        "two_phase_live_final_after_fix_20260722.log",
        "two_phase_live_replay_20260722.log",
        "ui_smoke_latest.log",
        "ux31_preview_stderr.log",
        "ux31_preview_stdout.log",
        "ux3_preview_stderr.log",
        "ux3_preview_stdout.log",
    ),
    "excluded_prefixes": (
        "cache",
        "pii_scrub_backups",
        "snapshots",
        "ui-smoke-artifacts",
        "ux31_preview",
    ),
    "excluded_patterns": (
        "*.lock",
        "*.bak",
        "*.tmp",
    ),
}

_ROUND_LOG_PATTERN = re.compile(r"^(\d{8})\.log$")
_TIMESTAMPED_COPY_PATTERN = re.compile(r"\.(?:json|yaml|yml|log|jsonl|txt)\.bak\.[0-9][0-9T_-]*$")
_INTERRUPTED_WRITE_PATTERN = re.compile(r"\.(?:partial-|restore-|tmp-)[0-9a-fA-F]+$")
_MANAGED_JSON_DIRECTORIES = {
    "price_calendar": "business_state",
    "pushed_plans": "business_state",
    "pushed_plans/return_only": "business_state",
    "payloads": "evidence",
}
_MANAGED_DIRECTORY_PATHS = frozenset((*_MANAGED_JSON_DIRECTORIES, "logs", "logs/rounds"))


class RuntimeBackupError(RuntimeError):
    """Base error for runtime backup operations."""


class RequiredRuntimeStateMissing(RuntimeBackupError):
    """A required runtime artifact is absent."""


class UnknownRuntimePathsError(RuntimeBackupError):
    """Strict classification found runtime data outside the spec."""


class InvalidBackupOutput(RuntimeBackupError):
    """The output directory can recurse into the project or is ambiguous."""


class InvalidBackupLabel(RuntimeBackupError):
    """The optional operator label is not a safe archive-name slug."""


class RuntimeStateValidationError(RuntimeBackupError):
    """A source artifact is unreadable, invalid, or unsafe to capture."""


@dataclass(frozen=True)
class CaptureItem:
    source: Path
    source_rel: str
    archive_path: str
    kind: str
    required: bool
    is_directory: bool = False


def _is_within(candidate: Path, parent: Path) -> bool:
    try:
        candidate.relative_to(parent)
    except ValueError:
        return False
    return True


def validate_output_directory(
    output_dir: str | Path,
    *,
    project_root: str | Path = PROJECT_ROOT,
    data_root: str | Path = DEFAULT_DATA_ROOT,
) -> Path:
    supplied = Path(output_dir).expanduser()
    if not supplied.is_absolute():
        raise InvalidBackupOutput("--output-dir必须是绝对路径")
    output = supplied.resolve()
    project = Path(project_root).resolve()
    data = Path(data_root).resolve()
    if _is_within(output, project) or _is_within(output, data):
        raise InvalidBackupOutput("--output-dir不得位于project_root或data_root内")
    return output


def _matches_pattern(relative: str, pattern: str) -> bool:
    path = PurePosixPath(relative)
    return path.match(pattern) or any(PurePosixPath(part).match(pattern) for part in path.parts)


def _classify(relative: str) -> str | None:
    value = relative.strip("/")
    parts = value.split("/")
    top = parts[0]
    if value in _MANAGED_SQLITE_SIDECARS or value in RUNTIME_BACKUP_SPEC["excluded_exact"]:
        return "excluded"
    if top in RUNTIME_BACKUP_SPEC["excluded_prefixes"]:
        return "excluded"
    if any(
        part.endswith((".tmp", ".lock", ".bak"))
        or _TIMESTAMPED_COPY_PATTERN.search(part)
        or (part.startswith(".") and _INTERRUPTED_WRITE_PATTERN.search(part))
        for part in parts
    ):
        return "excluded"
    if value in RUNTIME_BACKUP_SPEC["required_core"]:
        return "required_core"
    if value in RUNTIME_BACKUP_SPEC["business_state"] and value not in _MANAGED_JSON_DIRECTORIES:
        return "business_state"
    if value in RUNTIME_BACKUP_SPEC["diagnostics"]:
        return "diagnostics"
    if value == "logs":
        return "evidence_parent"

    parent, _, leaf = value.rpartition("/")
    if value in _MANAGED_JSON_DIRECTORIES:
        return _MANAGED_JSON_DIRECTORIES[value]
    if parent in _MANAGED_JSON_DIRECTORIES and not leaf.startswith(".") and leaf.endswith(".json"):
        return _MANAGED_JSON_DIRECTORIES[parent]
    if value == "logs/rounds" or (parent == "logs/rounds" and _is_valid_dated_round_log(leaf)):
        return "evidence"

    if len(parts) == 1 and (
        re.fullmatch(r"snapshot.*\.json|.*_diff\.json", value)
        or re.fullmatch(r"subscriptions\.json\.(?:bak\..+|backup-[0-9T_-]+)", value)
    ):
        return "excluded"
    return None


def _archive_path_for(relative: str, tier: str) -> str:
    if tier == "required_core":
        if relative in {"subscriptions.json", "runtime_config.yaml"}:
            return f"state/{relative}"
        return f"core_snapshot/{relative}"
    if tier == "business_state":
        return f"state/{relative}"
    if relative == "payloads" or relative.startswith("payloads/"):
        suffix = relative.removeprefix("payloads").lstrip("/")
        return "delivery/payloads" + (f"/{suffix}" if suffix else "")
    if relative == "logs/rounds" or relative.startswith("logs/rounds/"):
        suffix = relative.removeprefix("logs/rounds").lstrip("/")
        return "diagnostics/round_logs" + (f"/{suffix}" if suffix else "")
    return f"diagnostics/{relative}"


def _relative_paths(data_root: Path) -> list[tuple[Path, str, bool]]:
    rows = []
    for current, directories, files in os.walk(data_root, followlinks=False):
        current_path = Path(current)
        for name in sorted(directories):
            path = current_path / name
            relative = path.relative_to(data_root).as_posix()
            rows.append((path, relative, True))
            if path.is_symlink() or path.is_junction():
                directories.remove(name)
        for name in sorted(files):
            path = current_path / name
            relative = path.relative_to(data_root).as_posix()
            rows.append((path, relative, False))
    return rows


def _dated_round_log(name: str):
    match = _ROUND_LOG_PATTERN.fullmatch(name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def _is_valid_dated_round_log(name: str) -> bool:
    return _dated_round_log(name) is not None


def _round_log_selected(relative: str, *, today, round_log_days: int) -> bool:
    observed_day = _dated_round_log(PurePosixPath(relative).name)
    if observed_day is None or round_log_days <= 0:
        return False
    cutoff = today - timedelta(days=max(0, int(round_log_days) - 1))
    return cutoff <= observed_day <= today


def scan_runtime_state(
    data_root: str | Path,
    *,
    include_payloads: bool = True,
    round_log_days: int = 7,
    include_diagnostics: bool = False,
    strict: bool = True,
    today=None,
) -> dict:
    root = Path(data_root)
    if not root.is_dir():
        raise RequiredRuntimeStateMissing(f"运行数据目录不存在: {root}")
    missing = [
        name
        for name in RUNTIME_BACKUP_SPEC["required_core"]
        if not (root / name).is_file()
    ]
    if missing:
        raise RequiredRuntimeStateMissing("缺少必需运行状态: " + ", ".join(missing))

    current_day = today or datetime.now().astimezone().date()
    selected: list[CaptureItem] = []
    unknown: list[str] = []
    classified: dict[str, str] = {}
    present_configured = set()

    for path, relative, is_directory in _relative_paths(root):
        tier = _classify(relative)
        if tier is None:
            unknown.append(relative)
            continue
        classified[relative] = tier
        if path.is_symlink():
            unknown.append(f"{relative} (symlink)")
            continue
        if tier == "excluded":
            continue
        if path.is_junction():
            unknown.append(f"{relative} (junction)")
            continue
        if is_directory != (relative in _MANAGED_DIRECTORY_PATHS) or (not is_directory and not path.is_file()):
            unknown.append(relative)
            continue
        for configured in RUNTIME_BACKUP_SPEC["business_state"]:
            if relative == configured or relative.startswith(f"{configured}/"):
                present_configured.add(configured)

        include = False
        if tier in {"required_core", "business_state"}:
            include = True
        elif tier == "evidence":
            if relative == "payloads" or relative.startswith("payloads/"):
                include = include_payloads
            elif relative == "logs/rounds":
                include = round_log_days > 0
            elif relative.startswith("logs/rounds/"):
                include = _round_log_selected(
                    relative,
                    today=current_day,
                    round_log_days=round_log_days,
                )
        elif tier == "diagnostics":
            include = include_diagnostics
        if include:
            selected.append(
                CaptureItem(
                    source=path,
                    source_rel=relative,
                    archive_path=_archive_path_for(relative, tier),
                    kind=tier,
                    required=tier == "required_core",
                    is_directory=is_directory,
                )
            )

    if strict and unknown:
        raise UnknownRuntimePathsError(
            "data目录存在未分类路径: " + ", ".join(sorted(set(unknown)))
        )

    absent = []
    for relative in RUNTIME_BACKUP_SPEC["business_state"]:
        if relative not in present_configured and not (root / relative).exists():
            absent.append(
                {
                    "path": _archive_path_for(relative, "business_state"),
                    "source_rel": relative,
                    "kind": "business_state",
                    "required": False,
                    "present": False,
                    "status": "absent",
                    "entry_type": "directory" if "." not in Path(relative).name else "file",
                    "bytes": None,
                    "sha256": None,
                    "integrity_check": None,
                    "user_version": None,
                    "table_rows": None,
                }
            )
    for relative, included in (
        ("payloads", include_payloads),
        ("logs/rounds", round_log_days > 0),
    ):
        if not included or not (root / relative).exists():
            status = "absent" if included else "omitted_by_config"
            absent.append(
                {
                    "path": _archive_path_for(relative, "evidence"),
                    "source_rel": relative,
                    "kind": "evidence",
                    "required": False,
                    "present": False,
                    "status": status,
                    "entry_type": "directory",
                    "bytes": None,
                    "sha256": None,
                    "integrity_check": None,
                    "user_version": None,
                    "table_rows": None,
                }
            )
    for relative in RUNTIME_BACKUP_SPEC["diagnostics"]:
        if not include_diagnostics or not (root / relative).exists():
            status = "absent" if include_diagnostics else "omitted_by_config"
            absent.append(
                {
                    "path": _archive_path_for(relative, "diagnostics"),
                    "source_rel": relative,
                    "kind": "diagnostics",
                    "required": False,
                    "present": False,
                    "status": status,
                    "entry_type": "file",
                    "bytes": None,
                    "sha256": None,
                    "integrity_check": None,
                    "user_version": None,
                    "table_rows": None,
                }
            )
    return {
        "selected": selected,
        "absent": absent,
        "unknown": sorted(set(unknown)),
        "classified": classified,
    }


def _strict_json(path: Path):
    # R26：与 read_json 同一读取口径(R25)；超长整数、嵌套过深与超过 MAX_JSON_NESTING 层同样按解析失败处理。
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = parse_json_text(handle.read())
        if path.name == "low_price_notice_state.json" and not isinstance(payload, dict):
            raise ValueError(f"{path.name} root must be an object")
        return payload
    except JSON_READ_ERRORS as exc:
        raise RuntimeStateValidationError(
            f"JSON解析失败: {path.name}: {type(exc).__name__}"
        ) from exc


def _strict_yaml(path: Path):
    try:
        import yaml

        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError, ValueError, RecursionError) as exc:
        raise RuntimeStateValidationError(
            f"YAML解析失败: {path.name}: {type(exc).__name__}"
        ) from exc
    if not isinstance(payload, dict):
        raise RuntimeStateValidationError(f"YAML根节点不是对象: {path.name}")
    if path.name == "runtime_config.yaml":
        try:
            validate_runtime_config(payload)
        except RuntimeConfigError as exc:
            raise RuntimeStateValidationError(
                f"运行配置校验失败: {path.name}: {exc}"
            ) from exc
    return payload


def _strict_jsonl(path: Path) -> int:
    count = 0
    line_number = 0
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                row = parse_json_text(line)
                if path.name == "api_usage_conflict.log" and not isinstance(row, dict):
                    raise ValueError(f"line {line_number} root is not an object")
                count += 1
    except JSON_READ_ERRORS as exc:
        raise RuntimeStateValidationError(
            f"JSONL解析失败: {path.name}:{line_number}: {type(exc).__name__}"
        ) from exc
    return count


def inspect_sqlite(path: str | Path) -> dict:
    source = Path(path)
    uri = f"{source.resolve().as_uri()}?mode=ro&immutable=1"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as connection:
            connection.execute("PRAGMA query_only=ON")
            integrity = str(
                connection.execute("PRAGMA integrity_check").fetchone()[0]
            )
            if integrity.lower() != "ok":
                raise RuntimeStateValidationError(
                    f"SQLite完整性检查失败: {source.name}={integrity}"
                )
            user_version = int(
                connection.execute("PRAGMA user_version").fetchone()[0]
            )
            table_names = [
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_schema "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            rows = {}
            for table_name in table_names:
                quoted = table_name.replace('"', '""')
                rows[table_name] = int(
                    connection.execute(
                        f'SELECT COUNT(*) FROM "{quoted}"'
                    ).fetchone()[0]
                )
    except sqlite3.Error as exc:
        raise RuntimeStateValidationError(
            f"SQLite验证失败: {source.name}: {type(exc).__name__}"
        ) from exc
    return {
        "integrity_check": integrity,
        "user_version": user_version,
        "table_rows": rows,
    }


def _entry_for_file(
    path: Path,
    *,
    archive_path: str,
    source_rel: str,
    kind: str,
    required: bool,
) -> dict:
    integrity = None
    user_version = None
    table_rows = None
    validation = None
    if path.name in {"prices.db", "observations.sqlite3"}:
        sqlite_info = inspect_sqlite(path)
        integrity = sqlite_info["integrity_check"]
        user_version = sqlite_info["user_version"]
        table_rows = sqlite_info["table_rows"]
        validation = "sqlite_integrity_ok"
    elif path.suffix.lower() == ".json":
        _strict_json(path)
        validation = "json_parsed"
    elif path.suffix.lower() == ".jsonl" or path.name == "api_usage_conflict.log":
        line_count = _strict_jsonl(path)
        validation = f"jsonl_parsed:{line_count}"
    elif path.suffix.lower() in {".yaml", ".yml"}:
        _strict_yaml(path)
        validation = "yaml_parsed"
    return {
        "path": archive_path,
        "source_rel": source_rel,
        "kind": kind,
        "required": bool(required),
        "present": True,
        "status": "captured",
        "entry_type": "file",
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "integrity_check": integrity,
        "user_version": user_version,
        "table_rows": table_rows,
        "validation": validation,
    }


def _entry_for_directory(item: CaptureItem) -> dict:
    return {
        "path": item.archive_path,
        "source_rel": item.source_rel,
        "kind": item.kind,
        "required": item.required,
        "present": True,
        "status": "captured",
        "entry_type": "directory",
        "bytes": 0,
        "sha256": None,
        "integrity_check": None,
        "user_version": None,
        "table_rows": None,
        "validation": None,
    }


def _copy_item(item: CaptureItem, staging: Path) -> None:
    destination = staging / PurePosixPath(item.archive_path)
    if item.is_directory:
        destination.mkdir(parents=True, exist_ok=True)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(item.source, destination, follow_symlinks=False)


def _git_commit(project_root: Path) -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=project_root,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return completed.stdout.strip() or "unknown"


def build_permission_quality_metadata(
    snapshot_dir: Path,
    *,
    data_root: str | Path = DEFAULT_DATA_ROOT,
) -> dict:
    from scripts.audit_permission_pollution import AFFECTED_ROUND_IDS, build_audit

    logs_dir = Path(data_root) / "logs" / "rounds"
    if not logs_dir.is_dir():
        return {
            "permission_quality_round_ids": list(AFFECTED_ROUND_IDS),
            "permission_quality_cells": [],
        }
    audit = build_audit(
        observations_db=snapshot_dir / "observations.sqlite3",
        prices_db=snapshot_dir / "prices.db",
        logs_dir=logs_dir,
        round_ids=AFFECTED_ROUND_IDS,
    )
    return {
        "permission_quality_round_ids": list(AFFECTED_ROUND_IDS),
        "permission_quality_cells": list(audit.get("affected_cells") or []),
    }


def build_replay_reports(
    snapshot_dir: Path,
    output_dir: Path,
    route: str,
    pair=None,
) -> dict[str, str]:
    from scripts.forecast_report import generate_report as generate_forecast
    from scripts.tcurve_report import generate_report as generate_tcurve

    output_dir.mkdir(parents=True, exist_ok=True)
    tcurve_text = generate_tcurve(
        db_path=snapshot_dir,
        route=route,
        airport_pair=pair,
    )
    forecast_text, _ = generate_forecast(
        db_path=snapshot_dir,
        route=route,
        airport_pair=pair,
    )
    payloads = {
        "tcurve_source.txt": tcurve_text.encode("utf-8"),
        "forecast_source.txt": forecast_text.encode("utf-8"),
    }
    hashes = {}
    for name, payload in payloads.items():
        path = output_dir / name
        path.write_bytes(payload)
        hashes[name] = sha256_file(path)
    return hashes


def _manifest(
    *,
    backup_id: str,
    created_at_utc: str,
    project_root: Path,
    files: list[dict],
    replay: dict | None = None,
) -> dict:
    return {
        "manifest_version": MANIFEST_VERSION,
        "runtime_backup_spec_version": RUNTIME_BACKUP_SPEC["version"],
        "backup_id": backup_id,
        "created_at_utc": created_at_utc,
        "git_commit": _git_commit(project_root),
        "python_version": platform.python_version(),
        "capture_consistency": {
            "collection_singleflight": True,
            "sqlite_online_backup": True,
            "json_locked_reads": True,
        },
        "files": files,
        "replay": replay or {"enabled": False},
    }


def _write_manifest(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _add_core_entries(staging: Path, entries: list[dict]) -> None:
    for name in ("prices.db", "observations.sqlite3", "api_usage.json"):
        entries.append(
            _entry_for_file(
                staging / "core_snapshot" / name,
                archive_path=f"core_snapshot/{name}",
                source_rel=name,
                kind="required_core",
                required=True,
            )
        )
    entries.append(
        _entry_for_file(
            staging / "core_snapshot" / "snapshot_manifest.json",
            archive_path="core_snapshot/snapshot_manifest.json",
            source_rel="generated:snapshot_manifest.json",
            kind="core_metadata",
            required=True,
        )
    )


def _refresh_copied_entries(
    staging: Path,
    selected: list[CaptureItem],
) -> list[dict]:
    entries = []
    core_names = {"prices.db", "observations.sqlite3", "api_usage.json"}
    for item in selected:
        if item.source_rel in core_names:
            continue
        target = staging / PurePosixPath(item.archive_path)
        if item.is_directory:
            if not any(
                other.source_rel.startswith(f"{item.source_rel}/")
                for other in selected
            ):
                entries.append(_entry_for_directory(item))
            continue
        entries.append(
            _entry_for_file(
                target,
                archive_path=item.archive_path,
                source_rel=item.source_rel,
                kind=item.kind,
                required=item.required,
            )
        )
    return entries


def _verify_staged_manifest_completeness(
    staging: Path, selected: list[CaptureItem], manifest: dict,
) -> None:
    error = "归档暂存文件集合与manifest不一致"
    files = [item for item in selected if not item.is_directory]
    expected = {item.archive_path: (item.source_rel, item.kind) for item in files}
    if len(expected) != len(files) or any(
        item.archive_path != _archive_path_for(item.source_rel, item.kind) for item in files
    ):
        raise RuntimeStateValidationError(error)
    for name in ("prices.db", "observations.sqlite3", "api_usage.json"):
        if expected.get(f"core_snapshot/{name}") != (name, "required_core"):
            raise RuntimeStateValidationError(error)
    expected["core_snapshot/snapshot_manifest.json"] = ("generated:snapshot_manifest.json", "core_metadata")
    for name in manifest["replay"].get("source_report_sha256", {}):
        expected[f"replay/{name}"] = (f"generated:{name}", "replay_evidence")

    rows = manifest["files"]
    paths = [item["path"] for item in rows]
    sources = [item["source_rel"] for item in rows if item["present"]]
    declared = {item["path"]: (item["source_rel"], item["kind"]) for item in rows
                if item["present"] and item["entry_type"] == "file"}
    actual = set()
    for path in staging.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise RuntimeStateValidationError(error)
        if path.is_file() and path != staging / "manifest.json":
            actual.add(path.relative_to(staging).as_posix())
    if len(paths) != len(set(paths)) or len(sources) != len(set(sources)) or declared != expected or actual != expected.keys():
        raise RuntimeStateValidationError(error)


def _atomic_text(path: Path, content: str, *, mode: int = 0o600) -> None:
    temporary = path.with_name(f".{path.name}.partial-{uuid4().hex}")
    try:
        with temporary.open("w", encoding="ascii", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _publish_archive(
    staging: Path, output: Path, backup_id: str, *, forensic: bool = False,
) -> tuple[Path, Path, str]:
    prefix = "flight-monitor-forensic" if forensic else "flight-monitor"
    final_archive = output / f"{prefix}-{backup_id}.tar.gz"
    temporary = output / f".{final_archive.name}.partial-{uuid4().hex}"
    try:
        with tarfile.open(temporary, "w:gz", format=tarfile.PAX_FORMAT, encoding="utf-8") as bundle:
            for path in sorted(staging.rglob("*"), key=lambda item: item.as_posix()):
                bundle.add(
                    path,
                    arcname=path.relative_to(staging).as_posix(),
                    recursive=False,
                )
        with temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, final_archive)
    finally:
        if temporary.exists():
            temporary.unlink()
    archive_hash = sha256_file(final_archive)
    checksum_path = Path(str(final_archive) + ".sha256")
    try:
        _atomic_text(
            checksum_path,
            f"{archive_hash}  {final_archive.name}\n",
            mode=0o600,
        )
    except Exception:
        checksum_path.unlink(missing_ok=True)
        final_archive.unlink(missing_ok=True)
        raise
    return final_archive, checksum_path, archive_hash


def _capture_phase_a(
    *,
    staging: Path,
    project_root: Path,
    data_root: Path,
    inventory: dict,
    backup_id: str,
    created_at_utc: str,
    permission_metadata_builder: Callable[[Path], dict],
) -> dict:
    entries: list[dict] = []
    feedback = data_root / "feedback.json"
    delivery_receipts = data_root / "delivery_receipts.json"
    low_price_notice = data_root / "low_price_notice_state.json"
    conflict_log = data_root / "api_usage_conflict.log"
    lock_paths = [
        data_root / "api_usage.json",
        data_root / "subscriptions.json",
        feedback,
        data_root / "runtime_config.yaml",
    ]
    if delivery_receipts.is_file():
        lock_paths.append(delivery_receipts)
    if low_price_notice.is_file():
        lock_paths.append(low_price_notice)

    with ExitStack() as locks:
        for path in lock_paths:
            locks.enter_context(file_lock(path))
        _strict_json(data_root / "api_usage.json")
        _strict_json(data_root / "subscriptions.json")
        if feedback.exists():
            _strict_json(feedback)
        if delivery_receipts in lock_paths:
            _strict_json(delivery_receipts)
        if low_price_notice in lock_paths:
            _strict_json(low_price_notice)
        _strict_yaml(data_root / "runtime_config.yaml")

        try:
            create_readonly_snapshot(
                "core_snapshot",
                source_dir=data_root,
                output_root=staging,
                generated_at=created_at_utc,
                metadata_builder=permission_metadata_builder,
            )
        except (sqlite3.Error, RuntimeError, TimeoutError) as exc:
            raise RuntimeStateValidationError(f"核心快照创建失败: {type(exc).__name__}") from exc
        # Writers timing out on the ledger can create the log during the SQLite snapshot.
        selected_items = list(inventory["selected"])
        absent_items = list(inventory["absent"])
        if os.path.lexists(conflict_log):
            if conflict_log.is_symlink() or conflict_log.is_junction() or not conflict_log.is_file():
                raise RuntimeStateValidationError("冲突审计日志不是普通文件")
            with file_lock(conflict_log):
                _strict_jsonl(conflict_log)
                conflict_item = next((item for item in selected_items if item.source_rel == conflict_log.name), None)
                if conflict_item is None:
                    conflict_item = CaptureItem(
                        source=conflict_log,
                        source_rel=conflict_log.name,
                        archive_path=_archive_path_for(conflict_log.name, "business_state"),
                        kind="business_state",
                        required=False,
                        is_directory=False,
                    )
                    selected_items.append(conflict_item)
                    absent_items = [row for row in absent_items if row["source_rel"] != conflict_log.name]
                _copy_item(conflict_item, staging)
        inventory["selected"] = selected_items
        inventory["absent"] = absent_items
        for item in selected_items:
            if item.source_rel in {"prices.db", "observations.sqlite3", "api_usage.json", "api_usage_conflict.log"}:
                continue
            _copy_item(item, staging)
        _add_core_entries(staging, entries)
        entries.extend(_refresh_copied_entries(staging, selected_items))
        entries.extend(absent_items)
        payload = _manifest(
            backup_id=backup_id,
            created_at_utc=created_at_utc,
            project_root=project_root,
            files=sorted(entries, key=lambda item: item["path"]),
        )
        _verify_staged_manifest_completeness(staging, selected_items, payload)
        _write_manifest(staging / "manifest.json", payload)
    return payload


def _normalize_backup_label(label: str | None) -> str | None:
    if label is None:
        return None
    value = str(label).strip()
    if not value:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", value):
        raise InvalidBackupLabel(
            "--label仅允许1-40位ASCII字母、数字、点、下划线或连字符"
        )
    return value


def _backup_id(timestamp: datetime, label: str | None = None) -> str:
    prefix = timestamp.strftime("%Y%m%dT%H%M%SZ")
    safe_label = _normalize_backup_label(label)
    if safe_label:
        prefix = f"{prefix}-{safe_label}"
    return f"{prefix}-{uuid4().hex[:8]}"


def _reject_forensic_links(path: Path) -> None:
    if any(part.is_symlink() or part.is_junction() for part in (path, *path.parents)):
        raise RuntimeStateValidationError("现场留存不允许符号链接或目录联接")


def _forensic_diagnosis(path: Path) -> str | None:
    try:
        if path.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            inspect_sqlite(path)
        elif path.suffix.lower() == ".json":
            _strict_json(path)
        elif path.suffix.lower() == ".jsonl" or path.name == "api_usage_conflict.log":
            _strict_jsonl(path)
        elif path.suffix.lower() in (".yaml", ".yml"):
            _strict_yaml(path)
    except RuntimeStateValidationError as exc:
        return type(exc.__cause__ or exc).__name__
    return None


def _capture_forensic(staging: Path, data: Path, backup_id: str, created_at_utc: str) -> dict:
    if not data.is_dir():
        raise RequiredRuntimeStateMissing("运行数据目录不存在")
    files = []
    issues = []
    with ExitStack() as locks:
        for name in ("api_usage.json", "subscriptions.json", "feedback.json", "runtime_config.yaml",
                     "backup_status.json", "ops_alert_state.json", "delivery_receipts.json", "low_price_notice_state.json",
                     "api_usage_conflict.log"):
            path = data / name
            lock = path.with_name(path.name + ".lock")
            _reject_forensic_links(path)
            _reject_forensic_links(lock)
            if path.is_file():
                locks.enter_context(file_lock(path))
        for path, relative, is_directory in _relative_paths(data):
            _reject_forensic_links(path)
            if not _is_within(path.resolve(), data):
                raise RuntimeStateValidationError("现场路径逃出数据目录")
            if is_directory or any(_matches_pattern(relative, pat) for pat in _FORENSIC_TRANSIENT_PATTERNS):
                continue
            if not path.is_file():
                raise RuntimeStateValidationError("现场存在非普通文件")
            archive_path = f"raw_data/{relative}"
            target = staging / archive_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            files.append({
                "path": archive_path, "source_rel": relative,
                "bytes": target.stat().st_size, "sha256": sha256_file(target),
            })
            if _classify(relative) is None:
                issues.append({"path": relative, "type": "unclassified"})
    # Diagnose the captured files, not the production originals. The registered
    # SQLite reader uses immutable=1 and cannot recover or checkpoint the image.
    for item in files:
        target = staging / item["path"]
        error = _forensic_diagnosis(target)
        if error is not None:
            issues.append({"path": item["source_rel"], "type": "validation", "error": error})
    captured = {item["source_rel"] for item in files}
    missing = sorted(set(RUNTIME_BACKUP_SPEC["required_core"]) - captured)
    issues.extend({"path": name, "type": "missing_required"} for name in missing)
    return {
        "manifest_version": FORENSIC_MANIFEST_VERSION,
        "backup_mode": "forensic",
        "healthy_backup": False,
        "backup_id": backup_id,
        "created_at_utc": created_at_utc,
        "missing_required": missing,
        "forensic_issues": issues,
        "files": files,
    }


def create_runtime_backup(
    *,
    output_dir: str | Path,
    project_root: str | Path = PROJECT_ROOT,
    data_root: str | Path | None = None,
    include_payloads: bool = True,
    round_log_days: int = 7,
    include_diagnostics: bool = False,
    strict: bool = True,
    replay_route: str | None = None,
    replay_pair: str | None = None,
    generated_at: str | None = None,
    permission_metadata_builder=None,
    report_builder=None,
    lock_path: str | Path | None = None,
    before_archive=None,
    _existing_gate=None,
    status_path: str | Path | None = None,
    label: str | None = None,
    forensic: bool = False,
) -> dict:
    supplied_project = Path(project_root)
    project = supplied_project.resolve()
    supplied_data = Path(data_root or project / "data")
    if forensic:
        if replay_route is not None or replay_pair is not None:
            raise RuntimeBackupError("现场留存不支持报告复放")
        _reject_forensic_links(supplied_project.absolute())
        _reject_forensic_links(supplied_data.absolute())
        _reject_forensic_links(Path(output_dir).expanduser().absolute())
    data = supplied_data.resolve()
    output = validate_output_directory(
        output_dir,
        project_root=project,
        data_root=data,
    )
    timestamp = (
        datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
        if generated_at
        else datetime.now(timezone.utc)
    )
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    timestamp = timestamp.astimezone(timezone.utc)
    created_at_utc = timestamp.isoformat().replace("+00:00", "Z")
    backup_id = _backup_id(timestamp, label)
    if not forensic:
        scan_runtime_state(
            data,
            include_payloads=include_payloads,
            round_log_days=round_log_days,
            include_diagnostics=include_diagnostics,
            strict=strict,
            today=timestamp.astimezone().date(),
        )

    owns_gate = _existing_gate is None
    gate = _existing_gate
    if gate is None:
        effective_lock_path = lock_path or resolve_collection_lock_path(base_dir=project)
        if forensic:
            gate_path = Path(effective_lock_path).absolute()
            _reject_forensic_links(gate_path)
            status_files = [data / "backup_status.json"]
            if status_path is not None:
                status_files.append(Path(status_path))
            if any(
                gate_path.resolve() == path.resolve()
                or (gate_path.exists() and path.exists() and gate_path.samefile(path))
                for path in status_files
            ):
                raise RuntimeStateValidationError("单飞锁不能使用备份状态文件")
        gate = acquire_collection_singleflight(
            f"backup_{backup_id}",
            lock_path=effective_lock_path,
            heartbeat_interval_seconds=0,
        )
    if not gate.acquired:
        return {
            "status": "busy",
            "exit_code": 2,
            "backup_id": backup_id,
            "archive_path": None,
            "checksum_path": None,
            **(
                {"healthy_backup": False, "production_state_changed": False, "real_api_calls": 0}
                if forensic else {"holder": dict(gate.holder or {})}
            ),
        }

    if forensic:
        try:
            output.mkdir(parents=True, exist_ok=True)
            os.chmod(output, 0o700)
            with tempfile.TemporaryDirectory(prefix="runtime-forensic-", dir=output) as directory:
                staging = Path(directory)
                manifest = _capture_forensic(staging, data, backup_id, created_at_utc)
                _write_manifest(staging / "manifest.json", manifest)
                archive, checksum, archive_hash = _publish_archive(staging, output, backup_id, forensic=True)
            return {
                "status": "forensic_preserved",
                "exit_code": 0,
                "backup_id": backup_id,
                "archive_path": str(archive),
                "checksum_path": str(checksum),
                "archive_sha256": archive_hash,
                "file_count": len(manifest["files"]),
                "total_bytes": sum(item["bytes"] for item in manifest["files"]),
                "healthy_backup": False,
                "production_state_changed": False,
                "real_api_calls": 0,
            }
        finally:
            if owns_gate:
                gate.release()

    try:
        # The preflight scan protects the lock-free failure path; this second scan
        # freezes the exact payload and round-log member set under single-flight.
        inventory = scan_runtime_state(
            data,
            include_payloads=include_payloads,
            round_log_days=round_log_days,
            include_diagnostics=include_diagnostics,
            strict=strict,
            today=timestamp.astimezone().date(),
        )
        output.mkdir(parents=True, exist_ok=True)
        os.chmod(output, 0o700)
        temporary = tempfile.TemporaryDirectory(prefix="runtime-backup-", dir=output)
        staging = Path(temporary.name)
    except Exception:
        if owns_gate:
            gate.release()
        raise
    try:
        metadata_builder = permission_metadata_builder
        if metadata_builder is None:
            metadata_builder = lambda snapshot: build_permission_quality_metadata(
                snapshot,
                data_root=data,
            )
        try:
            manifest = _capture_phase_a(
                staging=staging,
                project_root=project,
                data_root=data,
                inventory=inventory,
                backup_id=backup_id,
                created_at_utc=created_at_utc,
                permission_metadata_builder=metadata_builder,
            )
        finally:
            if owns_gate:
                gate.release()

        replay = {"enabled": False}
        if replay_route:
            builder = report_builder or build_replay_reports
            report_hashes = builder(
                staging / "core_snapshot",
                staging / "replay",
                replay_route,
                replay_pair,
            )
            replay = {
                "enabled": True,
                "route": replay_route,
                "pair": replay_pair,
                "source_report_sha256": report_hashes,
            }
            for name in sorted(report_hashes):
                manifest["files"].append(
                    _entry_for_file(
                        staging / "replay" / name,
                        archive_path=f"replay/{name}",
                        source_rel=f"generated:{name}",
                        kind="replay_evidence",
                        required=False,
                    )
                )
        manifest["replay"] = replay
        manifest["files"] = sorted(manifest["files"], key=lambda item: item["path"])
        _write_manifest(staging / "manifest.json", manifest)
        _verify_staged_manifest_completeness(staging, inventory["selected"], manifest)

        if before_archive is not None:
            before_archive(staging)
            _verify_staged_manifest_completeness(staging, inventory["selected"], manifest)
        archive, checksum, archive_hash = _publish_archive(
            staging,
            output,
            backup_id,
        )
        if status_path is not None:
            record_backup_created(
                status_path,
                backup_id=backup_id,
                archive_sha256=archive_hash,
            )
        present_files = [item for item in manifest["files"] if item.get("present")]
        return {
            "status": "created",
            "exit_code": 0,
            "backup_id": backup_id,
            "archive_path": str(archive),
            "checksum_path": str(checksum),
            "archive_sha256": archive_hash,
            "file_count": len(present_files),
            "total_bytes": sum(int(item.get("bytes") or 0) for item in present_files),
            "sqlite_integrity": all(
                item.get("integrity_check") in (None, "ok") for item in present_files
            ),
            "json_valid": all(
                not str(item.get("validation") or "").startswith(("json_error", "jsonl_error"))
                for item in present_files
            ),
            "source_report_sha256": replay.get("source_report_sha256", {}),
            "real_api_calls": 0,
        }
    finally:
        if owns_gate and not getattr(gate, "_released", True):
            gate.release()
        temporary.cleanup()


def sanitized_backup_summary(
    result: dict,
    *,
    restored: dict | None = None,
    replay: dict | None = None,
    production_state_changed: bool = False,
) -> dict:
    if result.get("healthy_backup") is False:
        return {
            "status": result.get("status"),
            "archive_sha256": result.get("archive_sha256"),
            "file_count": result.get("file_count"),
            "total_bytes": result.get("total_bytes"),
            "healthy_backup": False,
            "production_state_changed": False,
            "real_api_calls": 0,
        }
    if result.get("status") == "busy":
        return {
            "status": "busy",
            "backup_id": result.get("backup_id"),
            "production_state_changed": False,
            "real_api_calls": 0,
        }
    return {
        "status": result.get("status"),
        "backup_id": result.get("backup_id"),
        "archive_sha256": result.get("archive_sha256"),
        "file_count": result.get("file_count"),
        "total_bytes": result.get("total_bytes"),
        "sqlite_integrity": (
            (restored or {}).get("sqlite_integrity")
            if restored is not None
            else result.get("sqlite_integrity")
        ),
        "json_valid": (
            (restored or {}).get("json_valid")
            if restored is not None
            else result.get("json_valid")
        ),
        "replay_sha256": (replay or {}).get("restored_report_sha256", {}),
        "production_state_changed": bool(production_state_changed),
        "real_api_calls": 0,
    }


if __name__ == "__main__":
    print(
        "此文件是备份逻辑模块，请使用 scripts/runtime_backup.py --help",
        file=sys.stderr,
    )
    raise SystemExit(2)
