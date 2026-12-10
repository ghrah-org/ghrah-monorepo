# SPDX-License-Identifier: Apache-2.0
"""用隔离模型夹具和 Chromium 验收真实发行版。"""

import json
import os
import signal
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

REPLY = "发行版验收回环回复"


class ModelHandler(BaseHTTPRequestHandler):
    """仅对验收模型提供本地 Chat Completions 响应。"""

    def do_POST(self) -> None:
        """消费一次请求并返回可由浏览器核对的固定回复。"""
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != "/v1/chat/completions" or request.get("model") != "release-fixture":
            self.send_error(404)
            return
        body = json.dumps(
            {
                "id": "release-fixture",
                "object": "chat.completion",
                "created": 1,
                "model": "release-fixture",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": REPLY},
                        "finish_reason": "stop",
                    }
                ],
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def seed() -> None:
    """从安装代的 SDK 为独立用户目录写入回环端点。"""
    from agentconf import AgentsConfig

    with AgentsConfig() as conf:
        conf.create_provider("release-fixture", "openai", os.environ["GHRAH_RELEASE_MODEL_URL"])
        conf.create_model_endpoint(
            "release-fixture", "deepseek-v4.1-flash", "release-fixture", "openai.chat_completions"
        )


def verify(distro: str, ghrah: str, release: str, evidence: str, temp_parent: str) -> int:
    """验证下载包并保持回环模型运行到正式实例被回收。"""
    scripts = Path(__file__).resolve().parent
    probe = scripts.parent / "ghrah-observer-web" / "e2e" / "distribution-release.mjs"
    args = [
        sys.executable,
        str(scripts / "verify_release.py"),
        "--ghrah",
        ghrah,
        "--release",
        release,
        "--evidence",
        evidence,
        "--temp-parent",
        temp_parent,
    ]
    with ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as server:
        env = {
            **os.environ,
            "GHRAH_RELEASE_MODEL_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "GHRAH_RELEASE_GHRAH": ghrah,
        }
        browser_cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(browser_cache / "ms-playwright"))
        if distro in {"ghrah", "full", "agent-room"}:
            args += ["--prepare", __file__]
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            child = subprocess.Popen(
                [*args, "--", "node", str(probe), distro], env=env, start_new_session=True
            )
            for signum in (signal.SIGINT, signal.SIGTERM):
                signal.signal(signum, lambda number, _: child.send_signal(number))
            return child.wait()
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        seed()
    else:
        raise SystemExit(verify(*sys.argv[1:]))
