#!/usr/bin/env python3
"""Check hosted x64 runners and provision verified Colima tools in a fresh CI prefix."""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Release:
    name: str
    version: str
    url: str
    linux: str
    darwin: str

    def source(self, system: str) -> tuple[str, str]:
        url = self.url.format(
            version=self.version,
            system=system,
            os=system.lower(),
            docker_os="mac" if system == "Darwin" else "linux",
        )
        return url, self.darwin if system == "Darwin" else self.linux


# Review against GitHub release asset digests, Docker's .tgz.sha256 and kubectl.sha256.
# Never fetch the expected digest alongside the executable at install time.
RELEASES = (
    Release(
        "colima",
        "0.10.3",
        "https://github.com/abiosoft/colima/releases/download/v{version}/colima-{system}-x86_64",
        "54ea35f4847815d0a1445dbc2bc3dd6469518a38a9e960449e96b044d248d00d",
        "3082737fe8a98afda11cba7d9a20b6e56fe80c6153464beda04bec630758770b",
    ),
    Release(
        "lima",
        "2.3.2",
        "https://github.com/lima-vm/lima/releases/download/v{version}/"
        "lima-{version}-{system}-x86_64.tar.gz",
        "3abeb717581deae347d8ef0ae3e27483ece12b21416000774f6865008dafe399",
        "ee8fdd7001c04ae27056b212cef451a5453fa9533858a2d74773dc8a179f9f6f",
    ),
    Release(
        "docker",
        "29.10.2",
        "https://download.docker.com/{docker_os}/static/stable/x86_64/docker-cli_{version}.tgz",
        "dad5400a24569ff4c5e2c37365016d1e77923fbcd28889af17016c5789c529f4",
        "c22e2b06e490f85d75ebca197f8150ccd1c3477872a5c36abff7c91ae599f7a7",
    ),
    Release(
        "compose",
        "5.8.1",
        "https://github.com/docker/compose/releases/download/v{version}/docker-compose-{os}-x86_64",
        "cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359",
        "59ddcb7f6a077b2b11b361fca4c62a1de20fd44054ec6c98188c9bb993db4fbb",
    ),
    Release(
        "kubectl",
        "1.37.4",
        "https://dl.k8s.io/release/v{version}/bin/{os}/amd64/kubectl",
        "dbb78632a3ce9f64c5dbe98bf4200d3063ef67f806745cdf95caf0e1497f4ca8",
        "c05ca5243893c412800aae8f5fbec76408775bc4df5bff20c0d174cc8a51f410",
    ),
)


class UnsupportedRunner(Exception):
    """The runner cannot provide evidence for this platform."""


class InstallFailure(Exception):
    """Only static reason codes and reviewed tool names may reach the CI log."""


def report(event: str, **fields: object) -> None:
    print(json.dumps({"event": event, "time": int(time.time()), **fields}), flush=True)


def check_kvm() -> None:
    import fcntl

    try:
        with open("/dev/kvm", "r+b", buffering=0) as device:
            # KVM_GET_API_VERSION queries the device without creating a guest.
            if fcntl.ioctl(device, 0xAE00) != 12:
                raise UnsupportedRunner("kvm-api")
    except PermissionError as exc:
        raise UnsupportedRunner("kvm-permission") from exc
    except OSError as exc:
        raise UnsupportedRunner("kvm-unavailable") from exc


