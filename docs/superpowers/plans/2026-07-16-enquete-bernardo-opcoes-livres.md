# Enquetes Bernardo sem restrição de opções — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enquetes da sessão Bernardo (modo acúmulo) passam a aceitar qualquer opção com qty > 0; enquetes gerais mantêm `ALLOWED_QTY` + subset-sum 24 idênticos a hoje.

**Architecture:** A restrição `ALLOWED_QTY` sai do parser puro e migra pros dois handlers de ingest (`PollService.upsert_poll` e `VoteService.process_vote`), onde o título da enquete — logo o tipo de sessão via `accumulate_session_for_title` — é conhecido. O parser vira extração de número cru.

**Tech Stack:** Python 3.11+, FastAPI, PostgREST (`SupabaseRestClient`). Testes: pytest com `FakeSupabaseClient` (in-memory) para handlers e testes puros para o parser.

## Global Constraints

- Arquivo único de produção afetado: `app/services/whatsapp_domain_service.py`.
- `accumulate_session_for_title` já está importado no módulo (L11) — **não** re-importar. `re` também já está importado.
- Detecção de sessão: `accumulate_session_for_title(titulo)` retorna truthy só quando o título contém "Bernardo" (`app/sessions.py`).
- `ALLOWED_QTY = {0, 3, 4, 6, 8, 9, 12, 16, 20, 24}` — set existente no módulo, **não** alterar.
- Enquetes gerais devem manter comportamento **byte-idêntico** (opção "5" descartada, subset-sum 24 intacto).
- Comando de teste do projeto: `DASHBOARD_AUTH_DISABLED=true pytest <path> -v`.
- Commits pequenos; mensagem foca no *porquê*. **Não** dar push sem aprovação do usuário.

---

### Task 1: Opções do poll — parser cru + `upsert_poll` ciente da sessão

Torna a criação de enquete correta para os dois tipos: o parser devolve as opções cruas (qualquer qty > 0) e `upsert_poll` filtra por `ALLOWED_QTY` só nas gerais.

**Files:**
- Modify: `app/services/whatsapp_domain_service.py` (add `_raw_qty_from_text`; `_normalize_options` L142-163; `PollService.upsert_poll` loop de alternativas L419-432)
- Test: `tests/unit/test_whatsapp_domain_utils.py` (parser), `tests/unit/test_whatsapp_domain_services.py` (handler)

**Interfaces:**
- Produces: `_raw_qty_from_text(value: Any) -> int` — extrai o inteiro do texto sem restringir a `ALLOWED_QTY` (0 se ilegível). Consumido pela Task 2.
- Produces: `_normalize_options(options)` passa a manter toda opção com `qty > 0` (qty crua).
- Produces: `upsert_poll` grava alternativas com `qty` crua; nas enquetes gerais filtra `qty not in ALLOWED_QTY`.

- [ ] **Step 1: Escrever teste falho do parser cru + normalize sem filtro**

Em `tests/unit/test_whatsapp_domain_utils.py`, adicionar:

```python
@pytest.mark.parametrize("raw,expected", [
    ("5 peças", 5),
    ("10", 10),
    ("Quero 15 itens", 15),
    ("100 itens", 100),   # cru: não clampa mais
    ("3", 3),
    ("sem número", 0),
    ("", 0),
    (None, 0),
])
def test_raw_qty_from_text(raw, expected):
    assert wds._raw_qty_from_text(raw) == expected


def test_normalize_options_keeps_non_allowed_qty():
    options = ["5 peças", "10", "3"]
    result = wds._normalize_options(options)
    assert [o["qty"] for o in result] == [5, 10, 3]
```

E atualizar o teste existente `test_normalize_options_string_inputs` (o "100" deixa de ser descartado):

```python
def test_normalize_options_string_inputs():
    options = ["3 peças", "6", "100 (inválido)"]
    result = wds._normalize_options(options)
    assert [o["qty"] for o in result] == [3, 6, 100]
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_whatsapp_domain_utils.py -k "raw_qty_from_text or normalize_options" -v`
Expected: FAIL — `AttributeError: module ... has no attribute '_raw_qty_from_text'` e `test_normalize_options_keeps_non_allowed_qty` falha (hoje retorna `[3]`).

