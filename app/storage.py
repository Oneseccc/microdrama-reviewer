"""Where uploads and results live: a local folder in development, Cloudflare R2 in production."""
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Protocol


class Storage(Protocol):
    def get_file(self, key: str, dst: Path) -> Path: ...
    def put_file(self, key: str, src: Path, content_type: str) -> None: ...
    def put_json(self, key: str, obj: dict) -> None: ...
    def get_json(self, key: str) -> dict | None: ...
    def size(self, key: str) -> int | None: ...


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def path(self, key: str) -> Path:
        # Pure string check: Path.resolve() is not reliable on Windows while other threads create the folders.
        parts = key.replace("\\", "/").split("/")
        if not key or key.startswith("/") or ":" in key or any(part in ("", ".", "..") for part in parts):
            raise ValueError("bad key")
        return self.root.joinpath(*parts)

    def get_file(self, key: str, dst: Path) -> Path:
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.path(key), dst)
        return Path(dst)

    def put_file(self, key: str, src: Path, content_type: str) -> None:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, p)

    def put_json(self, key: str, obj: dict) -> None:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        # A unique temp file per write: two writers (heartbeat and final status) must never share one.
        tmp = p.with_name(f"{p.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(obj), encoding="utf-8")
        with self._lock:
            for attempt in range(100):  # on Windows a reader holding the file open blocks the replace briefly
                try:
                    os.replace(tmp, p)
                    return
                except PermissionError:
                    time.sleep(0.02)
            os.replace(tmp, p)

    def get_json(self, key: str) -> dict | None:
        p = self.path(key)
        try:
            return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
        except (json.JSONDecodeError, PermissionError, FileNotFoundError):
            return None

    def size(self, key: str) -> int | None:
        p = self.path(key)
        return p.stat().st_size if p.exists() else None


class R2Storage:
    def __init__(self, account_id: str, bucket: str, access_key_id: str, secret_access_key: str) -> None:
        import boto3

        self.bucket = bucket
        self.s3 = boto3.client("s3", endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
                               aws_access_key_id=access_key_id, aws_secret_access_key=secret_access_key,
                               region_name="auto")

    def get_file(self, key: str, dst: Path) -> Path:
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        self.s3.download_file(self.bucket, key, str(dst))
        return Path(dst)

    def put_file(self, key: str, src: Path, content_type: str) -> None:
        self.s3.upload_file(str(src), self.bucket, key, ExtraArgs={"ContentType": content_type})

    def put_json(self, key: str, obj: dict) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=json.dumps(obj).encode(),
                           ContentType="application/json")

    def get_json(self, key: str) -> dict | None:
        try:
            return json.loads(self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read())
        except self.s3.exceptions.NoSuchKey:
            return None

    def size(self, key: str) -> int | None:
        from botocore.exceptions import ClientError
        try:
            return int(self.s3.head_object(Bucket=self.bucket, Key=key)["ContentLength"])
        except ClientError:
            return None


def make_storage() -> Storage:
    if os.environ.get("R2_BUCKET"):
        return R2Storage(os.environ["R2_ACCOUNT_ID"], os.environ["R2_BUCKET"], os.environ["R2_ACCESS_KEY_ID"],
                         os.environ["R2_SECRET_ACCESS_KEY"])
    return LocalStorage(Path(os.environ.get("DATA_DIR", "data")))
