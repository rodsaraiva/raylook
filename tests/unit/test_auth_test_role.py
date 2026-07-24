"""Role `test` (superset do admin) + gate de features em homologação."""
from app.services import auth_service as auth


def test_test_role_registered():
    assert "test" in auth.ROLES


def test_verify_credentials_test_test(monkeypatch):
    # sem env RAYLOOK_USER_TEST_HASH → usa o hash embutido de "test"
    monkeypatch.delenv("RAYLOOK_USER_TEST_HASH", raising=False)
    assert auth.verify_credentials("test", "test") == "test"
    assert auth.verify_credentials("test", "wrong") is None


def test_test_visible_groups_equals_admin():
    assert set(auth.visible_groups("test")) == set(auth.visible_groups("admin"))
    assert "financeiro" in auth.visible_groups("test")


def test_test_has_admin_permissions():
    assert auth.can_cancel("test") is True
    assert auth.can_regress("test") is True
    assert auth.can_restore("test") is True
    assert auth.can_advance("test", "pago", "pendente") is True


def test_is_staging_user():
    assert auth.is_staging_user("test") is True
    assert auth.is_staging_user("admin") is False
    assert auth.is_staging_user("estoque") is False


def test_env_hash_overrides_fallback(monkeypatch):
    # se a env estiver setada, ela vence o fallback embutido
    import bcrypt
    h = bcrypt.hashpw(b"outra", bcrypt.gensalt(rounds=4)).decode()
    monkeypatch.setenv("RAYLOOK_USER_TEST_HASH", h)
    assert auth.verify_credentials("test", "outra") == "test"
    assert auth.verify_credentials("test", "test") is None