- [ ] **Step 3: Adicionar `_raw_qty_from_text` e ajustar `_normalize_options`**

Em `app/services/whatsapp_domain_service.py`, adicionar logo após `_qty_from_text` (após L104):

```python
def _raw_qty_from_text(value: Any) -> int:
    """Extrai o inteiro do texto SEM restringir a ALLOWED_QTY (0 se ilegível)."""
    digits = re.sub(r"\D", "", str(value or ""))
    return int(digits) if digits else 0
```

Em `_normalize_options` (L153-154), trocar:

```python
        q = _qty_from_text(label)
        if q in ALLOWED_QTY and q > 0:
```

por:

```python
        q = _raw_qty_from_text(label)
        if q > 0:
```

- [ ] **Step 4: Rodar testes do parser**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_whatsapp_domain_utils.py -v`
Expected: PASS (todos, incluindo os novos e o atualizado).

- [ ] **Step 5: Escrever testes falhos de `upsert_poll` ciente da sessão**

Em `tests/unit/test_whatsapp_domain_services.py`, dentro de `class TestPollService`, adicionar:

```python
    def test_bernardo_mantem_todas_as_opcoes(self):
        """Enquete Bernardo: opções fora de ALLOWED_QTY viram alternativas."""
        sb = FakeSB(_base_tables())
        svc = PollService(sb)
        options = [
            {"option_external_id": "a", "label": "5", "qty": 5, "position": 0},
            {"option_external_id": "b", "label": "10", "qty": 10, "position": 1},
        ]
        event = _make_poll_event(title="Sessão Bernardo", options=options)

        svc.upsert_poll(event)

        alts = sb.tables.get("enquete_alternativas", [])
        assert sorted(a["qty"] for a in alts) == [5, 10]

    def test_geral_filtra_opcoes_fora_do_allowed(self):
        """Enquete geral: só qty em ALLOWED_QTY vira alternativa."""
        sb = FakeSB(_base_tables())
        svc = PollService(sb)
        options = [
            {"option_external_id": "a", "label": "5", "qty": 5, "position": 0},
            {"option_external_id": "b", "label": "24", "qty": 24, "position": 1},
        ]
        event = _make_poll_event(title="Enquete normal", options=options)

        svc.upsert_poll(event)

        alts = sb.tables.get("enquete_alternativas", [])
        assert [a["qty"] for a in alts] == [24]
```

E atualizar `test_alternativas_ignoram_opcoes_com_qty_invalido` (agora qty ≤ 0 e não-permitidas são puladas de fato):

```python
    def test_alternativas_ignoram_opcoes_com_qty_invalido(self):
        """Enquete geral: opções com qty fora de ALLOWED_QTY não são inseridas."""
        sb = FakeSB(_base_tables())
        svc = PollService(sb)
        options = [
            {"option_external_id": "a", "label": "1 unidade", "qty": 1, "position": 0},
            {"option_external_id": "b", "label": "2 unidades", "qty": 2, "position": 1},
        ]
        event = _make_poll_event(title="Enquete normal", options=options)

        svc.upsert_poll(event)

        alts = sb.tables.get("enquete_alternativas", [])
        assert alts == []
```

- [ ] **Step 6: Rodar e ver falhar**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_whatsapp_domain_services.py::TestPollService -v`
Expected: FAIL — `test_bernardo_mantem_todas_as_opcoes` grava com `_qty()` → qty 0; `test_alternativas_ignoram_opcoes_com_qty_invalido` insere linha(s) em vez de lista vazia.

- [ ] **Step 7: Tornar `upsert_poll` ciente da sessão**

Em `app/services/whatsapp_domain_service.py`, substituir o loop de alternativas (L419-432):

```python
        for option in event.options or []:
            self.client.insert(
                "enquete_alternativas",
                {
                    "enquete_id": enquete["id"],
                    "option_external_id": option.get("option_external_id"),
                    "label": option.get("label"),
                    "qty": _qty(option.get("qty")),
                    "position": int(option.get("position") or 0),
                },
                upsert=True,
                on_conflict="enquete_id,qty",
                returning="minimal",
            )
```

por:

