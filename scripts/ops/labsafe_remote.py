#!/usr/bin/env python3
"""Minimal SSH helper for deploying labsafe to a Windows host on the LAN.

Connection details come from flags or from LABSAFE_SSH_* environment variables,
so passwords never have to sit in a file:

    $env:LABSAFE_SSH_HOST = "192.168.1.23"
    $env:LABSAFE_SSH_USER = "alice"
    $env:LABSAFE_SSH_PASSWORD = "........"

Commands
    probe                      fingerprint the remote box (OS, python, ports, disk)
    run -- <powershell>        run a PowerShell snippet on the remote box
    put --local a --remote b   upload a file
    get --remote b --local a   download a file

Examples
    py -3.14 scripts/ops/labsafe_remote.py probe
    py -3.14 scripts/ops/labsafe_remote.py run -- "Get-Service sshd"
    py -3.14 scripts/ops/labsafe_remote.py put --local dist.tar.gz --remote C:/Users/alice/labsafe.tar.gz

Absolute paths with drive letters should use forward slashes ("C:/Users/...").

Every command runs through `powershell -EncodedCommand`, so quoting never breaks
regardless of the remote default shell.
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover - older/odd consoles
    pass

try:
    import paramiko
except ImportError:  # pragma: no cover
    sys.exit("paramiko is missing: py -3.14 -m pip install paramiko")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def connect(args: argparse.Namespace) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kwargs = {
        "hostname": args.host,
        "port": args.port,
        "username": args.user,
        "timeout": args.timeout,
        "banner_timeout": args.timeout,
        "auth_timeout": args.timeout,
        "allow_agent": False,
        "look_for_keys": False,
    }
    if args.key:
        kwargs["key_filename"] = args.key
        if args.password:
            kwargs["passphrase"] = args.password
    else:
        kwargs["password"] = args.password
    client.connect(**kwargs)
    return client


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "gbk", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def run_raw(client: paramiko.SSHClient, command: str, timeout: int) -> tuple[int, str, str]:
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    out = _decode(stdout.read())
    err = _decode(stderr.read())
    code = stdout.channel.recv_exit_status()
    return code, out, err


def run_ps(client: paramiko.SSHClient, script: str, timeout: int = 120) -> tuple[int, str, str]:
    """Run a PowerShell snippet remotely; UTF-8 output, no quoting problems."""
    preamble = "[Console]::OutputEncoding=[Text.Encoding]::UTF8\n$ErrorActionPreference='Continue'\n"
    encoded = base64.b64encode((preamble + script).encode("utf-16-le")).decode("ascii")
    return run_raw(
        client,
        f"powershell -NoProfile -NonInteractive -EncodedCommand {encoded}",
        timeout,
    )


def banner(args: argparse.Namespace) -> None:
    print(f"[*] {args.user}@{args.host}:{args.port}")


def do_probe(client: paramiko.SSHClient, args: argparse.Namespace) -> int:
    steps = [
        ("identity", "whoami; $env:COMPUTERNAME"),
        ("os", "(Get-CimInstance Win32_OperatingSystem).Caption; "
               "[Environment]::OSVersion.Version.ToString()"),
        ("hardware", "((Get-CimInstance Win32_Processor | Select-Object -First 1).Name); "
                     "'RAM_GB=' + [math]::Round((Get-CimInstance Win32_OperatingSystem).TotalVisibleMemorySize/1MB,1)"),
        ("disk", "Get-PSDrive -PSProvider FileSystem | "
                 "Where-Object { $_.Used -ne $null } | "
                 "ForEach-Object { $_.Name + ': free=' + [math]::Round($_.Free/1GB,1) + 'GB' }"),
        ("python", "foreach ($c in @('py -3.14 -V','py -V','python -V')) { "
                   "$o = & cmd /c \"$c 2>&1\"; if ($o -match 'Python \\d') { $c + ' -> ' + ($o -join ' ') } }"),
        ("ports", "foreach ($p in @(22,8088,20090)) { "
                  "$c = @(Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue).Count; "
                  "'port ' + $p + ' listeners=' + $c }"),
        ("ssh-service", "Get-Service sshd | ForEach-Object { $_.Name + '=' + $_.Status + '/' + $_.StartType }"),
    ]

    started = time.time()
    failures = 0
    for label, script in steps:
        code, out, err = run_ps(client, script, timeout=args.timeout + 30)
        text = out.strip() or err.strip() or "(no output)"
        print(f"\n--- {label} (exit {code}) ---")
        print(text)
        if code != 0:
            failures += 1
    print(f"\n[*] probe finished in {time.time() - started:.1f}s, {failures} non-zero step(s)")

    # A successful whoami proves we can actually execute, not just connect.
    return 0 if failures == 0 else 1


def do_run(client: paramiko.SSHClient, args: argparse.Namespace, remote_cmd: list[str]) -> int:
    if not remote_cmd:
        sys.exit("run needs a command: ... run -- \"Get-Service sshd\"")
    script = " ".join(remote_cmd) if len(remote_cmd) > 1 else remote_cmd[0]
    code, out, err = run_ps(client, script, timeout=args.timeout)
    if out:
        print(out.rstrip())
    if err.strip():
        print(err.rstrip(), file=sys.stderr)
    return code


def do_put(client: paramiko.SSHClient, args: argparse.Namespace) -> int:
    if not args.local or not args.remote:
        sys.exit("put needs --local and --remote")
    size = os.path.getsize(args.local)
    started = time.time()
    sftp = client.open_sftp()
    try:
        sftp.put(args.local, args.remote)
        remote_size = sftp.stat(args.remote).st_size
    finally:
        sftp.close()
    secs = max(time.time() - started, 0.001)
    print(f"[+] {args.local} -> {args.remote}  {size} bytes in {secs:.1f}s "
          f"({size / secs / 1e6:.1f} MB/s), remote size {remote_size}")
    return 0 if remote_size == size else 1


def do_get(client: paramiko.SSHClient, args: argparse.Namespace) -> int:
    if not args.local or not args.remote:
        sys.exit("get needs --remote and --local")
    sftp = client.open_sftp()
    try:
        sftp.get(args.remote, args.local)
    finally:
        sftp.close()
    print(f"[+] {args.remote} -> {args.local}  {os.path.getsize(args.local)} bytes")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="SSH helper for deploying labsafe to a Windows host.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Examples")[-1] if __doc__ else None,
    )
    parser.add_argument("action", nargs="?", default="probe",
                        choices=["probe", "run", "put", "get"])
    parser.add_argument("--host", default=_env("LABSAFE_SSH_HOST"))
    parser.add_argument("--port", type=int, default=int(_env("LABSAFE_SSH_PORT", "22") or 22))
    parser.add_argument("--user", default=_env("LABSAFE_SSH_USER"))
    parser.add_argument("--password", default=_env("LABSAFE_SSH_PASSWORD"))
    parser.add_argument("--key", default=_env("LABSAFE_SSH_KEY"))
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--local")
    parser.add_argument("--remote")
    parser.add_argument("remote_cmd", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)

    if not args.host:
        sys.exit("missing --host (or set LABSAFE_SSH_HOST)")
    if not args.user:
        sys.exit("missing --user (or set LABSAFE_SSH_USER)")
    if not args.password and not args.key:
        sys.exit("missing --password/--key (or set LABSAFE_SSH_PASSWORD / LABSAFE_SSH_KEY)")

    banner(args)
    client = connect(args)
    try:
        transport = client.get_transport()
        print(f"[+] connected, remote ssh banner: {transport.remote_version}")
        if args.action == "probe":
            return do_probe(client, args)
        if args.action == "run":
            cmd = [c for c in args.remote_cmd if c != "--"]
            return do_run(client, args, cmd)
        if args.action == "put":
            return do_put(client, args)
        if args.action == "get":
            return do_get(client, args)
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
