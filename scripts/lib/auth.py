"""Token and namespace options shared by stress.py and chaos.py (D23)."""

import argparse
import os

from lib.kube import Kube, KubeError


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--token",
        default=os.environ.get("KJOB_TOKEN"),
        help="token for the job API. Default: KJOB_TOKEN, else a fresh token of --user",
    )
    p.add_argument(
        "--user",
        default=os.environ.get("DEMO_USER", "demo"),
        help="ServiceAccount to get a token for when --token is not set",
    )
    p.add_argument(
        "--users-namespace",
        default=os.environ.get("USERS_NAMESPACE", "jobplatform-users"),
        help="namespace of the user ServiceAccounts",
    )
    p.add_argument(
        "--storage-namespace",
        default=os.environ.get("STORAGE_NAMESPACE", "storage"),
        help="namespace of SeaweedFS and the S3 reader Secret",
    )


def resolve_token(args: argparse.Namespace, kube: Kube) -> str:
    """--token, else a two-hour token of --user for the audience job-api."""
    if args.token:
        return args.token
    try:
        return kube.create_token(args.user, args.users_namespace)
    except KubeError as exc:
        raise SystemExit(f"setup error: cannot get a token for {args.user}: {exc}") from exc
