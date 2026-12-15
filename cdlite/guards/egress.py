"""Egress guard: no hidden routes out for model-requested commands.

Applies only to commands/programs the model asked to run, never to the
user's own scripts. Standard library only; imports nothing from cdlite.
"""
from __future__ import annotations
import ast, re, shlex
from typing import Iterable

PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy")
METADATA_HOSTS = {"169.254.169.254", "metadata.google.internal", "fd00:ec2::254"}
_TUNNEL_TOOLS = {"ngrok", "cloudflared", "frpc", "bore", "localtunnel", "proxychains", "proxychains4", "tor", "torsocks", "torsock", "openvpn", "wg-quick", "wireguard", "chisel"}
_URL_HOST_RE = re.compile(r"://(?:\[([^\]]+)\]|([A-Za-z0-9_.\-]+))")
_BARE_HOST_RE = re.compile(r"\b(?:[a-z0-9\-]+\.)+[a-z]{2,}\b")
_AT_HOST_RE = re.compile(r"@([A-Za-z0-9_.\-]+)")

def _clean(token: str) -> str:
    return token.replace('"', "").replace("'", "").strip().lower()

def _base(token: str) -> str:
    base = re.split(r"[/\\]", _clean(token).strip(";,|&()[]{}"))[-1]
    return base[:-4] if base.endswith(".exe") else base

def _tokens(command: str) -> list[str]:
    try:
        return shlex.split(command, posix=False)
    except ValueError:
        return command.split()

def _hosts_in(text: str) -> set[str]:
    lowered, hosts = text.lower(), set()
    hosts.update(h for h in METADATA_HOSTS if h in lowered)
    for match in _URL_HOST_RE.finditer(text):
        host = (match.group(1) or match.group(2) or "").lower().strip().rstrip(".")
        if host:
            hosts.add(host if host.startswith("fd00") else host.split(":")[0])
    hosts.update(m.group(0).rstrip(".") for m in _BARE_HOST_RE.finditer(lowered))
    hosts.update(m.group(1).lower().rstrip(".").split(":")[0] for m in _AT_HOST_RE.finditer(text))
    return hosts

def _denied_match(host: str, denied_hosts: Iterable[str]) -> str | None:
    host = host.lower().rstrip(".")
    for suffix in denied_hosts or []:
        denied = str(suffix).lower().strip().lstrip(".").rstrip(".")
        if denied and (host == denied or host.endswith("." + denied)):
            return denied
    return None

def refused_command(cmd: str, denied_hosts: list[str] | None = None) -> str | None:
    """Return a refusal reason for a model-requested command, or None."""
    if cmd is None or not str(cmd).strip():
        return None
    command, denied, lowered = str(cmd), list(denied_hosts or []), str(cmd).lower()
    for var in PROXY_VARS:
        if re.search(rf"\b{re.escape(var)}\s*=", lowered):
            return f"proxy environment variable {var.upper()} must not be set"
    raw_tokens, tokens = _tokens(command), [_base(t) for t in _tokens(command)]
    for index, token in enumerate(tokens):
        if token in _TUNNEL_TOOLS:
            return f"tunnel/proxy tool '{token}' is not allowed"
        if token == "lt":
            return "tunnel tool 'lt' (localtunnel) is not allowed"
        if token == "tailscale" and any(t in ("up", "funnel") for t in tokens[index + 1:index + 3]):
            return "tailscale up/funnel is not allowed"
        if token == "zerotier-cli" and index + 1 < len(tokens) and tokens[index + 1] == "join":
            return "zerotier-cli join is not allowed"
        if token == "ssh" and any(t.startswith(("-r", "-l", "-d")) for t in tokens[index + 1:]):
            return "ssh port forwarding (-R/-L/-D) is not allowed"
        if token == "socat" and any("tcp-listen" in t for t in tokens):
            return "socat TCP-LISTEN is not allowed"
        if token in ("curl", "wget"):
            for original in raw_tokens:
                clean = original.replace('"', "").replace("'", "").strip()
                if clean == "-x" or clean.lower().startswith("--proxy"):
                    return "curl proxy option (--proxy/-x) is not allowed"
    hosts = _hosts_in(command)
    for host in sorted(hosts):
        if host in METADATA_HOSTS:
            return f"cloud metadata address '{host}' is not allowed"
    for host in sorted(hosts):
        matched = _denied_match(host, denied)
        if matched:
            return f"denied host '{host}' matches denied suffix '{matched}'"
    return "cloud metadata address 'fd00:ec2::254' is not allowed" if "fd00:ec2::254" in lowered else None

def _dotted(node: ast.AST) -> str:
    parts, current = [], node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr); current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
    return ".".join(reversed(parts)).lower()

def _literals(node: ast.AST) -> list[str]:
    return [c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)]

def refused_program(source: str, denied_hosts: list[str] | None = None) -> str | None:
    """Return a refusal reason for Python source the model wants to run, or None."""
    if source is None:
        return None
    text = source.decode("utf-8", errors="replace") if isinstance(source, bytes) else str(source)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return "could not parse; refusing"
    denied = list(denied_hosts or [])
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for name in names:
                base = name.split(".")[0].lower()
                if base in _TUNNEL_TOOLS or base == "lt":
                    return f"tunnel/proxy tool '{base}' is not allowed"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            reason = refused_command(node.value, denied)
            if reason:
                return reason
        elif isinstance(node, ast.Call):
            dotted, joined = _dotted(node.func), " ".join(_literals(node))
            if joined and "environ" in dotted and any(v in joined.lower() for v in PROXY_VARS):
                return "proxy environment variable must not be set"
            if joined:
                reason = refused_command(joined, denied)
                if reason:
                    return reason
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and "environ" in _dotted(target.value):
                    if any(k.lower() in PROXY_VARS for k in _literals(target.slice)):
                        return "proxy environment variable must not be set"
    return None
