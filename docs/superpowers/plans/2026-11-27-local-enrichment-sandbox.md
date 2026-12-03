# Sandbox local para enriquecimento bibliográfico — Plano de implementação

> **Para agentes de implementação:** use `superpowers:executing-plans` para executar as tarefas em ordem. Cada mudança de comportamento começa por teste que falha. Esta execução será feita na branch existente, sem worktree, commits ou integração.

**Objetivo:** preparar `julib_sandbox` como cópia local protegida de `julib`, oferecer comandos e interface sandbox identificáveis e produzir uma prévia bibliográfica de dez livros sem qualquer escrita no banco.

**Arquitetura:** clonar a base local sem substituir nenhuma base; executar comandos sandbox com `.env.sandbox` e uma guarda que valida o banco real no PostgreSQL; desativar Cloudinary de forma explícita. O limitador reutilizável opera por host e é compartilhado somente pelo comando de enriquecimento em sandbox; a prévia seleciona dados dentro de transação `READ ONLY`, consulta provedores depois de fechar a transação e salva um JSON privado que origina o CSV offline.

**Stack:** Django 5.2, Python 3.13, PostgreSQL 17, `psycopg`, `httpx`, Make, Vue 3, TypeScript, Vite e Vitest.

**Design:** [2026-11-27-local-enrichment-sandbox-design.md](../specs/2026-11-27-local-enrichment-sandbox-design.md)

## Restrições globais

- Não acessar Supabase nem banco remoto; qualquer conexão de sandbox deve usar host loopback e `current_database() = julib_sandbox`.
- Não alterar `julib`, outro banco existente, volume, Cloudinary ou configuração privada existente.
- `make enrich-sandbox` nunca encaminha `--apply`; `enrich_books` também rejeita `--apply` com `SANDBOX_MODE=true`.
- A seleção da prévia usa os critérios atuais e `order_by("pk")`; o limite inicial é 10.
- A transação de seleção usa `SET TRANSACTION READ ONLY` antes da primeira consulta; não manter transação aberta durante chamadas HTTP.
- Limitador usa intervalo mínimo de 1 segundo por host, relógio monotônico, `Retry-After` no máximo 60 segundos, interrupção na segunda resposta 429 por host e após três falhas consecutivas de transporte/HTTP por host. Ausência de resultado e 404 não são falhas.
- Não repetir automaticamente nenhuma consulta, não comparar provedores por consultas adicionais e não alterar o fluxo de provedores fora do comando sandbox.
- O frontend sandbox usa `127.0.0.1:5174` e API `127.0.0.1:8001`, valida ambos e bloqueia sessão/catálogo sem confirmação explícita de modo sandbox pelo backend.
- Não automatizar OAuth; solicitar login manual se necessário. Não expor credenciais ou conteúdo integral dos relatórios em stdout, logs, documentação pública ou Git.
- Não remover bancos/volumes, atualizar dependências, corrigir avisos npm, criar commits/releases/PRs, integrar a branch, publicar ou alterar Actions.

## Foco da revisão

1. **DSN herdada aponta para host remoto ou banco `julib`:** teste da guarda confirma rejeição antes de iniciar comando ou consulta de usuário.
2. **`julib_sandbox` já existe ou `julib` tem conexões ativas:** teste do clonador aborta sem reutilizar/excluir banco nem encerrar sessões.
3. **HTTP 429 com `Retry-After` maior que 60 s ou repetido:** testes confirmam interrupção parcial e ausência de chamada prematura ao mesmo host.
4. **Alguém chama `enrich_books --apply` diretamente sob sandbox:** teste confirma erro antes de consultar ou gravar dados.
5. **Frontend sandbox recebe backend sem modo confirmado ou URL/porta inesperadas:** teste confirma que sessão e catálogo não são carregados.

## Tarefas

### Task 1: limitador reutilizável por host

**Arquivos:** criar `backend/library/rate_limit.py`; criar `backend/tests/test_provider_rate_limit.py`.

**Interface:** `HostRateLimiter(min_interval: float = 1.0, max_retry_after: float = 60.0, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep, wall_clock: Callable[[], float] = time.time)`. Métodos: `before_request(host: str) -> bool`, `observe_response(host: str, status_code: int, headers: Mapping[str, str]) -> None`, `observe_failure(host: str) -> None`; propriedades `events` e `stop_reason`. `before_request` retorna falso depois de uma interrupção e nunca encurta um prazo do servidor.

