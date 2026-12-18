"""Release regression tests. Uses disposable storage, a real HTTP server and fresh processes."""
import http.cookiejar
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD = "test-token"
NEW = "e" * 64
OLD_PASSWORD = "test-password-123"
NEW_PASSWORD = "replacement-password-123"
ORIGIN = "https://classcontrol.example.com"


def pe(tag):
    return b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0" + tag


def pair(agent, manager):
    return struct.pack("<I", len(agent)) + agent + manager


class Instance:
    def __init__(self, directory, extra_env=None):
        self.directory = Path(directory)
        self.env = {**os.environ, "DATA_DIR": directory, "ADMIN_ENV_FILE": "", "ADMIN_USER": "admin",
                    "ADMIN_PASSWORD": OLD_PASSWORD, "CLIENT_TOKEN": OLD, "COOKIE_SECURE": "0",
                    "PUBLIC_URL": "https://classcontrol.example.com", **(extra_env or {})}
        self.process = None

    def start(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.process = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT,
                                        env={**self.env, "PORT": str(self.port)})
        for _ in range(100):
            if self.process.poll() is not None:
                raise AssertionError("server exited at startup")
            try:
                with urllib.request.urlopen(self.base + "/health", timeout=1) as response:
                    assert json.load(response) == {"status": "ok"}
                return
            except OSError:
                time.sleep(.1)
        raise AssertionError("server did not start")

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)

    def client(self):
        return Client(self)


class Client:
    def __init__(self, instance):
        self.instance = instance
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = ""

    def req(self, path, body=None, expected=200, token=None, csrf=None, binary=False, download=False):
        headers = {"Content-Type": "application/octet-stream" if binary else "application/json",
                   "X-CSRF-Token": self.csrf if csrf is None else csrf}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(self.instance.base + path,
                                     data=body if binary or body is None else json.dumps(body).encode(),
                                     headers=headers)
        try:
            response = self.op.open(req, timeout=8)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            data = response.read()
            assert response.code == expected, (path, response.code, data[:200])
            assert "no-store" in response.headers["Cache-Control"]
            return data if download else json.loads(data)

    def login(self, user="admin", password=OLD_PASSWORD):
        self.csrf = self.req("/api/login", {"username": user, "password": password})["csrf"]

    def snapshot(self):
        return self.req("/api/admin/settings")

