"""Safely verify, restore, and replay runtime backup archives."""

from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import shutil
import sys
import tarfile
import tempfile
from uuid import uuid4

from backup_status import record_restore_verified
from collection_singleflight import (
    acquire_collection_singleflight,
    resolve_collection_lock_path,
)
from local_file_lock import file_lock
from readonly_snapshot import SQLITE_FILENAMES, sha256_file
from runtime_backup import (
    MANIFEST_VERSION,
    PROJECT_ROOT,
    RUNTIME_BACKUP_SPEC,
    SQLITE_SIDECAR_SUFFIXES,
    RuntimeStateValidationError,
    _MANAGED_DIRECTORY_PATHS,
    _archive_path_for,
    _classify,
    _reject_forensic_links,
    _strict_json,
    _strict_jsonl,
    _strict_yaml,
    build_replay_reports,
    create_runtime_backup,
    inspect_sqlite,
    validate_output_directory,
)


DEFAULT_MAX_FILES = 100_000
DEFAULT_MAX_TOTAL_BYTES = 20 * 1024 * 1024 * 1024


class RuntimeRestoreError(RuntimeError):
    """Base error for runtime restore operations."""


class ArchiveChecksumMismatch(RuntimeRestoreError):
    """The archive differs from its out-of-band checksum."""


class UnsafeArchiveError(RuntimeRestoreError):
    """The tar archive contains unsafe paths, types, or resource usage."""


class ManifestVerificationError(RuntimeRestoreError):
    """Restored content does not satisfy its private manifest."""


class RestoreDestinationExists(RuntimeRestoreError):
    """Default restore never overwrites an existing path."""


class ProductionRestoreNotConfirmed(RuntimeRestoreError):
    """Production restore requires both the flag and exact confirmation word."""


def verify_archive_checksum(
    archive_path: str | Path,
    checksum_path: str | Path | None = None,
) -> str:
    archive = Path(archive_path)
    sidecar = Path(checksum_path or f"{archive}.sha256")
    try:
        expected = sidecar.read_text(encoding="ascii").strip().split()[0].lower()
    except (OSError, UnicodeError, IndexError) as exc:
        raise ArchiveChecksumMismatch("归档SHA256旁路文件缺失或无效") from exc
    if len(expected) != 64 or any(character not in "0123456789abcdef" for character in expected):
        raise ArchiveChecksumMismatch("归档SHA256格式无效")
    try:
        actual = sha256_file(archive)
    except OSError as exc:
        raise ArchiveChecksumMismatch("归档文件不可读") from exc
    if not secrets.compare_digest(actual, expected):
        raise ArchiveChecksumMismatch("归档SHA256不匹配，拒绝解压")
    return actual


def _safe_member_name(name: str) -> str:
    value = str(name or "").replace("\\", "/")
    if not value or "\x00" in value:
        raise UnsafeArchiveError("归档包含空路径或NUL")
    while value.startswith("./"):
        value = value[2:]
    pure = PurePosixPath(value)
    if pure.is_absolute() or ".." in pure.parts:
        raise UnsafeArchiveError("归档包含绝对路径或父目录穿越")
    if pure.parts and ":" in pure.parts[0]:
        raise UnsafeArchiveError("归档包含盘符路径")
    normalized = pure.as_posix()
    if normalized in {"", "."}:
        raise UnsafeArchiveError("归档包含无效路径")
    return normalized


def _validated_members(
    bundle: tarfile.TarFile,
    *,
    max_files: int,
    max_total_bytes: int,
) -> list[tuple[tarfile.TarInfo, str]]:
    members = bundle.getmembers()
    if len(members) > int(max_files):
        raise UnsafeArchiveError("归档文件数超过上限")
    total = 0
    seen = set()
    validated = []
    for member in members:
        normalized = _safe_member_name(member.name)
        if normalized in seen:
            raise UnsafeArchiveError("归档包含重复成员路径")
        seen.add(normalized)
        if not (member.isfile() or member.isdir()):
            raise UnsafeArchiveError("归档包含链接、设备或其他非普通成员")
        if member.size < 0:
            raise UnsafeArchiveError("归档成员大小无效")
        total += int(member.size)
        if total > int(max_total_bytes):
            raise UnsafeArchiveError("归档展开总大小超过上限")
        validated.append((member, normalized))
    return validated


