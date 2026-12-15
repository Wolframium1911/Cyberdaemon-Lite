from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def read(p): return (ROOT/p).read_text(encoding="utf-8")
def test_websockets_dependency():
    assert "uvicorn[standard]" in read("pyproject.toml")
def test_duplex_default_full():
    from cdlite.settings import AppSettings
    assert AppSettings().duplex=="full"
def test_no_duplicate_brand_and_pocket():
    html=read("cdlite/web/index.html")
    assert "brand-mark" not in html
    assert "pocket-btn" in html and "pocket-state" in html
    assert 'id="tabBtnPersona"' in html and 'id="tabPersona"' in html
    assert "onboardChecklist" not in html
    assert "Connecting..." in html
def test_persona_api_and_hosting():
    app=read("cdlite/server/app.py")
    assert '"/api/persona"' in app and "cdlite.log" in app
    from cdlite.providers import catalog
    assert all(p["hosting"] in ("local","cloud") for p in catalog())
def test_install_allow_existing():
    assert "--allow-existing" in read("install.bat")
