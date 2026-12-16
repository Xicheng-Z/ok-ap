"""Local preset preferences; does not read or write registered account data."""

import json
import os
from pathlib import Path
from threading import Lock
from uuid import uuid4

from .category_plan import TASK, CategoryStore

LOCAL_SCOPE = "local-seed-presets"
_LOCK = Lock()


class LocalCategoryStore(CategoryStore):
    """Preferences and display cache with no registered accounts."""


def local_category_store(path):
    path = Path(path).resolve()

    def read():
        try:
            fields = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            fields = {}
        except (ValueError, UnicodeError) as exc:
            raise ValueError("本地种子预设无法读取，原文件未修改。") from exc
        if not isinstance(fields, dict):
            raise ValueError("本地种子预设格式错误，原文件未修改。")
        return {
            "account_registry": {LOCAL_SCOPE: {"username": "本机"}},
            "accounts": {LOCAL_SCOPE: {TASK: fields}},
        }

    def update(change):
        with _LOCK:
            fields = change(read())["accounts"][LOCAL_SCOPE][TASK]
            path.parent.mkdir(parents=True, exist_ok=True)
            pending = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
            try:
                pending.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
                os.replace(pending, path)
            finally:
                pending.unlink(missing_ok=True)

    return LocalCategoryStore(read, update)
