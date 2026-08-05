import bcrypt
from app.services import auth_service as auth


def test_bernardo_is_a_role():
    assert "bernardo" in auth.ROLES


def test_visible_groups_bernardo_sees_operational_tabs():
    assert auth.visible_groups("bernardo") == (
        "bernardo", "estoque", "logistica", "financeiro",
    )


def test_visible_groups_admin_includes_bernardo_and_clientes():
    g = auth.visible_groups("admin")
    assert "bernardo" in g and "clientes" in g and "comercial" in g


def test_visible_groups_stock_keeps_enquetes_and_clientes():
    assert auth.visible_groups("estoque") == ("estoque", "enquetes", "clientes")
    assert auth.visible_groups("logistica") == ("logistica", "enquetes", "clientes")


def test_verify_credentials_bernardo(monkeypatch):
    h = bcrypt.hashpw(b"Bernard0", bcrypt.gensalt()).decode()
    monkeypatch.setenv("RAYLOOK_USER_BERNARDO_HASH", h)
    assert auth.verify_credentials("bernardo", "Bernard0") == "bernardo"
    assert auth.verify_credentials("bernardo", "errada") is None


def test_bernardo_cannot_cancel():
    assert auth.can_cancel("bernardo") is False


# --- brenda: estoque + logística na mesma pessoa ------------------------------

def test_brenda_is_a_role():
    assert "brenda" in auth.ROLES


def test_visible_groups_brenda_sees_both_operational_tabs():
    # inclui bernardo: ela acompanha as sessões que originam os pacotes que opera
    assert auth.visible_groups("brenda") == (
        "bernardo", "estoque", "logistica", "enquetes", "clientes",
    )


def test_verify_credentials_brenda(monkeypatch):
    h = bcrypt.hashpw(b"Br3nda", bcrypt.gensalt()).decode()
    monkeypatch.setenv("RAYLOOK_USER_BRENDA_HASH", h)
    assert auth.verify_credentials("brenda", "Br3nda") == "brenda"
    assert auth.verify_credentials("brenda", "errada") is None


def test_brenda_percorre_a_esteira_inteira():
    # tudo que estoque faz
    assert auth.can_advance("brenda", "pago", "pendente") is True
    assert auth.can_advance("brenda", "pago", "separado") is True
    assert auth.can_advance("brenda", "pendente", "separado") is True
    # mais o fechamento que é da logística
    assert auth.can_advance("brenda", "separado", "enviado") is True


def test_brenda_nao_inventa_transicao():
    assert auth.can_advance("brenda", "enviado", "separado") is False
    assert auth.can_advance("brenda", "aberto", "fechado") is False
    assert auth.can_advance("brenda", "pendente", "enviado") is False


def test_brenda_nao_desfaz_nada():
    assert auth.can_regress("brenda") is False
    assert auth.can_cancel("brenda") is False
    assert auth.can_restore("brenda") is False


# --- guarda de regressão: estoque e logística não podem mudar -----------------

def test_estoque_e_logistica_inalterados():
    assert auth.can_advance("estoque", "pago", "pendente") is True
    assert auth.can_advance("estoque", "pago", "separado") is True
    assert auth.can_advance("estoque", "pendente", "separado") is True
    assert auth.can_advance("estoque", "separado", "enviado") is False

    assert auth.can_advance("logistica", "separado", "enviado") is True
    assert auth.can_advance("logistica", "pago", "separado") is False
    assert auth.can_advance("logistica", "pendente", "separado") is False


# --- fonte unica de transicoes (consumida tambem pelo front via /api/me) ------

def test_allowed_transitions_espelha_can_advance():
    """Toda transicao listada tem de ser aceita pelo can_advance, e vice-versa.

    Sao as duas leituras da MESMA tabela — se divergirem, o front (que consome
    a lista) e o backend (que valida) discordam, que foi o bug da brenda.
    """
    estados = ["aberto", "fechado", "confirmado", "pago", "pendente",
               "separado", "enviado"]
    for papel in ("estoque", "logistica", "brenda"):
        permitidas = set(auth.allowed_transitions(papel))
        for de in estados:
            for para in estados:
                esperado = (de, para) in permitidas
                assert auth.can_advance(papel, de, para) is esperado, (
                    f"{papel}: {de}->{para} divergiu")


def test_allowed_transitions_por_papel():
    assert set(auth.allowed_transitions("estoque")) == {
        ("pago", "pendente"), ("pago", "separado"), ("pendente", "separado")}
    assert set(auth.allowed_transitions("logistica")) == {("separado", "enviado")}
    assert set(auth.allowed_transitions("brenda")) == {
        ("pago", "pendente"), ("pago", "separado"), ("pendente", "separado"),
        ("separado", "enviado")}
    assert auth.allowed_transitions("papel_inexistente") == ()


def test_acesso_total_so_para_admin_e_test():
    assert auth.tem_acesso_total("admin") is True
    assert auth.tem_acesso_total("test") is True
    for papel in ("brenda", "estoque", "logistica", "bernardo"):
        assert auth.tem_acesso_total(papel) is False