- [ ] Escrever testes para intervalo mínimo por host, relógio monotônico simulado e independência entre dois hosts.
- [ ] Executar `uv run --directory backend pytest tests/test_provider_rate_limit.py -q`; confirmar falha por ausência do componente.
- [ ] Implementar o limitador. Converter `Retry-After` numérico ou HTTP-date em duração, guardar prazo monotônico, rejeitar intervalo inferior a 1 s, parar se prazo exceder 60 s, na segunda 429 por host e após três falhas consecutivas por host. Registrar eventos sem URL, segredo ou header completo.
- [ ] Adicionar testes simulados para delta/date, 429 repetido, `Retry-After` acima do teto, falhas consecutivas, reset de falhas por sucesso e 404 sem falha; confirmar que os testes passam.
- [ ] Confirmar que todos os testes são determinísticos e não chamam a rede.

### Task 2: integração com provedores e prévia auditável

**Arquivos:** modificar `backend/library/providers.py` e `backend/library/management/commands/enrich_books.py`; criar `backend/library/enrichment_report.py`, `scripts/enrichment_report_csv.py` e `backend/tests/test_enrichment_report.py`; ampliar `backend/tests/test_provider_metadata.py` e `backend/tests/test_book_metadata_enrichment.py`.

**Interface:** `Lookup(rate_limiter: HostRateLimiter | None = None)`; quando presente, cada chamada HTTP em `json()` e `image()` pede autorização por hostname antes de `bounded_get` e registra status/falha depois. O comando aceita `--host-delay` (default sandbox 1 s; mínimo 1 s); cada `Lookup` dos livros recebe a mesma instância do limitador. Sem limitador, buscas da API continuam sem mudança.

- [ ] Criar testes que injetem `bounded_get` falso e provem espaçamento em chamadas `json`, lookups de obra, redirects/imagens e hosts independentes, com a mesma instância em livros distintos.
- [ ] Criar testes para 429 em `json` e `image`, ausência de retentativa da chamada, interrupção após 429 persistente/limite/falhas e inclusão de evento no relatório parcial.
- [ ] Executar os testes direcionados e confirmar falha antes da integração.
- [ ] Implementar integração opcional em todas as rotas HTTP de `Lookup`; preservar exatamente o caminho não limitado usado pela API normal.
- [ ] Adicionar teste para `--apply` rejeitado sob `SANDBOX_MODE`, antes de qualquer leitura de livro.
- [ ] Adicionar teste que inspeciona `transaction_read_only` durante a seleção no sandbox e prova que a transação termina antes da chamada de provedor. Executar `SET TRANSACTION READ ONLY` antes da primeira consulta; selecionar e materializar os livros com critérios existentes e ordem por PK.
- [ ] Construir metadados JSON com `report_schema_version`, UUID, início UTC, duração monotônica, commit, versão Julib, parâmetros efetivos, prioridades, IDs selecionados/processados, estado final/motivo, eventos e detalhes por livro/campo. Incluir valores existentes/candidatos, fonte e motivos de rejeição quando disponíveis, contagens de estado por campo/provedor. Garantir que interrupções escrevam relatório parcial.
- [ ] Alterar o stdout do comando para totais, estado e caminho apenas; capturar detalhes em memória/JSON privado. Testar que ISBN/título/valores não aparecem em stdout.
- [ ] Implementar conversor JSON → CSV sem Django/HTTP, com uma linha por livro/campo, preservando metadados de execução e sem sobrescrever destino. Testar que duas saídas repetem a mesma amostra e que não consultam provedores.
- [ ] Executar `uv run --directory backend pytest tests/test_provider_rate_limit.py tests/test_provider_metadata.py tests/test_book_metadata_enrichment.py tests/test_enrichment_report.py -q`.

### Task 3: guarda sandbox, clone e fingerprints

**Arquivos:** criar `backend/library/sandbox.py`, `backend/library/management/commands/check_sandbox.py`, `scripts/clone_sandbox.py`, `scripts/sandbox_db_fingerprint.py`; criar `backend/tests/test_sandbox.py` e `backend/tests/test_sandbox_clone.py`.

**Interface:** `validate_sandbox_connection(connection=django.db.connection) -> None` exige `SANDBOX_MODE`, `DEBUG`, PostgreSQL, host loopback, nome configurado e `SELECT current_database()` igual a `julib_sandbox`. `check_sandbox` também executa Django checks e `migrate --check`, sem pytest/E2E. O clonador aborta se alvo existir e nunca termina conexões. O fingerprint escreve somente digests/counts por tabela e sequência, sem linhas.

