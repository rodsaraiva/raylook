# Observability — Prometheus + Grafana (Fase 0)

**Data:** 2026-07-31
**Status:** design aprovado, pendente de plano de implementação

## Contexto

O raylook está em produção em `raylook.v4smc.com` e hoje não tem nenhuma
observabilidade: não existe stack de monitoramento no VPS, o Traefik está sem
`--metrics.prometheus` e a única visibilidade é `docker service logs` e o
`/health` que o healthcheck do Swarm consome.

O objetivo declarado é **estudar observability** implementando Prometheus e
Grafana num sistema real. A restrição declarada é **não impactar a aplicação**.

Essas duas coisas entram em tensão: métricas RED (latência, throughput e taxa de
erro por endpoint) só existem se medidas *de dentro* do processo da aplicação.
Não há observador externo capaz de produzi-las. A Fase 0 resolve a tensão
adiando o RED e extraindo tudo que é obtível sem tocar em uma linha da app.

### Estado do VPS no momento do design

| Recurso | Valor |
|---|---|
| RAM | 15.6 Gi total, ~5.8 Gi disponível |
| Swap | 4.5 Gi de 8 Gi **já em uso** |
| CPU | 4 cores, load ~1.2 |
| Disco | 62 G livres de 193 G |
| `raylook-dashboard` | 1.69 GiB, **sem `memory limit`** |

A pressão de memória é anterior a este trabalho e independente dele, mas é o
motivo de todo serviço desta stack levar `memory limit` explícito.

## Decisões

| Decisão | Escolha | Porquê |
|---|---|---|
| Escopo | Só raylook | Respeita o "isolamento total" do CLAUDE.md |
| Topologia | Stack separada `raylook-obs` | Um `prometheus.yml` inválido nunca trava um deploy da app |
| Acesso ao Grafana | `raylook.v4smc.com/grafana` | Sem DNS novo, sem certificado novo |
| Alertas | Fora de escopo | Ler as métricas antes de decidir o que merece alerta |
| Instrumentação da app | **Fase 1**, fora deste spec | Requisito de não impactar a aplicação |

## Não-objetivos da Fase 0

- Métricas RED por endpoint (Fase 1 — ver seção final).
- Alertmanager, regras de alerta, canais de notificação.
- Logs centralizados (Loki) e tracing distribuído.
- Métricas de negócio (429 do Asaas, pacotes travados, PIX gerados).
- Monitoramento das outras stacks do VPS (Alana, dashboard-bras, Evolution, N8N).
- Habilitar métricas no Traefik — é serviço compartilhado por todos os projetos.

## Arquitetura

```
┌─ network_swarm_public ─────────────────────────────┐
│  Traefik ──┬─→ raylook-dashboard:8000   (intocado) │
│            └─→ obs-grafana:3000  (/grafana)        │
└────────────────────────────────────────────────────┘
┌─ raylook_internal (privada, sem porta no host) ────┐
│  obs-prometheus ──┬─→ obs-postgres-exporter:9187   │
│      ↑            ├─→ obs-cadvisor:8080            │
│  obs-grafana      ├─→ obs-blackbox:9115            │
│                   └─→ ele mesmo :9090              │
└────────────────────────────────────────────────────┘
```

`deploy/docker-stack.yml` **não é modificado**. O serviço
`raylook_raylook-dashboard` não é redeployado em nenhum momento — isso é
verificável (ver Plano de Verificação).

A stack se conecta à overlay `raylook_internal`, que é `external: true` e já
existe. Confirmado que o alias DNS `raylook-dashboard` está registrado nessa
rede, então serviços de outra stack a alcançam pelo nome curto.

## Componentes

Stack `raylook-obs`, definida em `deploy/observability-stack.yml`.

| Serviço | Imagem | Redes | Limite RAM |
|---|---|---|---|
| `obs-prometheus` | `prom/prometheus:v3.1.0` | internal | 512M |
| `obs-grafana` | `grafana/grafana:11.4.0` | internal + public | 256M |
| `obs-postgres-exporter` | `prometheuscommunity/postgres-exporter:v0.16.0` | internal | 64M |
| `obs-cadvisor` | `gcr.io/cadvisor/cadvisor:v0.49.1` | internal | 256M |
| `obs-blackbox` | `prom/blackbox-exporter:v0.25.0` | internal | 64M |

