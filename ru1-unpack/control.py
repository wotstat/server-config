#!/usr/bin/python3 -I
"""Single-tenant libvirt controller. SSH may only invoke this file without arguments."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import jwt

CACHE = Path("/var/cache/gup")
ROOT = Path("/var/lib/libvirt/images/gup")
CONFIG = Path("/etc/gup")
SLOT = ROOT / "active"
BASE = ROOT / "noble-server-cloudimg-amd64.img"
REPO = "wotstat/game-unpack-pipeline"
ISSUER = "https://token.actions.githubusercontent.com"
GIB = 1024**3


class Refused(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def command(*args, data=b"", timeout=30):
    return (
        subprocess.run(
            args, input=data, capture_output=True, timeout=timeout, check=True
        )
        .stdout.decode()
        .strip()
    )


def signing_key(token):
    # Retry only retrieval of GitHub's public key set, never a VM operation.
    keys = jwt.PyJWKClient(ISSUER + "/.well-known/jwks", timeout=8)
    for delay in (1, 3, 5, None):
        try:
            return keys.get_signing_key_from_jwt(token).key
        except jwt.exceptions.PyJWKClientConnectionError:
            if delay is None:
                raise
            time.sleep(delay)


def authorize(request):
    token = request["token"]
    key = request["key"]
    require(
        re.fullmatch(r"manual-[1-9][0-9]{0,19}-[1-9][0-9]{0,6}", key), "invalid_key"
    )
    public = signing_key(token)
    claims = jwt.decode(
        token,
        public,
        algorithms=["RS256"],
        issuer=ISSUER,
        audience="gup-ru1",
        options={"require": ["exp", "iat", "nbf"]},
    )
    require(
        claims["repository"] == REPO
        and claims["repository_id"] == (CONFIG / "repo-id").read_text().strip()
        and claims["ref"] == "refs/heads/main"
        and claims["environment"] == "ru1"
        and claims["runner_environment"] == "github-hosted",
        "untrusted_source",
    )
    path = REPO + "/.github/workflows/"
    workflow = claims["workflow_ref"]
    event = claims["event_name"]
    if workflow == path + "process-game-release.yml@refs/heads/main":
        require(
            event == "workflow_dispatch"
            and key == f"manual-{claims['run_id']}-{claims['run_attempt']}",
            "wrong_attempt",
        )
    else:
        require(
            workflow == path + "reconcile-release-resources.yml@refs/heads/main"
            and event in ("workflow_dispatch", "workflow_run")
            and request["op"] == "delete",
            "untrusted_workflow",
        )
    return key


@contextmanager
def locked():
    with (ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def domains():
    return set(command("virsh", "list", "--all", "--name").split())


def active(state):
    name = "gup-" + state["key"]
    if name not in domains():
        return False
    require(command("virsh", "domuuid", name) == state["uuid"], "ownership_mismatch")
    return True


def remove(state):
    if active(state):
        command("virsh", "destroy", state["uuid"])
        require(not active(state), "still_running")
    # Keep the lease until all its files have gone, even after a crash.
    tomb = ROOT / "deleting"
    SLOT.rename(tomb)
    shutil.rmtree(tomb)


def inspect():
    if (ROOT / "deleting").exists():
        shutil.rmtree(ROOT / "deleting")
    if not SLOT.exists():
        return None
    if not (SLOT / "lease").exists():
        # No domain is started before the lease is written.
        require(not any(n.startswith("gup-") for n in domains()), "orphan")
        shutil.rmtree(SLOT)
        return None
    state = json.loads((SLOT / "lease").read_text())
    if (
        time.time() >= state["expires"]
        or time.monotonic() >= state["until"]
        or shutil.disk_usage(ROOT).free < 45 * GIB
        or not active(state)
        or subprocess.run(
            ["nft", "list", "table", "inet", "gup_guard"],
            capture_output=True,
            timeout=5,
        ).returncode
    ):
        remove(state)
        print("Reclaimed " + state["key"], file=sys.stderr)
        return None
    return state


def create(key, deadline):
    require(not any(n.startswith("gup-") for n in domains()), "busy")
    require(time.time() + 300 < deadline <= time.time() + 14430, "deadline")
    command("systemctl", "is-active", "--quiet", "gup-reaper.timer")
    command("nft", "list", "table", "inet", "gup_guard")
    require(shutil.disk_usage(ROOT).free >= 255 * GIB, "low_disk")
    mem = int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1])
    require(mem >= 26 * 1024**2, "low_memory")
    state = dict(
        key=key,
        uuid=str(uuid.uuid4()),
        expires=min(time.time() + 14400, deadline),
        until=time.monotonic() + 14400,
    )
    SLOT.mkdir()
    shutil.chown(SLOT, group="libvirt-qemu")
    SLOT.chmod(0o750)
    (SLOT / "lease.tmp").write_text(json.dumps(state))
    (SLOT / "lease.tmp").rename(SLOT / "lease")
    try:
        private = SLOT / "identity"
        command("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", private)
        public = private.with_suffix(".pub").read_text().strip()
        (SLOT / "init").write_text(
            "#cloud-config\nusers:\n  - name: root\n"
            "    ssh_authorized_keys:\n      - "
            + public
            + "\ndisable_root: false\nssh_pwauth: false\n"
            + """apt:
  preserve_sources_list: false
  primary:
    - arches: [default]
      uri: https://ru.archive.ubuntu.com/ubuntu/
  security:
    - arches: [default]
      uri: https://ru.archive.ubuntu.com/ubuntu/
  conf: |
    Acquire::Retries "3";
    Acquire::https::Timeout "25";