def _extract_validated(
    bundle: tarfile.TarFile,
    members: list[tuple[tarfile.TarInfo, str]],
    staging: Path,
) -> None:
    staging_resolved = staging.resolve()
    for member, normalized in members:
        target = (staging / PurePosixPath(normalized)).resolve()
        try:
            target.relative_to(staging_resolved)
        except ValueError as exc:
            raise UnsafeArchiveError("归档成员越过恢复目录") from exc
        bundle.extract(member, path=staging, filter="data")


def _load_private_manifest(root: Path) -> dict:
    path = root / "manifest.json"
    try:
        payload = _strict_json(path)
    except RuntimeStateValidationError as exc:
        raise ManifestVerificationError("JSON manifest解析失败") from exc
    if isinstance(payload, dict) and (
        payload.get("backup_mode") == "forensic" or payload.get("healthy_backup") is False
    ):
        raise ManifestVerificationError("现场留存包不是可恢复的健康备份")
    if not isinstance(payload, dict) or payload.get("manifest_version") != MANIFEST_VERSION:
        raise ManifestVerificationError("manifest版本缺失或不兼容")
    if not isinstance(payload.get("files"), list):
        raise ManifestVerificationError("manifest files结构无效")
    return payload


def verify_restored_runtime(root: str | Path) -> dict:
    restored = Path(root)
    manifest = _load_private_manifest(restored)
    expected_files = {"manifest.json"}
    archive_paths = set()
    present_sources = set()
    sqlite_ok = True
    json_ok = True
    verified_count = 0
    total_bytes = 0

    for item in manifest["files"]:
        archive_path = (_safe_member_name(item.get("path")) if item.get("present")
                        else _candidate_member_name(item.get("path")))
        if archive_path in archive_paths:
            raise ManifestVerificationError(f"manifest归档路径重复: {archive_path}")
        archive_paths.add(archive_path)
        target = restored / PurePosixPath(archive_path)
        if not item.get("present"):
            if target.exists():
                raise ManifestVerificationError(
                    f"manifest标记缺失但恢复目录存在: {archive_path}"
                )
            continue
        source_rel = str(item.get("source_rel") or "")
        if source_rel in present_sources:
            raise ManifestVerificationError(f"manifest源路径重复: {source_rel}")
        present_sources.add(source_rel)
        if target.is_symlink() or target.is_junction():
            raise ManifestVerificationError(f"恢复条目不是普通路径: {archive_path}")
        if item.get("entry_type") == "directory":
            if not target.is_dir():
                raise ManifestVerificationError(f"恢复目录缺失: {archive_path}")
            continue
        expected_files.add(archive_path)
        if item.get("entry_type") != "file" or not target.is_file():
            raise ManifestVerificationError(f"恢复文件缺失: {archive_path}")
        actual_bytes = target.stat().st_size
        if actual_bytes != int(item.get("bytes") or 0):
            raise ManifestVerificationError(f"文件字节数不匹配: {archive_path}")
        actual_hash = sha256_file(target)
        if actual_hash != item.get("sha256"):
            raise ManifestVerificationError(f"文件SHA256不匹配: {archive_path}")

        validation = str(item.get("validation") or "")
        if target.name == "low_price_notice_state.json" and validation != "json_parsed":
            raise ManifestVerificationError(f"JSON验证元数据缺失或无效: {archive_path}")
        if target.name == "api_usage_conflict.log" and not validation.startswith("jsonl_parsed:"):
            raise ManifestVerificationError(f"JSONL验证元数据缺失或无效: {archive_path}")
        if validation == "sqlite_integrity_ok":
            try:
                current = inspect_sqlite(target)
            except RuntimeStateValidationError as exc:
                raise ManifestVerificationError(f"SQLite验证失败: {archive_path}") from exc
            if current["integrity_check"].lower() != "ok":
                sqlite_ok = False
                raise ManifestVerificationError(f"SQLite integrity失败: {archive_path}")
            if current["user_version"] != item.get("user_version"):
                raise ManifestVerificationError(f"SQLite user_version不匹配: {archive_path}")
            if current["table_rows"] != item.get("table_rows"):
                raise ManifestVerificationError(f"SQLite table_rows不匹配: {archive_path}")
        elif validation == "json_parsed":
            try:
                _strict_json(target)
            except RuntimeStateValidationError as exc:
                json_ok = False
                raise ManifestVerificationError(f"JSON验证失败: {archive_path}") from exc
        elif validation.startswith("jsonl_parsed:"):
            try:
                actual_lines = _strict_jsonl(target)
                expected_lines = int(validation.split(":", 1)[1])
                if actual_lines != expected_lines:
                    raise ValueError("JSONL line count does not match the manifest")
            except (RuntimeStateValidationError, ValueError) as exc:
                json_ok = False
                raise ManifestVerificationError(f"JSONL验证失败: {archive_path}") from exc
        elif validation == "yaml_parsed":
            try:
                _strict_yaml(target)
            except RuntimeStateValidationError as exc:
                json_ok = False
                raise ManifestVerificationError(f"YAML验证失败: {archive_path}") from exc
        verified_count += 1
        total_bytes += actual_bytes

    actual_files = {
        path.relative_to(restored).as_posix()
        for path in restored.rglob("*")
        if path.is_file()
    }
    extras = sorted(actual_files - expected_files)
    if extras:
        raise ManifestVerificationError("恢复目录包含manifest外文件: " + ", ".join(extras))
    return {
        "manifest": manifest,
        "sqlite_integrity": sqlite_ok,
        "json_valid": json_ok,
        "file_count": verified_count,
        "total_bytes": total_bytes,
    }


