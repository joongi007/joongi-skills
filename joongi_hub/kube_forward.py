"""Worker-owned kubectl forwards. EOF on the guard pipe also handles a crashed worker."""

import os
import re
import selectors
import subprocess
import sys
import time
from pathlib import Path


def guard(args):
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as child:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(sys.stdin, selectors.EVENT_READ)
                selector.register(child.stdout, selectors.EVENT_READ)
                budget = 2048
                while child.poll() is None:
                    for key, _ in selector.select(0.5):
                        if key.fileobj == sys.stdin:
                            return
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            return
                        # Preserve only the startup banner. Keep draining per-connection logs.
                        if budget:
                            budget -= os.write(sys.stdout.fileno(), chunk[:budget])
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()


def close(process):
    process.stdin.close()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    finally:
        process.stdout.close()


def start(command, environment, port):
    process = subprocess.Popen(
        [sys.executable, "-I", "-B", str(Path(__file__).resolve()), *command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=environment,
    )
    try:
        deadline = time.monotonic() + 10
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            data = b""
            while len(data) < 2048 and time.monotonic() < deadline:
                if not selector.select(max(0, deadline - time.monotonic())):
                    break
                part = os.read(process.stdout.fileno(), 512)
                if not part:
                    break
                data += part
                match = re.search(rb"(?m)^Forwarding from 127\.0\.0\.1:(\d{1,5}) -> ", data)
                if (
                    match
                    and 1024 <= int(match[1]) <= 65535
                    and (port == "auto" or int(match[1]) == port)
                ):
                    return process, int(match[1])
        raise ValueError("loopback forward did not become ready")
    except BaseException:
        close(process)
        raise


def service(runtime, job):
    ports = {}
    for name, unit in job["preset"]["components"].items():
        if "host_port" not in unit:
            continue
        key = (job["id"], name)
        previous = runtime.forwards.get(key)
        if previous and previous[0].poll() is not None:
            close(previous[0])
            del runtime.forwards[key]
            previous = None
        if previous is None:
            port = unit["host_port"]
            mapping = ("" if port == "auto" else str(port)) + ":" + str(unit["port"])
            previous = runtime.kube(
                job,
                "port-forward",
                "--address=127.0.0.1",
                "service/jh-" + job["id"] + "-" + name,
                mapping,
                forward=port,
            )
            runtime.forwards[key] = previous
        ports[name] = previous[1]
    return ports


def stop(runtime, identity=None):
    for key, item in list(runtime.forwards.items()):
        if not identity or key[0] == identity:
            close(item[0])
            runtime.forwards.pop(key, None)


if __name__ == "__main__":
    if sys.argv[1] != "kubectl":
        raise SystemExit(2)
    guard(sys.argv[1:])