Consumo **esperado**: 450-650 MB de RAM, <1 GB de disco. A soma dos limites
(1152 M) é deliberadamente maior — limite é teto de contenção para um vazamento
não afetar o host, não previsão de uso. Todos com
`placement.constraints: node.role == manager`, espelhando a stack da app.

As tags acima são o alvo; as exatas são conferidas contra o registry no momento
da implementação e travadas por versão (nunca `:latest`, para que um redeploy
não troque a versão sem querer).

### obs-prometheus

Scrape de 15s, retenção de 15 dias com `--storage.tsdb.retention.size=2GB` como
cinto de segurança — a TSDB nunca consegue encher o disco mesmo se a cardinalidade
escapar. Volume `raylook_prom_data`. Sem porta publicada no host; acesso pela UI
só via Grafana ou `docker exec`.

Quatro jobs: `prometheus` (ele mesmo), `postgres`, `cadvisor`, `blackbox`.

### obs-grafana

Servido em subpath, o que exige:

```
GF_SERVER_ROOT_URL=https://raylook.v4smc.com/grafana
GF_SERVER_SERVE_FROM_SUB_PATH=true
GF_SECURITY_ADMIN_PASSWORD=${GRAFANA_ADMIN_PASSWORD}
GF_USERS_ALLOW_SIGN_UP=false
GF_ANALYTICS_REPORTING_ENABLED=false
```

Labels Traefik (seguindo a convenção `traefik.docker.network` já usada e
funcionando na stack da app, apesar de o provider ser `swarm` no Traefik v3):

```
traefik.enable=true
traefik.docker.network=network_swarm_public
traefik.http.routers.raylook-grafana.rule=Host(`raylook.v4smc.com`) && PathPrefix(`/grafana`)
traefik.http.routers.raylook-grafana.entrypoints=websecure
traefik.http.routers.raylook-grafana.tls=true
traefik.http.routers.raylook-grafana.tls.certresolver=letsencryptresolver
traefik.http.routers.raylook-grafana.priority=100
traefik.http.routers.raylook-grafana.service=raylook-grafana
traefik.http.services.raylook-grafana.loadbalancer.server.port=3000
```

A regra do Grafana é mais longa que a da app (`Host(...)` puro), então venceria
por comprimento mesmo sem `priority`. O `priority=100` explícito remove a
dependência desse detalhe de implementação do Traefik.

### obs-postgres-exporter

Conecta em `raylook-postgres:5432` pela overlay interna com um role dedicado
`raylook_monitor` (ver Migration). Expõe conexões ativas/idle, cache hit ratio,
deadlocks, locks em espera, transações commitadas/abortadas e tamanho por tabela.

**Não é impacto zero:** mantém 1-2 conexões abertas e roda queries periódicas em
`pg_stat_*`. É desprezível para o volume do raylook, mas é uma carga real na base
de produção, e está registrado aqui como tal.

### obs-cadvisor

Precisa de mounts do host, todos read-only: `/`, `/var/run`, `/sys`,
`/var/lib/docker`. É a peça mais invasiva da stack.

**Ele enxerga todos os containers do VPS**, não só os do raylook — é limitação
de como cgroups funcionam, não configuração. Isso arranha o isolamento que o
CLAUDE.md pede, então o Prometheus descarta na ingestão tudo que não for raylook:

```yaml
metric_relabel_configs:
  - source_labels: [name]
    regex: 'raylook_.*'
    action: keep
```

Filtrar por `name` (o nome do container, ex. `raylook_raylook-dashboard.1.abc…`)
em vez de por label do Swarm é deliberado: os labels do Docker só aparecem no
cAdvisor se explicitamente permitidos via `--whitelisted_container_labels`, e o
nome sempre está presente.

**Efeito colateral aceito:** métricas de nível de máquina (`machine_*`) não têm
label `name` e são descartadas pelo mesmo filtro. Monitoramento de host está
fora do escopo da Fase 0 — se for desejado depois, entra via node-exporter.

### obs-blackbox

Sonda `https://raylook.v4smc.com/health` a cada 30s pelo módulo `http_2xx`.

A URL **pública** foi escolhida em vez da interna de propósito: assim a sonda
exercita DNS, TLS, roteamento do Traefik e a app — não só a app. Entrega
`probe_success`, `probe_duration_seconds` e `probe_ssl_earliest_cert_expiry`,
esse último dando aviso antecipado de certificado vencendo.