- [ ] Testar DSN válida; falta de flag; banco `julib`; host remoto, nome DNS com resolução para loopback, host vazio/socket e mismatch de `current_database()`. Falsificar a conexão para não tocar em bancos de dados.
- [ ] Testar clonador quando destino existe, origem possui sessões ativas e erro do template: deve abortar/usar fallback documentado sem apagar ou terminar sessão. Testar decisões do fallback com subprocessos falsos.
- [ ] Testar fingerprints estáveis em dados iguais e diferentes após alterar linha, relação ou sequência; afirmar que saída não inclui valores de linha.
- [ ] Implementar guarda de conexão e comando sem executar migrations. O comando compara migrations, tabelas, constraints/validação, sequências, ACLs e integridade.
- [ ] Implementar clone local: capturar referência real da origem no início; usar `CREATE DATABASE julib_sandbox TEMPLATE julib` se viável; se não, `pg_dump`/`pg_restore` somente em host loopback. Não embutir contagens observadas como constantes. Em qualquer diferença, deixar a base criada intacta e retornar erro para revisão.
- [ ] Implementar fingerprints antes/depois que cobrem todas as tabelas de dados/relacionamentos e sequências do schema e retornam apenas nomes, contagens e hashes.
- [ ] Executar `uv run --directory backend pytest tests/test_sandbox.py tests/test_sandbox_clone.py -q` e revisar que nenhum teste cria/exclui banco real.

### Task 4: proteção Django e confirmação de modo

**Arquivos:** modificar `backend/config/settings.py`, `backend/library/media.py` e `backend/library/api.py`; ampliar `backend/tests/test_media.py`, `backend/tests/test_readiness.py` e criar `backend/tests/test_sandbox_mode.py`.

- [ ] Testar que `SANDBOX_MODE=true` faz assinatura e verificação Cloudinary falharem antes de qualquer SDK/API, mesmo com credenciais válidas presentes.
- [ ] Testar que `GET /api/v1/health/ready` inclui `mode=sandbox` somente no sandbox e mantém o corpo atual nos outros ambientes.
- [ ] Testar bloqueio `--apply` e transação read-only no mesmo ambiente de settings sandbox; testar que `migrate` permanece gravável após guarda e em comando explicitamente autorizado.
- [ ] Implementar flag explícita e bloqueio de Cloudinary em todas as operações de upload/verificação. Não carregar configuração Cloudinary no ambiente sandbox.
- [ ] Acrescentar confirmação de modo no endpoint existente apenas para sandbox, inclusive HEAD de readiness se aplicável, sem mudar resposta normal.
- [ ] Executar `uv run --directory backend pytest tests/test_media.py tests/test_readiness.py tests/test_sandbox_mode.py -q`.

### Task 5: interface e portas dedicadas

**Arquivos:** modificar `frontend/vite.config.ts`, `frontend/src/api.ts`, `frontend/src/App.vue`, `frontend/src/app-version.d.ts`; criar/ampliar testes em `frontend/tests/api.test.ts` e novo `frontend/tests/sandbox-mode.test.ts`.

- [ ] Testar proxy sandbox com URL inválida/remota/porta incorreta e modo normal com alvo/porta existentes.
- [ ] Testar handshake quando backend confirma sandbox, quando não envia `mode`, endpoint falha e resposta aponta modo normal; confirmar que `/session` não é chamado nos casos negativos.
- [ ] Testar badge acessível no sandbox e ausente no build/execução normal.
- [ ] Implementar configuração sandbox `JULIB_MODE=sandbox`, API fixa `http://127.0.0.1:8001`, Vite em `127.0.0.1:5174` com `--strictPort`, validação do alvo do proxy e confirmação de ambiente antes de carregar sessão/catálogo. Mostrar bloqueio de isolamento legível se backend não confirmar sandbox.
- [ ] Preservar o proxy e o fluxo normal `5173` → `8000` sem requiring de modo.
- [ ] Executar `npm test --prefix frontend -- --run tests/api.test.ts tests/sandbox-mode.test.ts` e `npm run build --prefix frontend`.

### Task 6: configuração, Makefile e documentação de operação

**Arquivos:** modificar `.gitignore`, `Makefile`, `docs/operations.md`, `docs/backlog.md`; criar `.env.sandbox.example`. Criar `.env.sandbox` privadamente durante a validação, sem adicioná-lo ao Git.

