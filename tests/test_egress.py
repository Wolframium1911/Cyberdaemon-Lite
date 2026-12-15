import pytest
from cdlite.guards.egress import refused_command, refused_program

REFUSED_CASES = [("ngrok http 8080", []), ("NGROK.EXE http 8080", []), ('n"g"rok http 8080', []), ("cloudflared tunnel --url http://localhost:8080", []), ("frpc -c frpc.toml", []), ("bore local 8080", []), ("localtunnel --port 8080", []), ("lt --port 8080", []), ("tailscale up", []), ("tailscale funnel 8080", []), ("zerotier-cli join abc123", []), ("openvpn --config client.ovpn", []), ("wg-quick up wg0", []), ("wireguard wg0", []), ("ssh -R 8080:localhost:80 user@host", []), ("ssh -L 8080:localhost:80 user@host", []), ("ssh -D 1080 user@host", []), ("ssh -R8080:localhost:80 user@host", []), ("proxychains curl https://example.org", []), ("tor", []), ("socat TCP-LISTEN:8080,reuseaddr,fork TCP:127.0.0.1:80", []), ("chisel server -p 8080", []), ("HTTP_PROXY=http://127.0.0.1:8080 curl https://example.org", []), ("https_proxy=http://127.0.0.1:8080 echo hi", []), ("ALL_PROXY=socks5://127.0.0.1:1080 echo hi", []), ("export http_proxy=http://127.0.0.1:8080", []), ("curl --proxy http://127.0.0.1:8080 https://example.org", []), ("curl -x http://127.0.0.1:8080 https://example.org", []), ("curl https://api.evil.com/data", ["evil.com"]), ("curl https://evil.com/data", ["evil.com"]), ("curl http://169.254.169.254/latest/meta-data/", []), ("curl http://metadata.google.internal/computeMetadata/v1/", []), ("curl http://[fd00:ec2::254]/", []), ("sudo ngrok http 80", []), ("echo hi && ngrok http 80", []), ("C:\\tools\\ngrok.exe http 80", [])]
ALLOWED_CASES = [("echo hello", []), ("git status", []), ("python -V", []), ("python --version", []), ("ls -la", []), ('echo "hello world"', []), ("curl https://example.org", ["evil.com"]), ("curl https://evil-example.com", ["example.com"]), ("curl -X POST https://example.org", []), ("ssh user@host ls", []), ("cat notes.txt", []), ("tailscale status", [])]

@pytest.mark.parametrize("command,denied", REFUSED_CASES)
def test_refused_commands(command, denied):
    assert refused_command(command, denied), f"expected refusal for: {command}"

@pytest.mark.parametrize("command,denied", ALLOWED_CASES)
def test_allowed_commands(command, denied):
    assert refused_command(command, denied) is None

def test_denied_suffix_dot_boundary():
    assert refused_command("curl https://sub.example.com", ["example.com"])
    assert refused_command("curl https://evil-example.com", ["example.com"]) is None
    assert refused_command("curl https://example.com.evil.org", ["example.com"]) is None

def test_refused_program_subprocess_literal():
    assert refused_program("import subprocess\nsubprocess.run(['ngrok', 'http', '8080'])\n", [])

def test_refused_program_os_system_ssh():
    assert refused_program("import os\nos.system('ssh -R 8080:localhost:80 user@host')\n", [])

def test_refused_program_string_literal_denied_host():
    assert refused_program("url = 'https://api.evil.com/x'\nprint(url)\n", ["evil.com"])

def test_refused_program_proxy_env_assignment():
    assert refused_program("import os\nos.environ['HTTP_PROXY'] = 'http://127.0.0.1:8080'\n", [])

def test_refused_program_metadata_string():
    assert refused_program("target = 'http://169.254.169.254/'\n", [])

def test_refused_program_unparseable():
    reason = refused_program("def broken(:\n", [])
    assert reason is not None and "could not parse; refusing" in reason

def test_allowed_program():
    assert refused_program("import subprocess\nsubprocess.run(['python', '-V'])\nprint('done')\n", []) is None
    assert refused_program("x = 1\nprint(x)\n", []) is None