def check_vz() -> None:
    try:
        result = subprocess.run(
            ["/usr/bin/swift", "-e", "import Virtualization; print(VZVirtualMachine.isSupported)"],
            timeout=90,
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise UnsupportedRunner("vz-probe") from exc
    if result.stdout.strip() != b"true":
        raise UnsupportedRunner("vz-unavailable")


def preflight(prefix: Path) -> str:
    env = os.environ
    if env.get("GITHUB_ACTIONS") != "true" or env.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise UnsupportedRunner("hosted-runner-required")
    if (
        not prefix.is_absolute()
        or prefix.parent != Path(env.get("RUNNER_TEMP", ""))
        or prefix.name != "joongi-tools"
        or os.path.lexists(prefix)
    ):
        raise UnsupportedRunner("fresh-prefix-required")
    system = platform.system()
    if env.get("RUNNER_ARCH") != "X64" or platform.machine() != "x86_64":
        raise UnsupportedRunner("architecture")
    runner = {"Linux": "Linux", "Darwin": "macOS"}.get(system)
    if not runner or env.get("RUNNER_OS") != runner:
        raise UnsupportedRunner("platform")
    image = env.get("ImageOS", "")
    version = env.get("ImageVersion", "")
    if not re.fullmatch(r"(?:ubuntu24|macos26(?:-intel)?)", image) or not re.fullmatch(
        r"[0-9]{8}(?:\.[0-9]{1,8}){1,3}", version
    ):
        raise UnsupportedRunner("runner-image")
    if image.startswith("ubuntu") != (system == "Linux"):
        raise UnsupportedRunner("runner-image")
    report(
        "runner",
        image=image,
        image_version=version,
        arch="x86_64",
        available_bytes=shutil.disk_usage(prefix.parent).free,
    )
    if system == "Linux":
        check_kvm()
    else:
        check_vz()
    report("virtualization", hypervisor="kvm" if system == "Linux" else "vz", available=True)
    return system


def download(release: Release, system: str, target: Path, deadline: float) -> None:
    """Retry only transient curl failures within the shared installation budget."""
    url, digest = release.source(system)
    for attempt in range(1, 4):
        timeout = min(90, int(deadline - time.monotonic()))
        if timeout < 1:
            raise InstallFailure(f"{release.name}-deadline")
        target.unlink(missing_ok=True)
        command = [
            "/usr/bin/curl",
            "-q",
            "--silent",
            "--fail",
            "--location",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--connect-timeout",
            "15",
            "--max-time",
            str(timeout),
            "--max-filesize",
            str(80 * 1024**2),
            "--write-out",
            "%{http_code}",
            "--output",
            str(target),
            url,
        ]
        try:
            result = subprocess.run(command, timeout=timeout, capture_output=True, check=False)
            code, status = result.returncode, result.stdout
        except subprocess.TimeoutExpired:
            code, status = 28, b""
        if code == 0 and status == b"200":
            sha = hashlib.sha256()
            with target.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024**2), b""):
                    sha.update(chunk)
            if sha.hexdigest() != digest:
                raise InstallFailure(f"{release.name}-sha256")
            return
        transient = code in {5, 6, 7, 18, 28, 52, 55, 56, 92} or (
            code == 22 and status in {b"408", b"429", b"500", b"502", b"503", b"504"}
        )
        report(
            "transfer-failed",
            tool=release.name,
            attempt=attempt,
            exit_code=code,
            http_status=int(status) if re.fullmatch(rb"[0-9]{3}", status) else None,
        )
        if not transient or attempt == 3:
            raise InstallFailure(f"{release.name}-download")
        delay = 2**attempt
        if time.monotonic() + delay >= deadline:
            raise InstallFailure(f"{release.name}-deadline")
        time.sleep(delay)


def unpack(name: str, source: Path, prefix: Path) -> None:
    if name not in {"lima", "docker"}:
        destination = (
            prefix / "docker/cli-plugins/docker-compose"
            if name == "compose"
            else prefix / "bin" / name
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)
        destination.chmod(0o755)
        return
    # Copy regular files only. Keep Lima's guest agent and templates relative to limactl.
    required = (
        {"bin/lima", "bin/limactl", "share/lima/lima-guestagent.Linux-x86_64.gz"}
        if name == "lima"
        else {"bin/docker"}
    )
    with tarfile.open(source, mode="r:gz") as archive:
        for entry in archive:
            path = entry.name.removeprefix("./")
            if path not in required and not (name == "lima" and path.startswith("share/lima/")):
                continue
            if entry.isdir():
                continue
            if not entry.isfile() or ".." in path.split("/") or "\\" in path:
                raise InstallFailure(f"{name}-archive")
            destination = prefix / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            content = archive.extractfile(entry)
            if content is None:
                raise InstallFailure(f"{name}-archive")
            with content, destination.open("xb") as output:
                shutil.copyfileobj(content, output)
            destination.chmod(0o755 if path.startswith("bin/") else 0o644)
            required.discard(path)
    if required:
        raise InstallFailure(f"{name}-archive")