```python
        restrict = accumulate_session_for_title(title) is None
        for option in event.options or []:
            qty = int(option.get("qty") or 0)
            if qty <= 0:
                continue
            if restrict and qty not in ALLOWED_QTY:
                continue
            self.client.insert(
                "enquete_alternativas",
                {
                    "enquete_id": enquete["id"],
                    "option_external_id": option.get("option_external_id"),
                    "label": option.get("label"),
                    "qty": qty,
                    "position": int(option.get("position") or 0),
                },
                upsert=True,
                on_conflict="enquete_id,qty",
                returning="minimal",
            )
```

(`title` já existe no escopo, definido em L374.)

- [ ] **Step 8: Rodar testes do handler**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_whatsapp_domain_services.py::TestPollService -v`
Expected: PASS (todos).

- [ ] **Step 9: Rodar suíte relacionada (garantir zero regressão)**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_whatsapp_domain_utils.py tests/unit/test_whatsapp_domain_services.py -v`
Expected: PASS.

- [ ] **Step 10: Commit**

```bash
git add app/services/whatsapp_domain_service.py tests/unit/test_whatsapp_domain_utils.py tests/unit/test_whatsapp_domain_services.py
git commit -m "feat(enquete): opções do poll cruas no parser; upsert_poll filtra ALLOWED_QTY só nas gerais

Bernardo (acúmulo) persiste qualquer opção qty>0; gerais mantêm o set. Restrição
migra do parser pro handler, onde o tipo de sessão é conhecido.

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 2: Voto — parser cru + `process_vote` ciente da sessão

Faz o voto de uma opção livre (ex.: "5") sobreviver ao parser e ser contabilizado nas enquetes Bernardo; nas gerais continua clampando pra `ALLOWED_QTY`. Remove `_qty_from_text`, que fica sem uso.

**Files:**
- Modify: `app/services/whatsapp_domain_service.py` (parse de voto WHAPI L240, Evolution L327 e L340; `VoteService.process_vote` L934; remover `_qty_from_text` L100-104)
- Test: `tests/unit/test_whatsapp_domain_services.py` (`TestVoteService`), `tests/unit/test_whatsapp_domain_utils.py` (remover teste de `_qty_from_text`)

**Interfaces:**
- Consumes: `_raw_qty_from_text` (Task 1).
- Produces: eventos de voto carregam `qty` crua; `process_vote` grava `qty` crua nas Bernardo e clampada (`_qty`) nas gerais.

- [ ] **Step 1: Escrever testes falhos de `process_vote` por sessão**

Em `tests/unit/test_whatsapp_domain_services.py`, dentro de `class TestVoteService`, adicionar:

```python
    def test_bernardo_conta_qty_livre(self):
        """Enquete Bernardo: voto de qty fora de ALLOWED_QTY é gravado cru."""
        enquete = {**_make_enquete(), "titulo": "Sessão Bernardo"}
        enquete_with_join = {**enquete, "produtos": _make_produto()}
        alt = {"id": "alt-5", "enquete_id": _POLL_ID, "qty": 5, "label": "5", "option_external_id": "5"}

        svc, sb = self._make_svc({
            "enquetes": [enquete_with_join],
            "enquete_alternativas": [alt],
            "produtos": [_make_produto()],
        })
        event = _make_vote_event(qty=5, option_external_id="5", option_label="5")

        svc.process_vote(event)

        votos = sb.tables.get("votos", [])
        assert len(votos) == 1
        assert votos[0]["qty"] == 5
        assert votos[0]["status"] == "in"

    def test_geral_clampa_qty_nao_permitido(self):
        """Enquete geral: voto de qty fora de ALLOWED_QTY é clampado pra 0 (out)."""
        enquete = _make_enquete()  # titulo "Enquete 3 6 9 12" (geral)
        enquete_with_join = {**enquete, "produtos": _make_produto()}

        svc, sb = self._make_svc({
            "enquetes": [enquete_with_join],
            "enquete_alternativas": [],
            "produtos": [_make_produto()],
        })
        event = _make_vote_event(qty=5, option_external_id="5", option_label="5")

        svc.process_vote(event)

        votos = sb.tables.get("votos", [])
        assert len(votos) == 1
        assert votos[0]["qty"] == 0
        assert votos[0]["status"] == "out"
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_whatsapp_domain_services.py::TestVoteService -k "bernardo_conta or geral_clampa" -v`
Expected: FAIL — hoje `process_vote` faz `_qty(event.qty)` sempre, então o voto Bernardo grava `qty=0`/`status=out` (assert quebra).

- [ ] **Step 3: Tornar `process_vote` ciente da sessão**

Em `app/services/whatsapp_domain_service.py`, substituir L934:

```python
        qty = _qty(event.qty)
