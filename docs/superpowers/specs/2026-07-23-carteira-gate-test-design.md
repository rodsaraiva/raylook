# Role `test` + features em homologação — design

**Data:** 2026-07-23
**Branch:** `feat/system-billing`
**Origem:** a Carteira (faturamento do sistema) está em homologação. Deve aparecer só para um usuário de teste, não para o admin oficial — e servir de padrão para as próximas features em homologação.

## Objetivo

Um role `test` que é **superset** do `admin` (vê o oficial **e** o que está em homologação). O `admin` vê só o oficial. Features em homologação (hoje: a Carteira) aparecem **só para `test`**.

## Decisões

- **Role `test` = acesso total.** Herda todas as permissões do `admin`.
- **Credencial `test`/`test`**, bcrypt, com hash embutido como fallback (placeholder de dev — remover antes de um prod real).
- **Gate de homologação = `is_staging_user(role)`** (`role == "test"`). Ponto único que decide quem vê homologação, no front e no back.
- A Carteira é a primeira feature marcada como homologação; o mecanismo é reaproveitável.

## Componentes

### `app/services/auth_service.py`
- `ROLES += ("test",)`.
- `_hash_for`: se `RAYLOOK_USER_TEST_HASH` não estiver setado e `role == "test"`, retorna o hash embutido de `"test"`.
- `visible_groups("test")` = mesmos grupos do `admin`.
- `can_advance/can_cancel/can_regress/can_restore`: `test` tratado como `admin`.
- Nova `is_staging_user(role) -> bool` (`return role == "test"`).

### `app/routers/billing.py`
- As 3 rotas (`GET ""`, `POST /close`, `GET /export`) exigem `is_staging_user(role)` → 403 caso contrário. Substitui o gate admin-only do `close`. Quando a Carteira sair de homologação, troca-se por `role == "admin"`.

### Frontend
- `templates/dashboard_v2.html`: o rail-step "Sistema" e a view `#finance-view-billing` recebem `data-staging="true"`.
- `static/js/dashboard_v2.js`: após carregar o role, se `currentRole !== "test"`, esconde todo `[data-staging]`. Admin vê o Financeiro normal (a receber/pagos/créditos) mas não a Carteira; `test` vê tudo.

## Testes

- `test`∈`ROLES`; `verify_credentials("test","test") == "test"`; `visible_groups("test") == visible_groups("admin")`; `can_cancel/can_regress("test")` True; `is_staging_user("test")` True e `("admin")` False.
- Rotas billing: `test` → 200; `admin`/`estoque`/sem-role → 403 em `GET`, `POST /close`, `GET /export`.

## Fora de escopo

- UI de gerência de usuários; troca de senha; múltiplos usuários de homologação. (Um role `test` fixo basta por ora.)
- Esconder a *view* no backend renderizado — o gate real são as rotas 403 + o sweep de `[data-staging]`.
