"""One disposable process per run. No server settings or DB handles inherited."""

import ctypes as c
import errno
import json
import os
import resource
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LIMIT = 2 * 1024 * 1024


def filesystem():
    """Use the strongest supported Landlock file policy through ABI 3. Read only interpreter, module trees and zone data."""
    libc = c.CDLL(None, use_errno=True)
    abi = libc.syscall(444, 0, 0, 1)
    if abi < 1:
        raise RuntimeError("Landlock unavailable")
    allowed = (1 << (12 + min(abi, 3))) - 1
    policy = libc.syscall(444, c.byref(c.c_uint64(allowed)), 8, 0)
    if policy < 0:
        raise RuntimeError("Landlock policy failed")
    try:
        root = Path(__file__).resolve().parents[3]
        paths = [
            Path(sys.base_prefix) / "lib",
            Path(sys.prefix) / "lib",
            Path("/usr/lib"),
            Path("/usr/share/zoneinfo"),
            root / "backend" / "alerts",
            root / "adapters" / "mt4" / "agent",
            Path("/etc/localtime"),
            Path("/dev/null"),
            Path("/dev/urandom"),
            Path.cwd(),
        ]
        for path in paths:
            if not path.exists():
                continue
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rights = allowed if path == Path.cwd() else (12 if path.is_dir() else 4)
                rule = (c.c_uint64 * 2)(rights, fd)
                if libc.syscall(445, policy, 1, c.byref(rule), 0):
                    raise RuntimeError("Landlock rule failed")
            finally:
                os.close(fd)
        if libc.prctl(38, 1, 0, 0, 0) or libc.syscall(446, policy, 0):
            raise RuntimeError("Landlock unavailable")
    finally:
        os.close(policy)
    try:
        Path("/proc/self/environ").read_bytes()
    except PermissionError:
        return
    raise RuntimeError("Unexpected filesystem access")


def restrict():
    if os.getenv("ALERTS_DATABASE_URL") != "sqlite://" or os.getcwd() != os.getenv("HOME"):
        raise RuntimeError("Invalid sandbox")
    for kind, cap in (
        (resource.RLIMIT_AS, 1024**3),
        (resource.RLIMIT_CPU, 55),
        (resource.RLIMIT_FSIZE, 64 * 1024**2),
        (resource.RLIMIT_CORE, 0),
    ):
        resource.setrlimit(kind, (cap, cap))
    import adapters.mt4.agent  # noqa: F401

    filesystem()
    lib = c.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = c.c_void_p
    ctx = c.c_void_p(lib.seccomp_init(0x7FFF0000))
    if not ctx:
        raise RuntimeError("seccomp unavailable")
    try:
        for name in (
            "truncate",
            "openat2",
            "chmod",
            "fchmodat",
            "fchmod",
            "socket",
            "connect",
            "socketpair",
            "execve",
            "execveat",
            "ptrace",
            "process_vm_readv",
            "process_vm_writev",
            "io_uring_setup",
        ):
            n = lib.seccomp_syscall_resolve_name(name.encode())
            if n < 0 or lib.seccomp_rule_add(ctx, 0x50000 | errno.EPERM, n, 0):
                raise RuntimeError("Isolation failure")

        # On ABI 1/2 Landlock cannot block read-only opens with O_TRUNC.
        # A writable descriptor is still required for SQLite ftruncate.
        class Argument(c.Structure):
            _fields_ = [
                ("index", c.c_uint),
                ("op", c.c_uint),
                ("mask", c.c_uint64),
                ("value", c.c_uint64),
            ]

        for syscall, index in ((b"open", 1), (b"openat", 2)):
            num = lib.seccomp_syscall_resolve_name(syscall)
            arg = Argument(index, 7, os.O_TRUNC | os.O_ACCMODE, os.O_TRUNC)
            if num >= 0 and lib.seccomp_rule_add_array(
                ctx, 0x50000 | errno.EPERM, num, 1, c.byref(arg)
            ):
                raise RuntimeError("Truncation guard unavailable")
        if lib.seccomp_load(ctx):
            raise RuntimeError("Isolation failure")
    finally:
        lib.seccomp_release(ctx)
    try:
        socket.socket()
    except PermissionError:
        return
    raise RuntimeError("Networking available")


class Busy(RuntimeError):
    """All sandbox slots within the API container are in use."""


def execute(request=None):
    import fcntl

    # Non-blocking advisory locks work across API workers sharing /tmp. A worker
    # exit releases its descriptor automatically. Never unlink a live lock.
    for n in range(2):
        path = Path(tempfile.gettempdir()) / f"oms-{os.getuid()}-slot-{n}.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            return _execute(request)
        finally:
            os.close(fd)
    raise Busy("模拟执行容量已满，请稍后重试")


def _execute(request=None):
    # Installed API uses /app for the packaged adapter and backend source.
    root = Path(__file__).resolve().parents[3]
    if not (root / "adapters/mt4/agent/mock.py").is_file():
        root = Path("/app")
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="oms-") as home:
        env = dict(
            HOME=home,
            TMPDIR=home,
            ALERTS_DATABASE_URL="sqlite://",
            PYTHONPATH=os.pathsep.join(map(str, (root / "backend", root))),
            OPENBLAS_NUM_THREADS="1",
            PYTHONHASHSEED="0",
            PYTHONDONTWRITEBYTECODE="1",
        )
        result = subprocess.run(
            [sys.executable, "-m", "alerts.simulation.sandbox"],
            input=json.dumps(request).encode(),
            capture_output=True,
            cwd=home,
            env=env,
            timeout=60,
            check=True,
        )
        if len(result.stdout) > LIMIT:
            raise ValueError("Report too large")
        report = json.loads(result.stdout)
        return dict(report, elapsed_ms=int((time.monotonic() - started) * 1000))


if __name__ == "__main__":
    restrict()
    request = json.load(sys.stdin)
    if request is not None:
        from fastapi.encoders import jsonable_encoder
        from pydantic import ValidationError

        from ..capabilities.context import CapabilityError
        from .example import validation_fixture
        from .history import analyze
        from .interactive import handle
        from .joint import fixture, run_joint
        from .scenarios import quick

        if request.get("action") == "joint_fixture":
            request = dict(action="joint", frozen=dict(fixture(), gap=request.get("gap", False)))
        if request.get("action") == "fixture":
            request = dict(
                action="quick", fault=request["fault"], frozen=validation_fixture(request["buy"])
            )
        try:
            print(
                json.dumps(
                    jsonable_encoder(
                        quick(request["frozen"], fault=request.get("fault", False))
                        if request.get("action") == "quick"
                        else run_joint(request["frozen"])
                        if request.get("action") == "joint"
                        else analyze(request["frozen"])
                        if request.get("action") == "replay"
                        else handle(request)
                    )
                )
            )
        except CapabilityError as e:
            print(json.dumps({"error": e.message}))
        except (ValidationError, ValueError, KeyError, ArithmeticError):
            print(json.dumps({"error": "请核对模拟参数"}))
        sys.exit(0)
    from .example import run

    cases = [run(buy) for buy in (True, False)]
    print(
        json.dumps(
            dict(
                source="synthetic",
                suite="r6",
                cases=cases,
                peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
        )
    )
