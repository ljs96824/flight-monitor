"""Create, verify, restore, or rehearse a private runtime backup."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backup_status import BackupEvidenceError, verify_off_disk_copy
from runtime_backup import (
    PROJECT_ROOT,
    RuntimeBackupError,
    create_runtime_backup,
    sanitized_backup_summary,
)
from runtime_restore import (
    RuntimeRestoreError,
    rehearse_runtime_backup,
    restore_runtime_backup,
    restore_to_production,
)


_COMMANDS = {"create", "verify", "restore", "rehearse"}


def _capture_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--output-dir",
        required=True,
        help="绝对路径，且必须位于项目与data目录之外",
    )
    parser.add_argument("--project-root", default=str(PROJECT_ROOT))
    parser.add_argument("--data-root")
    parser.add_argument("--backup-status")
    parser.add_argument(
        "--label",
        help="可选安全标签，仅允许ASCII字母、数字、点、下划线和连字符",
    )
    parser.add_argument("--no-payloads", action="store_true")
    parser.add_argument("--round-log-days", type=int, default=7)
    parser.add_argument("--include-diagnostics", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="创建并验证 flight-monitor 私有运行数据备份",
        epilog=(
            "直接创建: runtime_backup.py --output-dir <绝对路径> [--label NAME]；"
            "兼容子命令: create / verify / restore / rehearse"
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser(
        "create",
        help="创建原子备份归档",
        description="创建 flight-monitor 私有运行数据备份",
        epilog="兼容子命令: create / verify / restore / rehearse",
    )
    create.prog = parser.prog
    _capture_arguments(create)
    create.add_argument("--route", help="可选：同时冻结该城市航线的两份分析报告")
    create.add_argument("--pair", help="可选机场对，如 PVG-KIX")
    create.add_argument("--forensic", action="store_true", help="留存原始损坏现场，不生成健康备份凭证")

    verify = commands.add_parser("verify", help="解压到临时目录并完整核验后删除")
    verify.add_argument("--archive", required=True)
    verify.add_argument("--checksum")
    verify.add_argument("--project-root", default=str(PROJECT_ROOT))
    verify.add_argument("--backup-status")

    restore = commands.add_parser("restore", help="恢复到新目录，默认使用临时目录")
    restore.add_argument("--archive", required=True)
    restore.add_argument("--checksum")
    restore.add_argument("--destination")
    restore.add_argument("--force-production", action="store_true")
    restore.add_argument("--confirm-production-restore", default="")
    restore.add_argument("--project-root", default=str(PROJECT_ROOT))
    restore.add_argument("--pre-restore-output-dir")
    restore.add_argument("--forensic-pre-restore", action="store_true", help="生产应急恢复前原样留存现场")
    restore.add_argument("--backup-status")
    restore.add_argument("--verify-off-disk")
    restore.add_argument("--off-disk-kind", default="external_path")
    restore.add_argument(
        "--allow-encrypted-cloud-device-exception",
        action="store_true",
    )
    restore.add_argument(
        "--trusted-cloud-root",
        action="append",
        type=Path,
        default=[],
    )

    rehearse = commands.add_parser(
        "rehearse",
        help="创建、隔离恢复并比较T曲线/预测报告SHA",
    )
    _capture_arguments(rehearse)
    rehearse.add_argument("--route", required=True)
    rehearse.add_argument("--pair")
    rehearse.add_argument("--restore-destination")
    return parser


def _print_summary(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _backup_status_path(args) -> Path:
    configured = getattr(args, "backup_status", None)
    if configured:
        return Path(configured)
    data_root = getattr(args, "data_root", None)
    if data_root:
        return Path(data_root).resolve() / "backup_status.json"
    return Path(args.project_root).resolve() / "data" / "backup_status.json"


def _create_kwargs(args) -> dict:
    return {
        "output_dir": args.output_dir,
        "project_root": args.project_root,
        "data_root": args.data_root,
        "include_payloads": not args.no_payloads,
        "round_log_days": args.round_log_days,
        "include_diagnostics": args.include_diagnostics,
        "status_path": _backup_status_path(args),
        "label": getattr(args, "label", None),
    }


def _verified_summary(result: dict) -> dict:
    manifest = result.get("manifest") or {}
    return {
        "status": result.get("status"),
        "backup_id": manifest.get("backup_id"),
        "archive_sha256": result.get("archive_sha256"),
        "file_count": result.get("file_count"),
        "total_bytes": result.get("total_bytes"),
        "sqlite_integrity": result.get("sqlite_integrity"),
        "json_valid": result.get("json_valid"),
        "replay_sha256": {},
        "production_state_changed": False,
        "real_api_calls": 0,
    }


def _direct_create_summary(result: dict) -> dict:
    if result.get("status") == "busy":
        return {
            "operation": "create",
            "passed": False,
            **sanitized_backup_summary(result),
        }
    return {
        "operation": "create",
        "passed": result.get("status") == "created",
        "archive_path": result.get("archive_path"),
        "archive_sha256": result.get("archive_sha256"),
        "file_count": result.get("file_count"),
        "total_bytes": result.get("total_bytes"),
        "sqlite_integrity": result.get("sqlite_integrity"),
        "json_valid": result.get("json_valid"),
        "status_fields_written": [
            "backup_id",
            "archive_sha256",
            "verified_restore_at",
            "off_disk_copy",
        ],
        "real_api_calls": 0,
    }


def main(argv=None) -> int:
    parser = build_parser()
    arguments = list(sys.argv[1:] if argv is None else argv)
    direct_create = bool(
        not arguments
        or arguments[0] not in _COMMANDS
    )
    if direct_create:
        arguments.insert(0, "create")
    args = parser.parse_args(arguments)
    forensic = getattr(args, "forensic", False)
    forensic_pre_restore = getattr(args, "forensic_pre_restore", False)
    if forensic and (args.route is not None or args.pair is not None):
        parser.error("--forensic不可与--route或--pair同时使用")
    if forensic_pre_restore and (
        not args.force_production or args.confirm_production_restore != "RESTORE" or not args.pre_restore_output_dir
    ):
        parser.error("--forensic-pre-restore需要--force-production、--confirm-production-restore RESTORE和--pre-restore-output-dir")
    try:
        if args.command == "create":
            result = create_runtime_backup(
                **_create_kwargs(args),
                replay_route=args.route,
                replay_pair=args.pair,
                **({"forensic": True} if forensic else {}),
            )
            _print_summary(
                _direct_create_summary(result)
                if direct_create and not forensic
                else sanitized_backup_summary(result)
            )
            if result.get("status") == "created":
                print(
                    "[运行备份提示] 本次创建已为所选状态文件重新建立归档证据；"
                    "旧恢复证明与异盘副本证明不再沿用。"
                    "若研究任务读取该状态文件，补证完成前将拒绝研究准入。"
                    "请针对同一归档及同一 --backup-status 完成隔离恢复验证与 "
                    "--verify-off-disk 核验，再检查研究就绪状态。",
                    file=sys.stderr,
                )
            return int(result.get("exit_code", 0))

        if args.command == "verify":
            with tempfile.TemporaryDirectory(prefix="flight-monitor-verify-") as directory:
                result = restore_runtime_backup(
                    args.archive,
                    checksum_path=args.checksum,
                    destination=Path(directory) / "restored",
                    status_path=_backup_status_path(args),
                )
                _print_summary(_verified_summary(result))
            return 0

        if args.command == "restore":
            if args.force_production:
                if args.verify_off_disk:
                    parser.error("--verify-off-disk不可与--force-production同时使用")
                if not args.pre_restore_output_dir:
                    parser.error("--force-production需要--pre-restore-output-dir")
                result = restore_to_production(
                    args.archive,
                    checksum_path=args.checksum,
                    force_production=True,
                    confirmation=args.confirm_production_restore,
                    project_root=args.project_root,
                    pre_restore_output_dir=args.pre_restore_output_dir,
                    **({"forensic_pre_restore": True} if forensic_pre_restore else {}),
                )
                _print_summary(
                    {
                        "status": result.get("status"),
                        "backup_id": result.get("pre_restore_backup_id"),
                        "archive_sha256": None,
                        "file_count": None,
                        "total_bytes": None,
                        "sqlite_integrity": result.get("status") == "restored_to_production",
                        "json_valid": result.get("status") == "restored_to_production",
                        "replay_sha256": {},
                        "production_state_changed": result.get("status")
                        == "restored_to_production",
                        "real_api_calls": 0,
                    }
                )
                return int(result.get("exit_code", 0))
            status_path = _backup_status_path(args)
            result = restore_runtime_backup(
                args.archive,
                checksum_path=args.checksum,
                destination=args.destination,
                status_path=status_path,
            )
            if args.verify_off_disk:
                verify_off_disk_copy(
                    args.archive,
                    args.verify_off_disk,
                    status_path=status_path,
                    backup_id=(result.get("manifest") or {}).get("backup_id"),
                    destination_kind=args.off_disk_kind,
                    allow_trusted_cloud_exception=(
                        args.allow_encrypted_cloud_device_exception
                    ),
                    trusted_cloud_roots=args.trusted_cloud_root,
                )
            _print_summary(_verified_summary(result))
            return 0

        if args.command == "rehearse":
            backup = create_runtime_backup(
                **_create_kwargs(args),
                replay_route=args.route,
                replay_pair=args.pair,
            )
            if backup.get("status") == "busy":
                _print_summary(sanitized_backup_summary(backup))
                return 2
            replay = rehearse_runtime_backup(
                backup["archive_path"],
                checksum_path=backup["checksum_path"],
                route=args.route,
                pair=args.pair,
                restore_destination=args.restore_destination,
                status_path=_backup_status_path(args),
            )
            _print_summary(
                sanitized_backup_summary(
                    backup,
                    restored=replay,
                    replay=replay,
                    production_state_changed=False,
                )
            )
            return 0
    except (
        RuntimeBackupError,
        RuntimeRestoreError,
        BackupEvidenceError,
        OSError,
        ValueError,
    ) as exc:
        detail = "" if forensic or forensic_pre_restore else f": {exc}"
        print(f"[运行备份失败] {type(exc).__name__}{detail}", file=sys.stderr)
        return 1
    raise AssertionError(f"unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