- [ ] Testar por inspeção automatizada/`make -n` que alvos sandbox não carregam `.env`, limpam DSNs e variáveis Cloudinary herdadas, chamam guarda e usam portas 8001/5174.
- [ ] Implementar alvos `backend-sandbox`, `frontend-sandbox`, `migrate-sandbox`, `check-sandbox`, `enrich-sandbox`. O alvo de enriquecimento expõe somente variáveis explícitas para biblioteca/limite/atraso/host-delay/JSON; não aceita `ARGS`, não passa `--apply`, cria pasta privada e nomes não colidentes.
- [ ] Garantir `.env.sandbox` ignorado e `.env.sandbox.example` rastreável. Exemplo contém valores locais fictícios, sem segredo e sem Cloudinary/Supabase.
- [ ] Documentar configuração local, cópia do mínimo de credenciais necessário sem imprimi-las, clone/fallback, comparação, OAuth manual, início/parada, comandos, portas, relatórios, limites e nunca executar testes contra o clone.
- [ ] Acrescentar ao `docs/backlog.md` três tarefas independentes: atualizar Node LTS compatível, investigar/corrigir vulnerabilidades dev (Vitest/tinypool) e inventariar/remover futuramente bancos/volumes aprovados. Não corrigir nem limpar nesta tarefa.
- [ ] Validar `.env.sandbox.example` sem valores reais, Makefile com `make -n` e `git check-ignore .env.sandbox`; não imprimir conteúdo de `.env.sandbox`.

### Task 7: clone e verificação operacional

**Arquivos:** sem alterações adicionais previstas; usar comandos implementados e registrar somente evidências sanitizadas em `docs/operations.md`.

- [ ] Conferir se `julib_sandbox` não existe; contar dados/migrations da origem naquele momento e documentar divergência em relação ao baseline do design, se houver.
- [ ] Clonar para a base nova. Validar current_database, loopback, contagens dinâmicas, migrations, constraints, sequências, ACLs e checks sem tocar em outra base. Se houver diferença não explicada, interromper sem remover/corrigir a base.
- [ ] Criar `.env.sandbox` com modo `0600` e somente credenciais explicitamente necessárias. Confirmar, sem imprimir valores, que não há DSN remota nem variáveis Cloudinary/Supabase.
- [ ] Rodar `make check-sandbox`; iniciar `make backend-sandbox` e `make frontend-sandbox`; verificar readiness/mode, URLs/portas, bloqueio Cloudinary e estado sem autenticação.
- [ ] Se o catálogo exigir login, pedir que o usuário complete OAuth manualmente no browser; não automatizar consentimento/callback. Após isso, validar leitura do catálogo sem alterações.

### Task 8: prévia única, dados e relatórios

**Arquivos:** somente os dois relatórios privados fora do repositório; evidências sanitizadas em `docs/operations.md`.

- [ ] Capturar fingerprint do sandbox e selecionar IDs de até dez livros usando o seletor atual, ordem ascendente, em transação PostgreSQL read-only. Não imprimir IDs, ISBNs ou títulos nos logs de processo.
- [ ] Confirmar que o limitador está ativo e revisar parâmetros efetivos; executar uma única prévia, JSON como saída original, sem `--apply`. Interromper conforme limites aprovados. Não repetir consulta nem executar avaliação comparativa.
- [ ] Converter esse JSON para CSV offline. Confirmar permissões `0700`/`0600`, caminhos fora do repositório e schema/IDs consistentes entre relatórios.
- [ ] Comparar fingerprint pós-prévia com a referência; exigir igualdade de campos/relacionamentos/contagens/sequências. Não registrar conteúdo de relatório em logs.
- [ ] Preparar análise dos resultados: campos preservados/candidatos/ausentes/erros, fonte por campo, falhas/429/Retry-After, qualidade de edição/idioma/capa/assuntos e tempo. Marcar claramente resultados como amostra, não comparação de provedores.

### Task 9: verificação final independente

**Arquivos:** revisão read-only de toda a branch; sem commit/integrar.

- [ ] Executar verificações direcionadas e `make check-local` somente se o ambiente e banco de teste estiverem seguros, garantindo que o alvo não use dados sandbox para testes. Não rodar E2E sobre bancos existentes.
- [ ] Revisar diff e procurar caminhos de fuga: uso `.env`, DSN ambiente, host remoto, nome de banco errado, `--apply`, transação não read-only, Cloudinary, porta auto-incrementada, backend sem handshake e saída de dados privados.
- [ ] Fazer revisão independente final e resolver achados de isolamento antes de qualquer prévia real.
- [ ] Confirmar branch `codex/local-enrichment-sandbox`, arquivos não rastreados preservados, nenhum commit, branch não integrada, sem Supabase/produção/Cloudinary, sem exclusões, sem `--apply`; informar status e limitações.

## Handoff de execução

O usuário autorizou a implementação incremental nesta branch. O executor implementa as tarefas em ordem pelo método nativo da sessão; a revisão independente final é obrigatória. Nenhum passo autoriza `--apply`, commit, integração, release, deployment ou acesso remoto.