def verify_versions(prefix: Path, home: Path, system: str) -> None:
    """Query client versions only, using an empty home and the staged Compose plugin."""
    env = {
        "HOME": str(home),
        "LIMA_HOME": str(home / ".lima"),
        "DOCKER_CONFIG": str(prefix / "docker"),
        "DOCKER_HOST": f"unix://{home}/unavailable.sock",
        "PATH": os.pathsep.join((str(prefix / "bin"), os.defpath)),
    }
    commands = {
        "colima": ["colima", "--version"],
        "lima": ["limactl", "info"],
        "docker": ["docker", "--version"],
        "compose": ["docker", "compose", "version", "--short"],
        "kubectl": ["kubectl", "version", "--client", "-o", "json"],
    }
    for release in RELEASES:
        command = commands[release.name]
        try:
            result = subprocess.run(
                [str(prefix / "bin" / command[0]), *command[1:]],
                cwd=home,
                env=env,
                capture_output=True,
                timeout=20,
                check=True,
            )
            version = result.stdout.decode().strip()
            if release.name == "lima":
                # Colima checks this JSON before boot. Require our driver and bundled guest agent.
                info = json.loads(version)
                driver = "vz" if system == "Darwin" else "qemu"
                guest_agent = prefix / "share/lima/lima-guestagent.Linux-x86_64.gz"
                if (
                    info["hostOS"] != system.lower()
                    or info["hostArch"] != "x86_64"
                    or driver not in info["vmTypes"]
                    or not info["defaultTemplate"]
                    or not guest_agent.samefile(info["guestAgents"]["x86_64"]["location"])
                ):
                    raise InstallFailure("lima-runtime")
                version = info["version"]
            elif release.name == "kubectl":
                version = json.loads(version)["clientVersion"]["gitVersion"]
            elif release.name != "compose":
                version = version.split(",")[0].split()[-1]
            if not isinstance(version, str) or version.removeprefix("v") != release.version:
                raise InstallFailure(f"{release.name}-version")
        except (
            IndexError,
            KeyError,
            TypeError,
            ValueError,
            OSError,
            subprocess.SubprocessError,
        ) as exc:
            raise InstallFailure(f"{release.name}-version") from exc
        report("verified", tool=release.name, version=release.version)


def install(prefix: Path, system: str) -> None:
    if system == "Linux" and not all(
        shutil.which(cmd) for cmd in ("qemu-system-x86_64", "qemu-img")
    ):
        raise UnsupportedRunner("qemu-required")
    deadline = time.monotonic() + 300
    with tempfile.TemporaryDirectory(dir=prefix.parent) as directory:
        root = Path(directory)
        staging = root / "tools"
        home = root / "home"
        home.mkdir()
        for release in RELEASES:
            source = root / release.name
            download(release, system, source, deadline)
            unpack(release.name, source, staging)
        verify_versions(staging, home, system)
        if os.path.lexists(prefix):
            raise UnsupportedRunner("fresh-prefix-required")
        staging.rename(prefix)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", required=True, type=Path)
    parser.add_argument("--preflight", action="store_true", help="check virtualization only")
    args = parser.parse_args(argv)
    try:
        system = preflight(args.prefix)
        if not args.preflight:
            install(args.prefix, system)
    except UnsupportedRunner as exc:
        report("unverified", reason=str(exc), exit_code=78)
        return 78
    except InstallFailure as exc:
        report("failed", reason=str(exc), exit_code=1)
        return 1
    except (OSError, tarfile.TarError, EOFError):
        report("failed", reason="installation-io", exit_code=1)
        return 1
    report("preflight-passed" if args.preflight else "installed", exit_code=0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