**Custo:** ~2 req/min de tráfego real chegando na aplicação. O `/health` é uma
rota pública que devolve JSON estático, sem I/O.

## Segurança e exposição

- Prometheus e os três exporters ficam **só** na `raylook_internal`, sem porta
  publicada no host. Não são alcançáveis da internet.
- Só o Grafana toca a `network_swarm_public`, e atrás de login (signup
  desabilitado, senha do admin vinda do `deploy/.env`, gitignored).
- Nenhuma rota nova é adicionada à aplicação. O gancho `/metrics` que já existe
  em `_AUTH_PUBLIC_PREFIXES` (`main.py:270`) **permanece sem uso** nesta fase —
  como nenhum endpoint responde nele, não há exposição. Ele volta a importar na
  Fase 1, e o bloqueio na borda do Traefik está especificado lá.

## Migration necessária

Role dedicado de monitoramento no Postgres de produção. `pg_monitor` é role
predefinido do PG10+ e concede leitura das views `pg_stat_*` sem acesso a dados
das tabelas.

```sql
BEGIN;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'raylook_monitor') THEN
    RAISE EXCEPTION 'role raylook_monitor já existe — abortando';
  END IF;
END $$;

CREATE ROLE raylook_monitor WITH LOGIN PASSWORD :'monitor_password';
GRANT pg_monitor TO raylook_monitor;
GRANT CONNECT ON DATABASE raylook TO raylook_monitor;

COMMIT;
```

Arquivo: `deploy/migrations/2026-07-31-role-monitoramento.sql`.
Senha via `psql -v monitor_password="$PG_MONITOR_PASSWORD"`, valor em
`deploy/.env`. **Rollback:** `DROP ROLE raylook_monitor;`.

Não toca em dado nem em schema — só cria um principal de leitura.

## Estrutura de arquivos

```
deploy/
  observability-stack.yml                    # novo — a stack
  observability/
    prometheus.yml                           # scrape configs
    blackbox.yml                             # módulo http_2xx
    grafana/
      provisioning/datasources/prometheus.yml
      provisioning/dashboards/default.yml
      dashboards/
        prometheus-health.json
        postgres.json
        containers-raylook.json
        disponibilidade.json
  migrations/
    2026-07-31-role-monitoramento.sql
```

Bind mounts relativos a `deploy/`, seguindo o padrão que `postgres/schema.sql`
já usa. Isso funciona porque o repositório vive no próprio host de deploy
(`/root/rodrigo/raylook`).

## Dashboards

Provisionados por arquivo e versionados no repo — nada criado clicando na UI.
O que está no repositório é o que sobe, e mudança de dashboard aparece no diff.
O volume `raylook_grafana_data` guarda o que for criado explorando depois.

1. **Saúde do Prometheus** — targets up/down, duração e falhas de scrape,
   séries na TSDB, uso de disco. O "quem vigia o vigia": sem isso você não
   descobre que parou de coletar.
2. **Postgres** — conexões por estado, cache hit ratio, deadlocks, locks em
   espera, tamanho das tabelas, taxa de commit/rollback.
3. **Containers raylook** — CPU, memória vs limite, restarts e throttling dos
   três serviços da stack da app.
4. **Disponibilidade externa** — `probe_success`, latência da sonda e dias até
   o certificado TLS vencer.

## Falhas e isolamento

Toda falha desta stack é isolada da aplicação, porque scrape é **pull**: a app
nunca inicia contato com nada aqui.

| Falha | Efeito na app | Efeito no obs |
|---|---|---|
| Prometheus morre | nenhum | Grafana mostra "no data" |
| Grafana morre | nenhum — router Traefik distinto | `/grafana` dá 502 |
| Exporter perde conexão | nenhum | target `down`, visível no Prometheus |
| Stack inteira removida | nenhum | tudo some |
| `prometheus.yml` inválido | nenhum — arquivo de stack separado | stack de obs não sobe |
| Vazamento de memória no obs | contido pelo `memory limit` | container reiniciado |

## Plano de verificação

1. `promtool check config` na configuração, rodando na própria imagem do
   Prometheus, **antes** de qualquer deploy.
2. Deploy: `docker stack deploy -c deploy/observability-stack.yml raylook-obs`.
3. Todos os 4 targets em `up` na UI do Prometheus.
4. Health check do datasource no Grafana passando, e `/grafana` carregando pelo
   subpath sem CSS quebrado (sintoma clássico de `serve_from_sub_path` errado).
