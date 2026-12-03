#!/usr/bin/env python3
"""Start the labsafe FastAPI app as a plain process (Windows or Linux).

Why this file exists: the app reads its settings from the *process environment*.
On Linux, systemd injects them through ``EnvironmentFile=/opt/labsafe/.env.dify_rag``.
Windows has no equivalent, and nothing in ``web_demo/`` loads ``.env.dify_rag``
(only ``.env.web_demo`` is loaded, by ``app.py`` itself). So this launcher reads
``.env.dify_rag`` and then starts uvicorn in the repo root, which also keeps the
relative paths (``knowledge_base_curated.csv``, ``.cache/rag_index``) valid.

    py -3.14 scripts/ops/serve_labsafe.py
    py -3.14 scripts/ops/serve_labsafe.py --host 127.0.0.1 --port 8088

Explicit OS environment variables win over the file (``override=False``), so a
systemd unit or a shell export still behaves the usual way.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_env_file(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        from dotenv import load_dotenv
    except ImportError:
        print(f"[serve] python-dotenv missing, ignoring {path}", file=sys.stderr, flush=True)
        return False
    return bool(load_dotenv(dotenv_path=str(path), override=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the labsafe web app.")
    parser.add_argument("--env-file", default=str(ROOT / ".env.dify_rag"))
    parser.add_argument("--host", help="default: LABSAFE_HOST or 0.0.0.0")
    parser.add_argument("--port", type=int, help="default: DEMO_PORT or 8088")
    parser.add_argument("--log-level", default="info")
    parser.add_argument("--reload", action="store_true", help="dev only")
    args = parser.parse_args(argv)

    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    env_path = Path(args.env_file).expanduser()
    loaded = load_env_file(env_path)

    host = args.host or os.getenv("LABSAFE_HOST", "0.0.0.0").strip() or "0.0.0.0"
    try:
        port = args.port or int(os.getenv("DEMO_PORT", "8088"))
    except (TypeError, ValueError):
        port = 8088

    try:
        from libs.rag_index import embedding_provider

        provider = embedding_provider()
    except Exception as exc:  # pragma: no cover - diagnostics only
        provider = f"unknown ({exc})"

    print(f"[serve] root={ROOT}", flush=True)
    print(f"[serve] env_file={env_path} loaded={loaded}", flush=True)
    print(f"[serve] retriever={os.getenv('LABSAFE_RETRIEVER', 'legacy')} "
          f"embedding_provider={provider} response_mode={os.getenv('LABSAFE_RESPONSE_MODE', 'local_complete')}",
          flush=True)
    print(f"[serve] listening on http://{host}:{port}", flush=True)

    import uvicorn

    uvicorn.run(
        "web_demo.app:app",
        host=host,
        port=port,
        log_level=args.log_level,
        reload=args.reload,
        access_log=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
