"""Exercise the CLI and real loopback HTTP without an installed model or API credentials."""

import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        assert "Authorization" not in self.headers
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["model"] == "local"
        self.send_response(200)
        if body["stream"]:
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"model":"stub","choices":[{"delta":{"content":"first"}}]}\n\n')
            self.wfile.flush()
            assert self.server.release.wait(8)
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self.end_headers()
        self.wfile.write(
            b'{"model":"stub","choices":[{"message":{"content":"ok"}}],"usage":{"total_tokens":34}}'
        )


def test_cli_loopback(tmp_path):
    token = secrets.token_urlsafe()
    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as upstream, httpx.Client(trust_env=False) as client:
        upstream.release = threading.Event()
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cfg = tmp_path / "test.toml"
        cfg.write_text(
            Path("relay.toml")
            .read_text()
            .replace(":8080", f":{upstream.server_port}")
            .replace("concurrency = 1", "concurrency = 2")
            .replace("max_pending = 8", "max_pending = 0")
        )
        base = f"http://127.0.0.1:{port}"
        cmd = [
            sys.executable,
            "-m",
            "gridwright_relay.cli",
            "serve",
            "--port",
            str(port),
            "--config",
            str(cfg),
            "--db",
            str(tmp_path / "usage.db"),
        ]
        process = subprocess.Popen(cmd, env=dict(os.environ, GRIDWRIGHT_RELAY_API_KEY=token))
        try:
            for _ in range(100):
                assert process.poll() is None
                try:
                    assert client.get(base + "/health").json() == {"status": "ok"}
                    break
                except httpx.ConnectError:
                    time.sleep(0.1)
            headers = {"Authorization": "Bearer " + token}
            body = {"model": "summary", "messages": [{"role": "user", "content": "test"}]}
            url = base + "/v1/chat/completions"
            assert client.post(url, json=body).status_code == 401
            response = client.post(url, json=body, headers=headers)
            assert response.json()["choices"][0]["message"]["content"] == "ok"
            usage = client.get(base + "/v1/usage", headers=headers).json()
            assert usage[0]["reported_tokens"] == 34
            with client.stream("POST", url, json=body | {"stream": True}, headers=headers) as first:
                lines = first.iter_lines()
                assert "first" in next(lines)
                with client.stream("POST", url, json=body | {"stream": True}, headers=headers) as second:
                    second_lines = second.iter_lines()
                    assert "first" in next(second_lines)
                    assert client.post(url, json=body, headers=headers).status_code == 429
                    upstream.release.set()
                    assert "data: [DONE]" in list(lines)
                    assert "data: [DONE]" in list(second_lines)
            assert client.post(url, json=body, headers=headers).is_success
            upstream.release.clear()
            with client.stream("POST", url, json=body | {"stream": True}, headers=headers) as abandoned:
                incomplete = abandoned.iter_lines()
                assert "first" in next(incomplete)
            for _ in range(60):
                usage = client.get(base + "/v1/usage", headers=headers).json()
                if any(row["status"] == "interrupted" for row in usage):
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("Disconnected stream retained its reservation")
        finally:
            upstream.release.set()
            process.terminate()
            process.wait(timeout=5)
            upstream.shutdown()