5. Os 4 dashboards renderizando com dado real, não "No data".
6. `docker stats` após 30 min: cada serviço dentro do seu limite.
7. **`docker service ps raylook_raylook-dashboard` mostrando a mesma task de
   antes do trabalho** — prova objetiva de que a aplicação não foi redeployada.
8. `free -h`: confirmar que o swap em uso não subiu materialmente.

## Riscos conhecidos

| Risco | Severidade | Mitigação |
|---|---|---|
| cAdvisor com mounts privilegiados do host | média | read-only; alternativa é cortá-lo e perder CPU/mem por container |
| cAdvisor pesa CPU em host com ~20 containers | baixa | `--docker_only=true`, coletores desnecessários desligados |
| Cardinalidade estourando a TSDB | baixa | `metric_relabel_configs` + teto de 2GB na retenção |
| Grafana público com senha como única barreira | média | signup desabilitado, senha forte no `.env`, sem dado de cliente exposto |
| Pressão de memória do VPS piorando | média | `memory limit` em tudo; item 8 da verificação |
| Deploy manual fora do CI | baixa | stack muda raramente; documentado no README de deploy |

## Fase 1 — RED da aplicação (fora deste spec)

Documentado aqui para que a decisão não precise ser redescoberta.

**Objetivo:** latência, throughput e taxa de erro por endpoint, via
`prometheus-fastapi-instrumentator`.

**Problema central:** o dashboard roda `uvicorn --workers 2`, e cada worker tem
registry próprio. O `/metrics` é servido por um worker qualquer, alternando, e o
Prometheus vê o contador oscilar — interpreta como reset e o `rate()` vira lixo.

**Solução:** modo multiprocess (`PROMETHEUS_MULTIPROC_DIR` em tmpfs). Os workers
escrevem em arquivos mmap num diretório compartilhado e o `/metrics` soma todos.
Isso independe do gunicorn — é o `prometheus_client` operando sobre o filesystem.

**Executar em duas etapas, nesta ordem:**

- **1a — instrumentar com o uvicorn atual.** Não muda o `command:`, não muda o
  caminho de request. O único déficit é que worker morto deixa arquivo órfão
  (o gunicorn tem o hook `child_exit` com `mark_process_dead`; o uvicorn não).
  O dano é pequeno: contador órfão congela num valor constante, e constante
  **cancela na derivada** — `rate()`, `increase()` e `histogram_quantile()` sobre
  `rate()` dos buckets continuam corretos. Só gauge fica inflado, e
  `should_instrument_requests_inprogress` vem desligado por default.
- **1b — trocar para gunicorn + `UvicornWorker` (opcional).** Só depois de 1a
  estar no ar por alguns dias, produzindo baseline. Aí a troca de runtime é
  medida pelo próprio dashboard, e um eventual rollback é decisão informada em
  vez de palpite. Trocar o runtime e estrear a observabilidade no mesmo deploy
  é ficar sem o instrumento exatamente quando ele mais importa.

O risco de heartbeat do gunicorn (arbiter matando worker cujo event loop
travou) foi avaliado como **baixo neste código**: o trabalho pesado passa
consistentemente por `asyncio.to_thread` (`main.py:490`, `509`, `636-637`,
`753`, `770-771`), então o loop não bloqueia. O `requests` síncrono aparece só
nos clients Asaas e MercadoPago, chamados por esse mesmo caminho.

**Configuração obrigatória do instrumentator:**

- `should_ignore_untemplated=True` — um 404 sem rota casada usaria o path cru
  como label e explodiria a cardinalidade.
- `excluded_handlers=["/metrics", "/health"]` — não medir o próprio scrape nem
  o healthcheck de 10s do Swarm.

**Segurança na Fase 1:** `/metrics` já está em `_AUTH_PUBLIC_PREFIXES`
(`main.py:270`), então o endpoint nasceria aberto em
`raylook.v4smc.com/metrics`. Ele precisa continuar público no middleware para
que o scrape interno funcione; o bloqueio vai na borda, com um middleware
`ipallowlist` do Traefik nos labels do dashboard restringindo `/metrics` a
`127.0.0.1/32` — o que devolve 403 para qualquer origem externa sem afetar o
scrape, que nem passa pelo Traefik.
