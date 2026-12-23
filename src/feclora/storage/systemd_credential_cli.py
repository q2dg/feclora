"""Provision encrypted systemd credentials from protected local source files."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from feclora.storage.credential_source import CredentialSourceError, read_source_file
from feclora.storage.systemd_credential_store import (
    CREDENTIAL_KINDS, DEFAULT_ROOT, SystemdCredentialStore, SystemdCredentialStoreError,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="feclora-systemd-credential")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    put = commands.add_parser("put", help="Encrypt a protected local credential file")
    put.add_argument("--id", required=True)
    put.add_argument("--kind", required=True, choices=CREDENTIAL_KINDS)
    put.add_argument("--source", required=True, help="Root-owned private source file")
    put.add_argument("--replace", action="store_true")
    remove = commands.add_parser("remove", help="Remove an encrypted credential")
    remove.add_argument("--id", required=True)
    remove.add_argument("--kind", required=True, choices=CREDENTIAL_KINDS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    store = SystemdCredentialStore(args.root)
    try:
        if args.command == "put":
            source = read_source_file(args.source)
            reference = store.put(args.id, args.kind, source, replace=args.replace)
            print(reference["path"])
        else:
            # Keep the CLI's destructive path under the same cross-manager
            # lifecycle lock as the API so a referenced credential cannot be
            # removed through this alternate entry point.
            with store.lifecycle_lock():
                from feclora.storage.repository_manager import RemoteRepositoryManager
                credential_path = str(store._path(args.id, args.kind))
                if RemoteRepositoryManager(credential_root=store.root).credential_is_referenced(credential_path):
                    raise SystemdCredentialStoreError(
                        "credential is still referenced by a saved remote repository"
                    )
                if args.kind == "s3":
                    from feclora.storage.s3_repository_manager import S3RepositoryManager
                    if S3RepositoryManager(credentials=store).credential_is_referenced(args.id):
                        raise SystemdCredentialStoreError(
                            "credential is still referenced by a saved S3 repository"
                        )
                store.remove(args.id, args.kind)
            print("Encrypted credential removed.")
        return 0
    except (CredentialSourceError, SystemdCredentialStoreError) as exc:
        print(f"feclora-systemd-credential: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
