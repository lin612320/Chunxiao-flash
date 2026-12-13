"""配置管理：加载 config.json，提供默认值与访问接口。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[2]

DEFAULT_CONFIG: Dict[str, Any] = {
    "daemon": {
        "enabled": True,
        "interval_seconds": 300,
        "auto_fix_safe": True,
        "startup_delay_seconds": 30,
        "log_retention_days": 30,
    },
    "model": {
        "runtime": "llamacpp",                       # llamacpp | ollama
        "llamacpp_host": "http://127.0.0.1:8721",    # 本地 llama-server（OpenAI 兼容 /v1）
        "llamacpp_port": 8721,
        "llamacpp_binary": "bin/llamacpp/llama-server.exe",
        "llamacpp_model": "models/chunxiao-main.gguf",
        "primary": "chunxiao-flash",
        "fast": "chunxiao-flash",
        "host": "http://127.0.0.1:11434",            # 回落 ollama 时使用
        "timeout_seconds": 180,
        "temperature": 0.2,
        "num_ctx": 16384,
        "num_gpu": 0,
        "threads": 0,                                # 0 = 按 CPU 核数自动
        "max_tokens": 768,
    },
    "rag": {
        "enabled": True,
        "kb_dir": "kb",
        "index_dir": "index",
        "top_k": 4,
        "min_score": 0.12,
    },
    "safety": {
        "auto_levels": ["L1"],
        "require_confirm": True,
        "auto_whitelist": [
            "flush_dns",
            "restart_safe_service",
            "clear_temp_files",
            "release_renew_ip",
        ],
        "max_auto_fixes_per_run": 3,
        "cooldown_minutes": 15,
    },
    "notify": {
        "desktop_toast": True,
        "log_file": True,
    },
}

CONFIG_PATH = ROOT / "config.json"


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


class Config:
    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self.data = _deep_merge(DEFAULT_CONFIG, self._load())
        self._ensure_dirs()

    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _ensure_dirs(self) -> None:
        for name in ("logs", "index", "models", "kb"):
            (ROOT / name).mkdir(parents=True, exist_ok=True)

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def save(self) -> None:
        self.path.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8"
        )


_config: Config | None = None


def get_config() -> Config:
    global _config
    if _config is None:
        _config = Config()
    return _config
