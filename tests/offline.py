"""Run the Django mock suite with local-only Python network access."""

import ipaddress
import os
import socket
import sys
from functools import wraps
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class ExternalNetworkBlocked(PermissionError):
    """An offline test attempted to contact or resolve an external address."""


def _is_localhost(host):
    return isinstance(host, (str, bytes)) and host.lower() in ("localhost", "localhost.", b"localhost", b"localhost.")


def _loopback_host(host, family=socket.AF_INET):
    if isinstance(host, bytes):
        try:
            host = host.decode("ascii")
        except UnicodeError:
            raise ExternalNetworkBlocked("External network access is disabled in offline tests") from None
    if _is_localhost(host):
        return "::1" if family == socket.AF_INET6 else "127.0.0.1"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ExternalNetworkBlocked("External network access is disabled in offline tests") from None
    if address.version == 6 and address.ipv4_mapped:
        address = address.ipv4_mapped
    if not address.is_loopback:
        raise ExternalNetworkBlocked("External network access is disabled in offline tests")
    return host


def _local_address(sock, address, *, outbound=False):
    if sock.family == getattr(socket, "AF_UNIX", None):
        return address
    if sock.family not in (socket.AF_INET, socket.AF_INET6) or not isinstance(address, tuple):
        raise ExternalNetworkBlocked("Only local sockets are allowed in offline tests")
    host, port, *rest = address
    if outbound and port in (53, 853, 5353, 5355):
        raise ExternalNetworkBlocked("DNS sockets are disabled in offline tests")
    return (_loopback_host(host, sock.family), port, *rest)


def _address_method(method, *, outbound):
    @wraps(method)
    def guarded(sock, *args):
        # Validate before the underlying socket method can resolve a hostname.
        return method(sock, *args[:-1], _local_address(sock, args[-1], outbound=outbound))

    return guarded


def _audit_network(event, args):
    if event in ("socket.bind", "socket.connect", "socket.sendto", "socket.sendmsg"):
        sock, address = args
        if address is not None and address != _local_address(sock, address, outbound=event != "socket.bind"):
            raise ExternalNetworkBlocked("Low-level sockets require a numeric loopback address")
    elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo"):
        host = args[0][0] if event == "socket.getnameinfo" else args[0]
        if host is not None and host != _loopback_host(host):
            raise ExternalNetworkBlocked("Low-level DNS resolution is disabled in offline tests")


def install_network_guard():
    resolve = socket.getaddrinfo
    name_info = socket.getnameinfo

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        flags |= socket.AI_NUMERICHOST
        if not family and _is_localhost(host):
            addresses = resolve("127.0.0.1", port, socket.AF_INET, type, proto, flags)
            if socket.has_ipv6:
                addresses += resolve("::1", port, socket.AF_INET6, type, proto, flags)
            return addresses
        local_host = _loopback_host(host, family) if host is not None else None
        return resolve(local_host, port, family, type, proto, flags)

    def getnameinfo(address, flags):
        host, *rest = address
        return name_info(
            (_loopback_host(host), *rest), flags | socket.NI_NUMERICHOST | socket.NI_NUMERICSERV
        )

    def host_info(host):
        return "localhost", [], [_loopback_host(host)]

    socket.getaddrinfo = getaddrinfo
    socket.getnameinfo = getnameinfo
    socket.gethostbyaddr = host_info
    socket.gethostbyname = _loopback_host
    socket.gethostbyname_ex = host_info

    for name in ("bind", "connect", "connect_ex", "sendto"):
        method = getattr(socket.socket, name)
        setattr(socket.socket, name, _address_method(method, outbound=name != "bind"))
    if hasattr(socket.socket, "sendmsg"):
        sendmsg = socket.socket.sendmsg

        def send_local_message(sock, buffers, ancdata=(), flags=0, address=None):
            if address is not None:
                address = _local_address(sock, address, outbound=True)
            return sendmsg(sock, buffers, ancdata, flags, address)

        socket.socket.sendmsg = send_local_message
    sys.addaudithook(_audit_network)
    try:
        sys.audit("socket.getaddrinfo", "offline-guard.invalid", None, 0, 0, 0)
    except ExternalNetworkBlocked:
        return
    raise RuntimeError("The offline network guard did not start")


def plugin_test_labels():
    from utils.plugins import KINDS, discover

    labels = []
    for kind in KINDS:
        if kind == 'locales':
            continue
        for plugin in discover(kind):
            directory = plugin.path / 'tests'
            if directory.is_symlink() or not (directory / '__init__.py').is_file():
                continue
            prefix = f'plugins.{kind}.{plugin.id}.tests'
            for test in sorted(directory.glob('test*.py')):
                if test.is_file() and not test.is_symlink():
                    labels.append(f'{prefix}.{test.stem}')
    return labels


def main():
    if len(sys.argv) > 1:
        raise SystemExit("Usage: python -m tests.offline")

    keep = {
        "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG",
    }
    clean = {key: value for key, value in os.environ.items() if key.upper() in keep or key.startswith("LC_")}
    with TemporaryDirectory(prefix="sspp-offline-") as directory:
        # The suite starts Python subprocesses for the doctor, logging and metrics tests.
        # Give those interpreters the same test-only guard without changing application startup.
        startup = Path(directory) / "sitecustomize.py"
        startup.write_text(
            "from runpy import run_path\n"
            "try:\n"
            f"    run_path({str(Path(__file__).resolve())!r})['install_network_guard']()\n"
            "except Exception:\n"
            "    raise SystemExit('The offline network guard did not start') from None\n",
            encoding="utf-8",
        )
        clean.update(DJANGO_SETTINGS_MODULE="tests.settings", PYTHONPATH=directory, PYTHONDONTWRITEBYTECODE="1")
        with patch.dict(os.environ, clean, clear=True):
            install_network_guard()
            from django.core.management import execute_from_command_line

            execute_from_command_line([
                sys.argv[0], "test", "tests", *plugin_test_labels(), "--settings=tests.settings", "--noinput",
            ])


if __name__ == "__main__":
    main()