```

por:

```python
        restrict = accumulate_session_for_title(poll.get("titulo")) is None
        qty = _qty(event.qty) if restrict else max(int(event.qty or 0), 0)
```

- [ ] **Step 4: Rodar testes do handler**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_whatsapp_domain_services.py::TestVoteService -v`
Expected: PASS (novos e existentes).

- [ ] **Step 5: Migrar parse de voto pro extractor cru**

Em `app/services/whatsapp_domain_service.py`, trocar `_qty_from_text` por `_raw_qty_from_text` nos 3 call-sites de voto:

- L240 (WHAPI): `qty = _qty_from_text(option_label)` → `qty = _raw_qty_from_text(option_label)`
- L327 (Evolution `selectedOptions`): `q = _qty_from_text(opt_name)` → `q = _raw_qty_from_text(opt_name)`
- L340 (Evolution `contextInfo`): `q = _qty_from_text(opt_name)` → `q = _raw_qty_from_text(opt_name)`

- [ ] **Step 6: Remover `_qty_from_text` (sem uso após a migração)**

Remover a função em `app/services/whatsapp_domain_service.py` (L100-104):

```python
def _qty_from_text(value: Any) -> int:
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return 0
    return _qty(int(digits))
```

Em `tests/unit/test_whatsapp_domain_utils.py`, remover o bloco `test_qty_from_text` (a parametrização + a função). Manter `test_qty_filters_to_allowed_set` (`_qty` continua em uso).

- [ ] **Step 7: Confirmar que `_qty_from_text` sumiu de vez**

Run: `grep -rn "_qty_from_text" app/ tests/`
Expected: nenhum resultado.

- [ ] **Step 8: Rodar a suíte unitária inteira**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/ -q`
Expected: PASS (sem regressões).

- [ ] **Step 9: Verificação no browser (Bernardo)**

Subir local (SQLite/sandbox) e validar a ponta visual:

```bash
cd /root/rodrigo/raylook
.venv/bin/uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Via Playwright MCP: simular/injetar um poll com título contendo "Bernardo" e opções múltiplas de 5 (5/10/15), registrar votos, abrir `/bernardo` e confirmar que as opções aparecem e o acúmulo soma o total correto. Confirmar que uma enquete **geral** com opção "5" continua ignorando essa opção.

- [ ] **Step 10: Commit**

```bash
git add app/services/whatsapp_domain_service.py tests/unit/test_whatsapp_domain_services.py tests/unit/test_whatsapp_domain_utils.py
git commit -m "feat(enquete): voto Bernardo aceita qty livre; parser de voto vira extração crua

process_vote clampa ALLOWED_QTY só nas gerais; Bernardo grava a qty crua.
_qty_from_text removido (sem uso após migração pro extractor cru).

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Notas de execução

- **Push:** não empurrar nada sem aprovação explícita do usuário (branch `feat/enquete-bernardo-opcoes-livres`).
- **Ordem:** Task 1 deixa o sistema consistente (criação de enquete correta; voto Bernardo ainda não contabilizado). Task 2 completa a ponta de voto.
- **Migration necessária (descoberta na execução):** o spec errou ao dizer "sem
  migration". `enquete_alternativas`/`votos`/`votos_eventos` tinham CHECK de banco
  `qty IN (3,4,…,24)` que rejeitava as opções/votos livres do Bernardo (os testes
  com FakeSB não pegam constraint de banco). Corrigido pela migration
  `deploy/postgres/migrations/F066_relax_qty_check_bernardo.sql` (qty>0 /
  qty>=0), + schemas canônicos, aplicada no prod. Dev local SQLite antigo
  (`data/raylook.db`) precisa recriar pra pegar o CHECK novo (SQLite não faz
  ALTER de CHECK); DB novo já nasce correto.