"""
        )
        command(
            "cloud-localds",
            "--network-config=" + str(CONFIG / "netplan.yaml"),
            SLOT / "seed.iso",
            SLOT / "init",
        )
        command(
            "qemu-img",
            "create",
            "-f",
            "qcow2",
            "-F",
            "qcow2",
            "-b",
            BASE,
            SLOT / "root.qcow2",
            "200G",
        )
        xml = (CONFIG / "guest.xml").read_text().format(path=SLOT, **state)
        (SLOT / "guest.xml").write_text(xml)
        command("virsh", "create", SLOT / "guest.xml")
        require(active(state), "vm_start")
        return state
    except Exception:
        remove(state)
        raise


def cache_runner(version, digest):
    """Refresh only the official public archive. Never unpack anything on RU1."""
    require(
        re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", version), "runner_version"
    )
    require(re.fullmatch("[0-9a-f]{64}", digest), "runner_digest")
    CACHE.mkdir(mode=0o700, exist_ok=True)
    target = CACHE / "runner.tar.gz"

    def matches(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == digest

    if target.exists() and matches(target):
        return
    temp = CACHE / "runner.partial"
    try:
        command(
            "curl",
            "--fail",
            "--silent",
            "--location",
            "--proto",
            "=https",
            "--max-filesize",
            "536870912",
            "--limit-rate",
            "30M",
            "--connect-timeout",
            "8",
            "--max-time",
            "50",
            "--output",
            temp,
            f"https://github.com/actions/runner/releases/download/v{version}/actions-runner-linux-x64-{version}.tar.gz",
            timeout=55,
        )
        require(matches(temp), "runner_digest")
        temp.replace(target)
    except (OSError, subprocess.SubprocessError):
        # The guest can still download the selected version directly.
        pass
    finally:
        temp.unlink(missing_ok=True)


def send_tools(ssh):
    for name in ("runner.tar.gz", "ffdec.zip"):
        archive = CACHE / name
        if archive.is_file():
            with archive.open("rb") as stream:
                subprocess.run(
                    [
                        *ssh,
                        f"umask 022; cat > /opt/{name}.partial && mv /opt/{name}.partial /opt/{name}",
                    ],
                    stdin=stream,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=30,
                )


def bootstrap(state, payload):
    private = SLOT / "identity"
    ssh = [
        "ssh",
        "-F",
        "/dev/null",
        "-oBatchMode=yes",
        "-oIdentitiesOnly=yes",
        "-oConnectTimeout=4",
        "-oStrictHostKeyChecking=accept-new",
        "-oUserKnownHostsFile=" + str(SLOT / "known_hosts"),
        "-i",
        private,
        "root@192.168.244.2",
    ]
    until = time.monotonic() + 180
    while time.monotonic() < until:
        try:
            command(*ssh, "cloud-init status --wait >/dev/null", timeout=45)
            break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            time.sleep(3)
    else:
        raise Refused("guest_not_ready")
    # Holding the lock through submission prevents crossing a delete/recreate.
    with locked():
        require(inspect() == state, "expired")
        try:
            send_tools(ssh)
            command(*ssh, "bash -se", data=payload.encode(), timeout=45)
        finally:
            private.unlink(missing_ok=True)


def operate(request, key):
    op = request["op"]
    with locked():
        state = inspect()
        if op == "reap":
            return "ok"
        if op in ("status", "delete"):
            if not state or state["key"] != key:
                return "absent"
            if op == "status":
                return "running"
            remove(state)
            return "deleted"
        require(op == "create", "operation")
        require(state is None, "busy")
        state = create(key, int(request["deadline"]))
    if "runner_version" in request:
        cache_runner(request["runner_version"], request["runner_digest"])
    bootstrap(state, request["bootstrap"])
    return "created"


def main():
    os.umask(0o077)
    os.chdir("/")
    if sys.argv[1:] == ["reap"]:
        operate({"op": "reap"}, None)
        return
    signal.alarm(300)
    request = json.loads(sys.stdin.buffer.readline(1024 * 1024))
    print(operate(request, authorize(request)))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Never pass request, subprocess output, or exception text to Actions.
        reason = str(error) if isinstance(error, Refused) else type(error).__name__
        if isinstance(error, subprocess.CalledProcessError):
            reason += "-" + error.cmd[0] + "-" + str(error.returncode)
        print("error:" + reason)
        sys.exit(1)
