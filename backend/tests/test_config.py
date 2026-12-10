import os

from app.config import allowed_hosts, configure_environment, frontend_origins, load_environment, refresh_environment


def test_render_hostname_is_allowed_without_opening_all_hosts(monkeypatch):
    monkeypatch.delenv("ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "devrelay.onrender.com")

    assert allowed_hosts() == ["devrelay.onrender.com"]


def test_explicit_allowed_hosts_override_defaults(monkeypatch):
    monkeypatch.setenv("ALLOWED_HOSTS", "app.example.com, api.example.com")

    assert allowed_hosts() == ["app.example.com", "api.example.com"]


def test_frontend_origins_are_read_from_environment(monkeypatch):
    monkeypatch.setenv("FRONTEND_ORIGINS", "https://app.onrender.com/, https://admin.example.com")

    assert frontend_origins() == ["https://app.onrender.com", "https://admin.example.com"]


def test_render_uses_the_deployed_frontend_origin_by_default(monkeypatch):
    monkeypatch.delenv("FRONTEND_ORIGINS", raising=False)
    monkeypatch.setenv("RENDER", "true")

    assert frontend_origins() == ["https://free-api-coding-agent.onrender.com"]


def test_loads_project_root_env_file(tmp_path, monkeypatch):
    backend_root = tmp_path / "backend"
    backend_root.mkdir()
    (tmp_path / ".env").write_text("TEST_PROVIDER_KEY=from-project-root\n", encoding="utf-8")
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)

    loaded = load_environment(backend_root)

    assert loaded == [(tmp_path / ".env").resolve()]
    assert os.environ["TEST_PROVIDER_KEY"] == "from-project-root"


def test_backend_file_beats_project_file_but_process_environment_beats_both(tmp_path, monkeypatch):
    backend_root = tmp_path / "backend"
    backend_root.mkdir()
    (tmp_path / ".env").write_text("TEST_PROVIDER_KEY=from-project-root\n", encoding="utf-8")
    (backend_root / ".env").write_text("TEST_PROVIDER_KEY=from-backend\n", encoding="utf-8")
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)

    load_environment(backend_root)
    assert os.environ["TEST_PROVIDER_KEY"] == "from-backend"

    monkeypatch.setenv("TEST_PROVIDER_KEY", "from-deployment")
    load_environment(backend_root)
    assert os.environ["TEST_PROVIDER_KEY"] == "from-deployment"


def test_explicit_env_file_has_highest_file_precedence(tmp_path, monkeypatch):
    backend_root = tmp_path / "backend"
    backend_root.mkdir()
    custom = tmp_path / "custom.env"
    custom.write_text("TEST_PROVIDER_KEY=from-explicit-file\n", encoding="utf-8")
    (backend_root / ".env").write_text("TEST_PROVIDER_KEY=from-backend\n", encoding="utf-8")
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)

    load_environment(backend_root, str(custom))

    assert os.environ["TEST_PROVIDER_KEY"] == "from-explicit-file"


def test_google_api_key_alias_configures_gemini(tmp_path, monkeypatch):
    backend_root = tmp_path / "backend"
    backend_root.mkdir()
    (backend_root / ".env").write_text("GOOGLE_API_KEY=google-key\n", encoding="utf-8")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    configure_environment(backend_root)

    assert os.environ["GEMINI_API_KEY"] == "google-key"


def test_empty_env_var_is_populated_and_live_edits_reload(tmp_path, monkeypatch):
    backend_root = tmp_path / "backend"
    backend_root.mkdir()
    env_file = backend_root / ".env"
    env_file.write_text("TEST_PROVIDER_KEY=\n", encoding="utf-8")
    monkeypatch.setenv("TEST_PROVIDER_KEY", "")

    configure_environment(backend_root)
    assert os.environ.get("TEST_PROVIDER_KEY", "") == ""

    env_file.write_text("TEST_PROVIDER_KEY=added-later\n", encoding="utf-8")
    os.utime(env_file, (env_file.stat().st_atime, env_file.stat().st_mtime + 2))
    assert refresh_environment(backend_root) is True
    assert os.environ["TEST_PROVIDER_KEY"] == "added-later"