def restore_runtime_backup(
    archive_path: str | Path,
    *,
    checksum_path: str | Path | None = None,
    destination: str | Path | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    status_path: str | Path | None = None,
    verified_at=None,
) -> dict:
    archive = Path(archive_path)
    archive_hash = verify_archive_checksum(archive, checksum_path)
    managed_parent = None
    if destination is None:
        managed_parent = Path(tempfile.mkdtemp(prefix="flight-monitor-restore-root-"))
        target = managed_parent / "restored"
    else:
        target = Path(destination).expanduser().resolve()
    if target.exists():
        raise RestoreDestinationExists(f"恢复目标已存在: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.parent / f".{target.name}.partial-{uuid4().hex}"
    staging.mkdir()
    try:
        try:
            with tarfile.open(archive, "r:gz", encoding="utf-8") as bundle:
                members = _validated_members(
                    bundle,
                    max_files=max_files,
                    max_total_bytes=max_total_bytes,
                )
                _extract_validated(bundle, members, staging)
        except (tarfile.TarError, OSError) as exc:
            raise UnsafeArchiveError("归档无法安全读取或解压") from exc
        verification = verify_restored_runtime(staging)
        os.replace(staging, target)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        if managed_parent is not None and managed_parent.exists():
            try:
                managed_parent.rmdir()
            except OSError:
                pass
        raise
    if status_path is not None:
        record_restore_verified(
            status_path,
            backup_id=verification["manifest"].get("backup_id"),
            archive_sha256=archive_hash,
            verified_at=verified_at,
        )
    return {
        "status": "verified",
        "path": str(target),
        "archive_sha256": archive_hash,
        "sqlite_integrity": verification["sqlite_integrity"],
        "json_valid": verification["json_valid"],
        "file_count": verification["file_count"],
        "total_bytes": verification["total_bytes"],
        "manifest": verification["manifest"],
        "real_api_calls": 0,
    }


def rehearse_runtime_backup(
    archive_path: str | Path,
    *,
    checksum_path: str | Path | None = None,
    route: str,
    pair: str | None = None,
    restore_destination: str | Path | None = None,
    report_builder=None,
    status_path: str | Path | None = None,
    verified_at=None,
) -> dict:
    restored = restore_runtime_backup(
        archive_path,
        checksum_path=checksum_path,
        destination=restore_destination,
        status_path=status_path,
        verified_at=verified_at,
    )
    root = Path(restored["path"])
    source_dir = root / "replay"
    source_hashes = {}
    for name in ("tcurve_source.txt", "forecast_source.txt"):
        path = source_dir / name
        if not path.is_file():
            raise ManifestVerificationError(f"归档缺少复放源报告: {name}")
        source_hashes[name] = sha256_file(path)
    with tempfile.TemporaryDirectory(prefix="flight-monitor-replay-") as directory:
        builder = report_builder or build_replay_reports
        restored_hashes = builder(
            root / "core_snapshot",
            Path(directory),
            route,
            pair,
        )
    replay_match = source_hashes == restored_hashes
    if not replay_match:
        raise ManifestVerificationError("恢复后的报告复放SHA256不一致")
    return {
        **restored,
        "replay_match": True,
        "source_report_sha256": source_hashes,
        "restored_report_sha256": restored_hashes,
    }


def _top_source_root(source_rel: str) -> str | None:
    if source_rel.startswith("generated:"):
        return None
    try:
        normalized = _safe_member_name(source_rel)
    except UnsafeArchiveError as exc:
        raise ManifestVerificationError("manifest source_rel包含越界路径") from exc
    if _classify(normalized) not in {
        "required_core",
        "business_state",
        "evidence",
        "diagnostics",
    }:
        raise ManifestVerificationError("manifest source_rel不属于可恢复运行状态")
    for prefix in ("price_calendar", "pushed_plans", "payloads", "logs/rounds"):
        if normalized == prefix or normalized.startswith(f"{prefix}/"):
            return prefix
    return normalized.split("/", 1)[0]


def _candidate_path(restored: Path, source_root: str) -> Path:
    tier = _classify(source_root)
    if tier not in {"required_core", "business_state", "evidence", "diagnostics"}:
        raise ManifestVerificationError("manifest source_rel不属于可恢复运行状态")
    return restored / PurePosixPath(_archive_path_for(source_root, tier))


def _production_mappings(restored: Path, manifest: dict, data_root: Path):
    roots = []
    for item in manifest.get("files") or []:
        if not item.get("present"):
            continue
        root = _top_source_root(str(item.get("source_rel") or ""))
        if root and root not in roots:
            roots.append(root)
    mappings = []
    for root in roots:
        candidate = _candidate_path(restored, root)
        if not candidate.exists():
            raise ManifestVerificationError(f"恢复候选路径缺失: {root}")
        mappings.append((candidate, data_root / PurePosixPath(root)))
    return mappings


_LEGACY_MANAGED_TIERS = {
    "pushed_plans": "business_state",
    "price_calendar": "business_state",
    "payloads": "evidence",
    "logs/rounds": "evidence",
}
_GENERATED_METADATA_PATHS = {
    "generated:snapshot_manifest.json": "core_snapshot/snapshot_manifest.json",
    "generated:tcurve_source.txt": "replay/tcurve_source.txt",
    "generated:forecast_source.txt": "replay/forecast_source.txt",
}


def _candidate_member_name(value: str) -> str:
    try:
        return _safe_member_name(value)
    except UnsafeArchiveError as exc:
        raise ManifestVerificationError("生产恢复候选manifest包含越界路径") from exc


_NON_PRESENT_ROOTS = frozenset(
    (*RUNTIME_BACKUP_SPEC["business_state"], *RUNTIME_BACKUP_SPEC["evidence"],
     *RUNTIME_BACKUP_SPEC["diagnostics"])
)


def _normalize_non_present(row: dict) -> dict:
    archive_path = _candidate_member_name(row.get("path"))
    relative = _candidate_member_name(str(row.get("source_rel") or ""))
    tier = _classify(relative)
    if relative not in _NON_PRESENT_ROOTS or tier not in {"business_state", "evidence", "diagnostics"}:
        raise ManifestVerificationError(f"不允许声明缺席的运行状态: {relative}")
    if archive_path != _archive_path_for(relative, tier):
        raise ManifestVerificationError(f"缺席条目归档路径不匹配: {relative}")
    entry_type = "directory" if relative in _MANAGED_DIRECTORY_PATHS else "file"
    if row.get("entry_type") not in (None, entry_type):
        raise ManifestVerificationError(f"缺席条目类型不匹配: {relative}")

    # Legacy optional tiers may have been disabled, not absent at capture time.
    status = row.get("status")
    if status in (None, ""):
        status = "absent" if tier == "business_state" else "omitted_by_config"
    if status != "absent" and not (status == "omitted_by_config" and tier in {"evidence", "diagnostics"}):
        raise ManifestVerificationError(f"缺席条目状态无效: {relative}")
    return {**row, "source_rel": relative, "path": archive_path, "kind": tier,
            "entry_type": entry_type, "present": False, "status": status}


def _prepare_clean_production_candidate(
    extracted: Path, manifest: dict, install_root: Path,
) -> tuple[Path, dict]:
    """Project verified archive members into a separate production install tree."""
    install_root.mkdir()
    clean_files = []
    stripped_roots = set()
    directories = _MANAGED_DIRECTORY_PATHS - {"logs"}
    installed_sources = set()
    installed_files = set()
    installed_paths = set()
    non_present = set()

    for item in manifest["files"]:
        row = dict(item)
        if not row.get("present"):
            row = _normalize_non_present(row)
            if row["source_rel"] in non_present:
                raise ManifestVerificationError(f"缺席条目重复: {row['source_rel']}")
            non_present.add(row["source_rel"])
            clean_files.append(row)
            continue
        archive_path = _candidate_member_name(row.get("path"))
        source_rel = str(row.get("source_rel") or "")
        entry_type = row.get("entry_type")
        if source_rel.startswith("generated:"):
            if entry_type != "file" or _GENERATED_METADATA_PATHS.get(source_rel) != archive_path:
                raise ManifestVerificationError(f"生产恢复候选包含未知生成条目: {archive_path}")
            clean_files.append(row)
            continue

        normalized = _candidate_member_name(source_rel)
        tier = _classify(normalized)
        if tier == "excluded":
            root, expected_tier = next(
                ((root, kind) for root, kind in _LEGACY_MANAGED_TIERS.items()
                 if normalized.startswith(f"{root}/")),
                (None, None),
            )
            if (
                root is None
                or archive_path != _archive_path_for(normalized, expected_tier)
                or row.get("kind") != expected_tier
                or entry_type not in {"file", "directory"}
            ):
                raise ManifestVerificationError(f"生产恢复候选包含无法确认的排除条目: {normalized}")
            stripped_roots.add(root)
            if normalized.startswith("pushed_plans/return_only/"):
                stripped_roots.add("pushed_plans/return_only")
            continue
        if tier not in {"required_core", "business_state", "evidence", "diagnostics"}:
            raise ManifestVerificationError(f"生产恢复候选包含未知条目: {normalized}")
        if archive_path != _archive_path_for(normalized, tier):
            raise ManifestVerificationError(f"生产恢复候选归档路径不匹配: {normalized}")

        src = extracted / PurePosixPath(archive_path)
        dst = install_root / PurePosixPath(archive_path)
        if src.is_symlink() or src.is_junction():
            raise ManifestVerificationError(f"生产恢复候选条目不是普通路径: {normalized}")
        if entry_type == "directory":
            if normalized not in directories or not src.is_dir():
                raise ManifestVerificationError(f"生产恢复候选目录缺失或无效: {normalized}")
            dst.mkdir(parents=True, exist_ok=True)
        elif entry_type == "file":
            if (
                normalized in _MANAGED_DIRECTORY_PATHS
                or not src.is_file()
                or src.stat().st_size != int(row.get("bytes") or 0)
                or sha256_file(src) != row.get("sha256")
            ):
                raise ManifestVerificationError(f"生产恢复候选文件缺失或无效: {normalized}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst, follow_symlinks=False)
            installed_files.add(normalized)
            installed_paths.add(archive_path)
        else:
            raise ManifestVerificationError(f"生产恢复候选条目类型无效: {normalized}")
        installed_sources.add(normalized)
        clean_files.append(row)

    # Preserve an empty managed group rather than leaving newer target files active.
    for root in sorted(stripped_roots, key=lambda value: (-value.count("/"), value)):
        if any(path == root or path.startswith(f"{root}/") for path in installed_sources):
            continue
        tier = _classify(root)
        archive_path = _archive_path_for(root, tier)
        (install_root / PurePosixPath(archive_path)).mkdir(parents=True, exist_ok=True)
        clean_files.append({
            "path": archive_path, "source_rel": root, "kind": tier, "required": False,
            "present": True, "status": "captured", "entry_type": "directory", "bytes": 0, "sha256": None,
        })
        installed_sources.add(root)

    # Resolve whole groups only after projecting legacy temporary-only directories.
    installed_roots = {_top_source_root(source) for source in installed_sources}
    conflicts = non_present & installed_roots
    if conflicts:
        raise ManifestVerificationError("恢复组同时存在与缺席: " + ", ".join(sorted(conflicts)))
    for relative in RUNTIME_BACKUP_SPEC["business_state"]:
        if relative not in installed_roots and relative not in non_present:
            clean_files.append(_normalize_non_present({
                "source_rel": relative, "path": _archive_path_for(relative, "business_state"),
                "required": False, "status": "absent", "bytes": None, "sha256": None,
            }))

    missing = sorted(set(RUNTIME_BACKUP_SPEC["required_core"]) - installed_files)
    if missing:
        raise ManifestVerificationError("生产恢复候选缺少核心文件: " + ", ".join(missing))
    actual = {path.relative_to(install_root).as_posix() for path in install_root.rglob("*") if path.is_file()}
    if actual != installed_paths:
        raise ManifestVerificationError("生产恢复洁净候选文件集合与manifest不一致")
    return install_root, {**manifest, "files": clean_files}


def _check_local_path(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise ManifestVerificationError(f"恢复目标包含链接: {path.name}")


def _local_state(path: Path, *, fingerprint: bool):
    """Reject links before descending. Large logs only need a cheap drift check."""
    _check_local_path(path)
    if not path.exists():
        return None
    if path.is_dir():
        children = {}
        for child in path.iterdir():
            value = _local_state(child, fingerprint=fingerprint)
            if fingerprint:
                children[child.name] = value
        return children
    if not path.is_file():
        raise ManifestVerificationError(f"恢复目标不是普通文件: {path.name}")
    if fingerprint:
        info = path.stat()
        return (info.st_size, sha256_file(path) if info.st_size <= 1_048_576 else info.st_mtime_ns)
    return True


def _verify_switched_production_state(data_root: Path, manifest: dict, mappings, preserved_untouched) -> None:
    _check_local_path(data_root / "logs")
    for path, before in preserved_untouched.items():
        if _local_state(path, fingerprint=True) != before:
            raise ManifestVerificationError(f"恢复期间保留项发生变化: {path.name}")
    destinations = {destination for _, destination in mappings}
    managed_files = {
        root: set() for root in ("pushed_plans", "price_calendar", "payloads", "logs/rounds")
        if data_root / PurePosixPath(root) in destinations
    }
    for item in manifest["files"]:
        source_rel = str(item.get("source_rel") or "")
        if source_rel.startswith("generated:"):
            continue
        relative = _safe_member_name(source_rel)
        dest = data_root / PurePosixPath(relative)
        if dest.is_symlink() or dest.is_junction():
            raise ManifestVerificationError(f"活动恢复条目不是普通路径: {relative}")
        if not item.get("present"):
            if item["status"] == "absent" and dest.exists():
                raise ManifestVerificationError(f"活动恢复缺席条目仍存在: {relative}")
            continue
        if item.get("entry_type") == "directory":
            if not dest.is_dir():
                raise ManifestVerificationError(f"活动恢复目录缺失: {relative}")
            continue
        if (
            item.get("entry_type") != "file"
            or not dest.is_file()
            or dest.stat().st_size != int(item.get("bytes") or 0)
            or sha256_file(dest) != item.get("sha256")
        ):
            raise ManifestVerificationError(f"活动恢复文件与manifest不一致: {relative}")
        for root, files in managed_files.items():
            if relative.startswith(f"{root}/"):
                files.add(relative)

    for root, expected in managed_files.items():
        actual = set()
        for path in (data_root / PurePosixPath(root)).rglob("*"):
            if path.is_symlink() or path.is_junction():
                raise ManifestVerificationError(f"活动恢复目录含链接: {root}")
            if path.is_file():
                actual.add(path.relative_to(data_root).as_posix())
        if actual != expected:
            raise ManifestVerificationError(f"活动恢复文件集合与manifest不一致: {root}")


def _preserve_pre_restore_conflict_log(
    rollback_root: Path, pre_output: Path, restore_id: str,
) -> tuple[Path | None, str | None]:
    source = rollback_root / "api_usage_conflict.log"
    _check_local_path(source)
    if not source.exists():
        return None, None
    if not source.is_file():
        raise ManifestVerificationError("付费冲突证据不是普通文件")
    target = pre_output / f"pre-restore-api_usage_conflict-{restore_id}.log"
    temporary = target.with_name(f".{target.name}.partial-{uuid4().hex}")
    if os.path.lexists(target):
        raise RestoreDestinationExists("付费冲突证据目标已存在")
    published = False
    output = temporary.open("xb")
    try:
        with output, source.open("rb") as original:
            shutil.copyfileobj(original, output)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
        published = True
        digest = sha256_file(target)
        if digest != sha256_file(source):
            raise ManifestVerificationError("付费冲突证据副本SHA256不匹配")
        return target, digest
    except BaseException:
        (target if published else temporary).unlink(missing_ok=True)
        raise


def _remove_path(path: Path) -> None:
    if path.is_junction():
        path.rmdir()
    elif path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _copy_for_switch(source: Path, destination: Path) -> Path:
    temporary = destination.parent / f".{destination.name}.restore-{uuid4().hex}"
    try:
        if source.is_dir():
            shutil.copytree(source, temporary)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, temporary)
    except BaseException:
        _remove_path(temporary)
        raise
    return temporary


def _sqlite_sidecars(destination: Path) -> tuple[Path, ...]:
    return tuple(destination.with_name(destination.name + suffix) for suffix in SQLITE_SIDECAR_SUFFIXES)


def restore_to_production(
    archive_path: str | Path,
    *,
    force_production: bool,
    confirmation: str,
    project_root: str | Path = PROJECT_ROOT,
    pre_restore_output_dir: str | Path,
    checksum_path: str | Path | None = None,
    lock_path: str | Path | None = None,
    permission_metadata_builder=None,
    switch_hook=None,
    forensic_pre_restore: bool = False,
) -> dict:
    if not force_production or confirmation != "RESTORE":
        raise ProductionRestoreNotConfirmed(
            "生产恢复必须同时提供--force-production和--confirm-production-restore RESTORE"
        )
    supplied_project = Path(project_root).expanduser()
    project = supplied_project.resolve()
    data_root = project / "data"
    supplied_pre_output = Path(pre_restore_output_dir).expanduser()
    if not supplied_pre_output.is_absolute():
        validate_output_directory(
            supplied_pre_output,
            project_root=project,
            data_root=data_root,
        )
    if forensic_pre_restore:
        _reject_forensic_links(supplied_project.absolute())
        _reject_forensic_links(supplied_project.absolute() / "data")
        _reject_forensic_links(data_root)
        _reject_forensic_links(supplied_pre_output)
    pre_output = validate_output_directory(
        supplied_pre_output,
        project_root=project,
        data_root=data_root,
    )
    effective_lock_path = lock_path or resolve_collection_lock_path(base_dir=project)
    restore_id = f"restore_{uuid4().hex[:12]}"
    gate = acquire_collection_singleflight(
        restore_id,
        lock_path=effective_lock_path,
        heartbeat_interval_seconds=0,
    )
    if not gate.acquired:
        return {"status": "busy", "exit_code": 2, "real_api_calls": 0}

    restored_root = pre_output / f"candidate-{uuid4().hex}"
    rollback_root = pre_output / f"rollback-{uuid4().hex}"
    moved = []
    installed = []
    try:
        candidate = restore_runtime_backup(
            archive_path,
            checksum_path=checksum_path,
            destination=restored_root / "extracted",
        )
        install_root, clean_manifest = _prepare_clean_production_candidate(
            Path(candidate["path"]), candidate["manifest"], restored_root / "install",
        )
        mappings = _production_mappings(install_root, clean_manifest, data_root)
        pre_backup = create_runtime_backup(
            output_dir=pre_output,
            project_root=project,
            data_root=data_root,
            permission_metadata_builder=permission_metadata_builder,
            forensic=forensic_pre_restore,
            status_path=None,
            _existing_gate=gate,
        )
        rollback_root.mkdir(parents=True, exist_ok=False)
        os.chmod(rollback_root, 0o700)

        lock_targets = [
            data_root / "api_usage.json",
            data_root / "subscriptions.json",
            data_root / "runtime_config.yaml",
        ]
        conflict_log = data_root / "api_usage_conflict.log"
        if os.path.lexists(conflict_log) or (install_root / "state" / conflict_log.name).exists():
            _check_local_path(conflict_log)
            _check_local_path(data_root / "api_usage_conflict.log.lock")
            lock_targets.append(conflict_log)
        if (data_root / "feedback.json").exists():
            lock_targets.append(data_root / "feedback.json")
        if (data_root / "delivery_receipts.json").exists():
            lock_targets.append(data_root / "delivery_receipts.json")
        if (data_root / "low_price_notice_state.json").exists():
            lock_targets.append(data_root / "low_price_notice_state.json")
        with ExitStack() as locks:
            for target in lock_targets:
                locks.enter_context(file_lock(target))
            _check_local_path(data_root / "logs")
            preserved = [data_root / "backup_status.json", data_root / "ops_alert_state.json"]
            absent_targets = []
            for item in clean_manifest["files"]:
                if not item.get("present"):
                    path = data_root / PurePosixPath(item["source_rel"])
                    if item["status"] == "absent":
                        absent_targets.append(path)
                    else:
                        preserved.append(path)
            preserved_untouched = {p: _local_state(p, fingerprint=True) for p in preserved}
            evacuated = []
            try:
                for destination in absent_targets:
                    if _local_state(destination, fingerprint=False) is not None:
                        rollback = rollback_root / destination.relative_to(data_root)
                        rollback.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(destination, rollback)
                        moved.append((rollback, destination))
                    evacuated.append(destination)
                for index, (source, destination) in enumerate(mappings):
                    relative = destination.relative_to(data_root)
                    sidecars = _sqlite_sidecars(destination) if relative.as_posix() in SQLITE_FILENAMES else ()
                    for member in (destination, *sidecars):
                        if sidecars and (member.is_symlink() or member.is_junction() or
                                         (member.exists() and not member.is_file())):
                            raise RuntimeRestoreError("SQLite切换组包含非普通文件")
                    for member in (destination, *sidecars):
                        if member.exists():
                            rollback = rollback_root / member.relative_to(data_root)
                            rollback.parent.mkdir(parents=True, exist_ok=True)
                            os.replace(member, rollback)
                            moved.append((rollback, member))
                    temporary = _copy_for_switch(source, destination)
                    try:
                        os.replace(temporary, destination)
                    finally:
                        _remove_path(temporary)
                    installed.append((destination, sidecars))
                    if switch_hook is not None:
                        switch_hook(source, destination, index)
                _verify_switched_production_state(data_root, clean_manifest, mappings, preserved_untouched)
                preserved_conflict, preserved_conflict_sha256 = _preserve_pre_restore_conflict_log(
                    rollback_root, pre_output, restore_id,
                )
            except BaseException:
                for path, sidecars in reversed(installed):
                    for sidecar in sidecars:
                        _remove_path(sidecar)
                    _remove_path(path)
                # Never remove an original whose evacuation itself failed.
                for path in evacuated:
                    if os.path.lexists(path):
                        _remove_path(path)
                for rollback, destination in reversed(moved):
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(rollback, destination)
                raise
    except BaseException:
        shutil.rmtree(restored_root, ignore_errors=True)
        raise
    finally:
        gate.release()

    return {
        "status": "restored_to_production",
        "exit_code": 0,
        "pre_restore_backup_id": pre_backup["backup_id"],
        "rollback_path": str(rollback_root),
        "preserved_conflict_log_path": str(preserved_conflict) if preserved_conflict else None,
        "preserved_conflict_log_sha256": preserved_conflict_sha256,
        "production_state_changed": True,
        "real_api_calls": 0,
    }


if __name__ == "__main__":
    print(
        "此文件是恢复逻辑模块，请使用 scripts/runtime_restore.py --help",
        file=sys.stderr,
    )
    raise SystemExit(2)
