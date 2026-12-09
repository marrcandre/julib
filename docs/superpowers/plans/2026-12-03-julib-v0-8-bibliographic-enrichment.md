# Julib v0.8.0 — Enriquecimento bibliográfico pela interface — Implementation Plan

> **Fluxo de implementação aprovado:** execução inline, TDD por tarefa e uma revisão independente ao fim de cada marco. Trabalhe na branch existente `codex/julib-v0-8-enrichment`, sem criar worktree, commit ou integração. Registre evidências/revisões no ledger local. Não faça commit, conforme restrição explícita do usuário.

> **Atualização 09/12/2026:** as restrições acima valeram para a etapa de implementação. O pedido de revisão final anexado nesta data autoriza explicitamente commits, PR, integração, tag/release e publicação em produção. Os gates de segurança, backup e revisão independente continuam obrigatórios; esta nota supersede o ponto de parada antigo.

**Goal:** entregar enriquecimento bibliográfico deliberado para livros existentes, individualmente ou em lotes de até dez, com prévia assinada, aplicação auditável, dados existentes protegidos, provedores controlados por host e capas por URL HTTPS validada.

**Architecture:** reutilizar `providers.enrich_book` e a prioridade fixa classificada por ISBN. Uma camada pequena de enriquecimento oferece catálogo, descoberta segura de edição, prévia assinada de 60 minutos e apply seletivo por livro. Controles PostgreSQL e recibos de apply fornecem limites compartilhados e idempotência sem persistir lotes/candidatos. O frontend coordena até dez livros, revisa campos individualmente/coletivamente e, após uma confirmação, aplica endpoints individuais em sequência. Capas usam URLs de provedor validadas e digest; nenhum upload Cloudinary é criado.

**Tech Stack:** Django 5.2, Python 3.13, PostgreSQL 17, `httpx`, Vue 3, TypeScript, Vite, Vitest, Playwright, PostgreSQL local e Make.

**Spec:** [2026-12-03-julib-v0-8-bibliographic-enrichment-design.md](../specs/2026-12-03-julib-v0-8-bibliographic-enrichment-design.md)

## Global Constraints

- Durante a implementação, não escrever em banco de produção nem acessar serviços remotos para validar o sandbox. A etapa de publicação autorizada em 09/12 pode migrar Supabase somente após backup válido, revisão do impacto e sequência documentada.
- Testes continuam isolados em PostgreSQL local descartável. Preservar a base local original `julib`, sandbox, outros bancos e volumes; nenhum teste ou migration de desenvolvimento pode alterá-los.
- Respeitar o isolamento de biblioteca, membership e autorização em cada endpoint; toda mutação revalida permissões e estado do livro sob `select_for_update`.
- Não sobrescrever dados existentes. A prévia não grava livro; a aplicação preenche apenas campos ainda elegíveis. Persistência, proveniência e recibo são atômicos e idempotentes.
- Limite de até dez livros por lote. Não criar endpoint/função de lote: cada preview/apply afeta exatamente um livro. A interface permite selecionar livros e campos, revisar candidatos individualmente/coletivamente, confirmar uma vez e enviar requests de apply individuais em sequência.
- Enriquecimento assíncrono não será implementado: consultas permanecem dentro do orçamento de função medido e terão deadline explícito. Se a inspeção confirmar que o fluxo não cabe no runtime disponível, parar e propor divisão antes de ampliar escopo.
- Limitador compartilhado por execução e independente por host: 1 segundo mínimo padrão, relógio monotônico, espera de `Retry-After` para 429, registro seguro no relatório e sem retentativas automáticas. Intervalo entre livros permanece como mecanismo separado. Não alterar comportamento de consultas normais da aplicação; limites globais de quota, bloqueio/429 e budget HTTP seguem o design para os fluxos compartilhados no mesmo ambiente.
- Google Books real no sandbox tem orçamento de zero chamadas nesta validação: a auditoria local não consegue confirmar restrições atuais nem quota/consumo compartilhados com produção. Bloquear Google antes do cache e HTTP mesmo se a chave estiver carregada; usar mocks em testes e manter os demais provedores disponíveis. Projeto exclusivo não é obrigatório futuramente. Não alterar chave, quota, faturamento ou configuração de produção.
- Nenhuma escrita Cloudinary no sandbox ou no fluxo de capas enriquecidas. Capas são URLs HTTPS de provedor validadas por host, bytes e digest e persistidas em `cover_url`; `cover_id`/upload manual continuam separados. No sandbox, `cloudinary_write_allowed` bloqueia qualquer escrita manual mesmo com credenciais presentes.
- Não alterar `DEPLOY_ENABLED` nem reativar workflows. Testes de browser usam apenas os serviços e bases de teste documentados. A publicação manual autorizada pode usar os projetos Vercel existentes após os gates.
- Não ler valores de `.env`/`.env.sandbox` para logs ou saída; não sobrescrever configuração privada. Não imprimir chaves, tokens, ISBNs ou dados pessoais em relatórios públicos.
- Preservar `ops/provision_backup_role.psql` e demais arquivos não rastreados que não pertençam à implementação. A proibição anterior de commits/PR/release/deploy foi supersedida pelo pedido de 09/12; não alterar a automação do GitHub Actions.

## Review Focus

1. **Edição sem ISBN, ID adulterado ou mudança concorrente de identidade:** testes provam que IDs `work` não podem ser usados como edição, `edition_ref` relido e assinado não substitui a identidade revalidada, ISBN candidato nunca é salvo e qualquer divergência independente exige nova prévia.
2. **Bypass de limites por cache, endpoint ou múltiplas bibliotecas:** relógio fake e store compartilhado provam limites global por usuário, por biblioteca e por host, budget por requisição HTTP, 429/`Retry-After` sem chamada imediata, pausa/circuit compartilhados no mesmo banco e pacing de 1 s exclusivo do fluxo de enriquecimento.
3. **Reuso/replay de token, remoção manual e apply parcial:** testes provam expiração original, hash do candidato e do valor persistido, preservação de alterações manuais, idempotência e rejeição de token após mudança incompatível de identidade/permissão.
4. **Corrida da capa manual e URL mutável:** testes provam tipo de imagem e digest consistentes entre preview/apply, falha parcial se URL mudar, proteção de `cover_url`/`cover_id` preenchidos, lock contra attach manual concorrente e nenhuma chamada Cloudinary.
5. **RLS, credenciais/provedores e isolamento ambiental:** em banco descartável, owner/runtime `julib_app` confirma grants das tabelas novas; `anon`, `authenticated` e `PUBLIC` não têm acesso; sandbox bloqueia Cloudinary com credenciais presentes, não conecta a banco remoto e suprime Google antes do cache/rede.

## Tarefas

### Task 1: preflight de runtime, dependências e integrações externas

**Arquivos:** `backend/vercel.json`, `backend/pyproject.toml`, `frontend/package.json`, `docs/operations.md`, `.env.sandbox` (somente leitura privada).

**Interfaces:** inventário do runtime, prazo de lookup, dependências, status de Google sem ler valores, adequação/quota verificáveis, estado Cloudinary e autenticação local. Auditoria já encontrou chave declarada, mas não tem como confirmar restrições, folga ou consumo compartilhado; para esta intervenção o orçamento real Google é 0. Não alterar configuração externa.

- [x] Inspecionar versões/runtime/limites declarados e estimar o pior caminho preview/apply com chamadas simuladas; sem requests reais nem writes remotos.
- [x] Registrar resultado da auditoria Google: valor não lido, `gcloud`/ADC ausentes e restrição/quota/consumo não comprováveis; manter chamadas Google reais bloqueadas no sandbox e deixar futuros checks sem segredo documentados.
- [x] Confirmar que capas atuais usam `cover_url` de provedor e que backups preservam URL/proveniência; adotar URL validada para v0.8 sem upload Cloudinary.
- [x] Antes de qualquer alteração, capturar baseline determinístico de busca normal com fixtures/transporte falso: latência lógica com relógio fake, quantidade e ordem das chamadas, campos/proveniência, cache, falhas parciais/429 e comportamento com control store indisponível. Guardar evidência local não sensível para comparação na Task 3.
- [x] Parar e reportar se runtime real não comportar o fluxo proposto; não introduzir filas ou dependências sem aprovação.

### Task 2: controles persistidos e migration segura

**Arquivos:** criar `backend/library/enrichment_controls.py`; modificar `backend/library/models.py`; criar migration `backend/library/migrations/0020_enrichment_controls_and_apply_receipts.py`; modificar `backend/library/management/commands/secure_database.py`; criar `backend/tests/test_enrichment_controls.py`; ampliar `backend/tests/test_database_security.py`.

**Interfaces:** modelos `EnrichmentControlState` e `EnrichmentApplyReceipt`; APIs internas para reserva idempotente de operação/HTTP, circuit/budget e receipt por nonce/hash. Não criar tabela/estado/receipt de capa.

Interfaces concretas: classe `EnrichmentControls` com reservas de operação e de request HTTP, registro de resposta/falha por host e store PostgreSQL transacional; recibo de apply grava apenas nonce, IDs, nomes de campos, hashes e estados. API exata deve ser compatível com modelagem existente e cobertura de testes, sem duplicar abstrações.

- [x] Escrever testes para constraints e índices das duas tabelas, concorrência/expiração de reservas, hash/estado por campo e retenção; confirmar as falhas esperadas.
- [x] Criar migration reversível aditiva para as tabelas novas. O modo opcional `secure_database --tables <nome,...>` aplica RLS/policy exclusiva `julib_app`, grants DML/sequence mínimos e revogações para `PUBLIC`, `anon` e `authenticated` somente às tabelas novas e suas sequências próprias, sem alterar defaults, grants de schema ou ACLs/policies existentes; sem a opção, preservar exatamente o comportamento atual do comando.
- [x] Se o store existente suprir com segurança os controles, omitir apenas `EnrichmentControlState`; `EnrichmentApplyReceipt` segue necessária.
- [x] Testar efetivamente com owner de migration e `SET ROLE julib_app` em banco descartável com roles locais equivalentes; conferir negação para `anon`/`authenticated`. Comparar ACLs, RLS, policies e defaults de todas as tabelas/seqs preexistentes antes/depois. Nunca conectar ao Supabase de produção.
- [x] Executar `uv run --directory backend pytest tests/test_enrichment_controls.py tests/test_database_security.py -q` antes da implementação e registrar falhas esperadas; repetir após implementar e exigir sucesso.
- [x] Implementar reservador atômico e cleanup limitado de estado/recibos expirados; preview falha fechado se o store de controle não estiver disponível, enquanto cadastros normais preservam fallback e não adicionam esperas artificiais.
- [x] Executar apenas migration e `secure_database --role julib_app --tables <tabelas-novas>` em DB descartável; não executar em `julib`, Supabase ou produção.

### Task 3: extensão do rate limiter existente e budget HTTP compartilhado

**Arquivos:** modificar `backend/library/rate_limit.py`, `backend/library/providers.py`, `backend/library/enrichment_controls.py`, `backend/library/cover_lookup.py` e `backend/library/management/commands/enrich_covers.py`; ampliar `backend/tests/test_provider_rate_limit.py` e `backend/tests/test_provider_metadata.py`; criar `backend/tests/test_cover_lookup.py` e `backend/tests/test_enrich_covers_command.py`.

**Interfaces:** reutilizar `HostRateLimiter` já presente em `rate_limit.py`; manter API sem estado persistido por execução para CLI/sandbox, acrescentar integração opcional com `EnrichmentControls` para budget/circuit, relógio monotônico e espera injetáveis. Pacing 1 s aplicado apenas a novos endpoints; budget/429 podem ser compartilhados com `/search` e `/search/enrich`, sem wait artificial nos cadastros.

Não introduzir segundo limitador. Manter compatibilidade de `HostRateLimiter(min_interval=1.0, max_retry_after=60.0, fallback_429_cooldown=30.0, clock=..., sleep=..., wall_clock=...)`; usar interface de controles injetável no `Lookup` para contadores/circuit entre instâncias.

- [x] Criar testes determinísticos para espaçamento por host, hosts independentes, várias consultas por livro/execução, retry-after delta e HTTP-date, relógio monotônico, 429 repetido, falhas consecutivas, cache hit, esgotamento de budget e store indisponível; garantir nenhuma chamada de rede real.
- [x] Implementar o componente desacoplado do Makefile e do sandbox; controlar espera por host e honrar janela do servidor sem diminuir prazo existente.
- [x] Integrar budget antes de cada HTTP efetivo de `Lookup._request`, incluindo redirects e GET de imagem, após cache miss. Contabilizar `/search`, `/search/enrich`, discovery, preview e command no mesmo banco/ambiente; pacing só nas rotas novas.
- [x] Bloquear Google em `providers.Lookup` antes do cache e transporte para respostas JSON e imagens, e no caminho direto `cover_lookup.py`; bloquear `enrich_covers` em `SANDBOX_MODE`, pois a CLI escreve livros diretamente. Adicionar testes que falham com chave configurada e demonstram zero consultas.
- [x] Em 429, registrar host/status/Retry-After saneado e bloquear chamadas futuras imediatas; não repetir automaticamente a request. Preservar intervalo entre livros como mecanismo separado.
- [x] Confirmar por teste/instrumentação que `/search` e `/search/enrich` não ganham sleeps ou consultas adicionais sem necessidade; compartilhar quota/429 e fallback, preservando ordem, cache, cobertura de campos e falhas parciais. Provar supressão Google sandbox antes do cache/request.
- [x] Comparar o baseline da Task 1: sem sleeps artificiais em buscas normais, mesmos valores/campos/proveniência de fixtures sintéticas, ordem/cache e chamadas equivalentes; variações devem ser explicadas apenas por circuit/budget/429 ou store indisponível fail-closed no novo fluxo.
- [x] Executar `uv run --directory backend pytest tests/test_provider_rate_limit.py tests/test_provider_metadata.py tests/test_cover_lookup.py tests/test_enrich_covers_command.py -q` antes e depois da integração; testes usam relógio/espera simulados e transporte falso.

### Task 4: serviço de enrichment, identidade de edição e candidatos

**Arquivos:** criar `backend/library/enrichment.py`; modificar `backend/library/providers.py` e `backend/library/management/commands/enrich_books.py`; ampliar `backend/tests/test_provider_metadata.py`, `backend/tests/test_book_metadata_enrichment.py` e criar `backend/tests/test_enrichment_service.py`.

**Interfaces:** `EnrichmentService.eligibility(book: Book, fields: Sequence[AllowedField]) -> EligibilityResult`; `preview(book: BookSnapshot, fields: Sequence[AllowedField], *, lookup: providers.Lookup, edition_ref: str | None = None) -> PreviewResult`; `discover_editions(book: Book, *, lookup: providers.Lookup) -> list[EditionCandidate]`. Reusar `providers.enrich_book`/`Lookup`; discovery refetch e assinatura ficam ligados à edição/book no serviço. Para livro sem ISBN, o ISBN válido da edição escolhida pode ser passado como contexto efêmero de busca; remover esse valor do resultado antes de assinar/aplicar. Não persistir ISBN do candidato nem criar classes/provider wrappers duplicados.

- [x] Testar prioridade brasileira/internacional/desconhecida, fallback por campo, ISBN e busca sem ISBN, seletor de campos/normalização e condições sem resultado.
- [x] Testar `edition_ref`: assinatura/expiração, apenas `record_type=edition`, ID ainda existente no provedor, identidade relida, rejeição de book/work ID, ISBN candidato não persistido e fallback exato permitido apenas pelo design.
- [x] Reutilizar a função/normalizadores existentes de `providers.py`; fazer o comando administrativo consumir a mesma lógica sem mudar saída/semântica e manter `--apply` bloqueado no sandbox.
- [x] Adicionar proveniência por campo; classificar campos vazios/placeholders elegíveis e preservar campos preenchidos, pessoais, administrativos e localização.
- [x] Executar `uv run --directory backend pytest tests/test_enrichment_service.py tests/test_provider_metadata.py -q` antes e depois da implementação; todas as chamadas HTTP usam stubs/fakes.

### Task 5: endpoints individuais, token e apply auditável

**Arquivos:** modificar `backend/library/api.py`, `backend/library/schemas.py`, `backend/library/enrichment.py`, `backend/library/models.py`; criar `backend/tests/test_api_book_enrichment.py`; ampliar `backend/tests/test_api_enrichment.py`. Rotas são registradas pelo objeto Ninja existente em `api.py`; não criar `urls.py` nem módulo de rota redundante.

**Interfaces:** `GET /api/v1/books/enrichment/catalog`; `POST /api/v1/books/{id}/enrichment/editions`; `POST /api/v1/books/{id}/enrichment/preview`; `POST /api/v1/books/{id}/enrichment/apply`. Apply sempre recebe um único livro e token individual. Prévia assina snapshot/nonce/identidade/candidatos com TTL 60 min; token máximo 128 KiB, não comprimido. No catálogo de até dez livros o browser acumula tokens por livro e aplica cada um separadamente após a confirmação coletiva da Task 8.

Tipos de request/response: `CatalogQuery(q: str, missing: str, page: int, page_size: int)` → itens/facetas/contagens paginadas; `EditionDiscoveryRequest()` → `EditionCandidate[]` com `edition_ref` TTL 15 min; `EnrichmentPreviewRequest(fields: list[AllowedField], edition_ref: str | None)` → `EnrichmentPreviewResponse(preview_token, expires_at, per_field, cover_status, provider_limits, usage_summary)`; `EnrichmentApplyRequest(preview_token: str, selected_fields: list[AllowedField])` → `EnrichmentApplyResponse(applied, preserved, conflicts, cover_status, provider_limits, usage_summary, book)`. Limites de campos, tamanhos e enums vêm do design. Erros/429 mantêm `Retry-After` na resposta HTTP.

- [x] Testar autenticação, membership, isolamento de biblioteca, filtros incompletos, rate limit, deadline, erro de provedor, validade/assinatura e payloads excessivos. Catálogo/edições/preview são leitura externa sem escrita no livro.
- [x] Testar preview repetida e cache sem quebrar budget da operação nem burlar os limites; requests de edição sem ISBN não aceitam livremente identificadores/queries substitutos.
- [x] Implementar o catálogo paginado e filtros por campo incompleto/placeholder; retornar contagens/facetas necessárias à seleção de lote até dez.
- [x] Implementar prévia assinada de uma edição/candidato por livro, com valor atual, candidato, fonte, motivo/estado, conflitos e observações; não persistir livro.
- [x] Implementar apply dentro de transação curta e `select_for_update`: revalidar biblioteca/livro/permissão/identidade/TTL/campo; salvar somente campos vazios elegíveis, proveniência e hashes em um commit; repetir com mesmo token é idempotente. Valores preenchidos ou removidos manualmente não são restaurados.
- [x] Testar apply textual, identidade/recibos, 429/`Retry-After`, headers e `usage_summary`; manter store indisponível fail-closed. Gerar `frontend/src/generated/schema.d.ts` com `make schema` depois dos contratos; o frontend da Task 7 depende desses tipos gerados.
- [x] Executar `uv run --directory backend pytest tests/test_api_book_enrichment.py tests/test_api_enrichment.py -q` antes e depois; provedores são falsos, sem Cloudinary/storage externo. Testes de capa pertencem à Task 6, após `image_candidate` existir.

### Task 6: validação de capa por URL e concorrência manual

**Arquivos:** modificar `backend/library/providers.py`, `backend/library/enrichment.py`, `backend/library/api.py`; ampliar `backend/tests/test_cover_enrichment.py`, `backend/tests/test_provider_rate_limit.py`, `backend/tests/test_media.py`.

**Interfaces:** `Lookup.image_candidate(url: str, *, bypass_cache: bool = True) -> ValidatedImage | None` retorna somente URL HTTPS allowlisted, tipo validado por assinatura dos bytes, tamanho e SHA-256; apply exige o mesmo digest da prévia. O serviço grava a URL existente em `Book.cover_url` e nunca modifica `cover_id`. Upload manual existente mantém seu adapter Cloudinary.

- [x] Criar testes RED para allowlist/HTTPS/porta/userinfo, redirect por salto, deadline/streaming, bytes JPEG/PNG/WebP, 5 MiB, URL inválida e conteúdo/digest diferente no apply.
- [x] Provar que candidate preview e apply fazem fetch HTTP de imagem sem cache; cada redirect tem novo host validado e cada GET consome budget/limiter correto.
- [x] Limitar redirects a três saltos; validar cada URL por HTTPS/allowlist/porta/userinfo, rejeitar explicitamente `res.cloudinary.com`, URL acima de 1000 caracteres ou query com credenciais, e contar cada GET (inclusive redirect) no budget, limiter e deadline.
- [x] Aplicar URL apenas se `cover_url` e `cover_id` seguem vazios; um upload manual concorrente prevalece. Corrigir `POST /books/{pk}/cover` para `select_for_update` após `media.verify_upload` fora da transação, sem expor Cloudinary no sandbox.
- [x] Implementar a validação de bytes/digest no fluxo novo sem mudar o contrato existente `Lookup.image()` de novos cadastros; usar URL validada e proveniência no apply, sem upload, namespace, cover receipt ou reconciliador.
- [x] Testar e demonstrar ausência de requests de escrita Cloudinary na preview/apply/retry de URL de capa e bloqueio Cloudinary no sandbox mesmo com credenciais.
- [x] Executar `uv run --directory backend pytest tests/test_cover_enrichment.py tests/test_provider_rate_limit.py tests/test_media.py -q` antes e depois; transportes de teste são falsos.

### Task 7: interface individual, comparação e fontes

**Arquivos:** modificar `frontend/src/api.ts`, `frontend/src/pages/BookDetails.vue`, `frontend/src/App.vue`, componentes de confirmação; criar `frontend/src/components/BookEnrichmentPreview.vue` e testes em `frontend/tests/book-enrichment.test.ts`.

**Interfaces:** ação “Enriquecer dados” somente para usuário autorizado; tela/modal de prévia por campo com atual/candidato/fonte/justificativa; descoberta e seleção de edição também para livro sem ISBN; confirmação explícita; sucesso parcial distinguindo metadados aplicados e capa falha; ação “Tentar novamente a capa”. `ApiError` preserva `Retry-After` tipado para a UI.

- [x] Escrever testes de loading/erro/cancelamento, campo sem candidato, fontes por atributo, preservar valores existentes, confirmar apply, sucesso parcial e retry capa sem requests de busca duplicados.
- [x] Testar descoberta/seleção da edição para livro sem ISBN, ID candidato adulterado/expirado, sem resultados e retenção do progresso; testar que `ApiError` mantém `Retry-After` sem corpo/cabeçalhos sensíveis.
- [x] Implementar cliente tipado e fluxo sequencial de endpoints, cancelável durante consulta; prevenir clique repetido e atualizar a tela com resposta do servidor.
- [x] Manter a tela utilizável em dispositivos móveis e teclado/leitor de tela; mensagens de ambiente e campos sem correspondência não prometerem escrita.
- [x] Executar `npm test --prefix frontend -- --run tests/book-enrichment.test.ts` e `npm run build --prefix frontend` antes/depois conforme o ciclo TDD.

### Task 8: fluxo de lote até dez livros

**Arquivos:** criar `frontend/src/pages/EnrichBooks.vue`; modificar `frontend/src/main.ts`, `frontend/src/App.vue`, roteamento e navegação; criar `frontend/src/components/EnrichmentBatchProgress.vue`; criar `frontend/tests/enrich-books-page.test.ts`.

**Interfaces:** página dedicada; seleção/filtros; processamento sequencial; revisão individual/coletiva de livros e campos; uma confirmação coletiva; apply client-side sequencial com uma request por livro; progresso; próximo lote de incompletos; retries seletivos e capa-only.

- [x] Testar limite de dez, seleção individual de livros/campos, seleção coletiva de candidatos válidos, uma única confirmação, cancelamento entre applies, token expirado, retry seletivo e atualização da lista.
- [x] Testar fluxo sem ISBN por livro (descoberta, seleção assinada, no-results, expiração), candidatos escolhidos por livro, preservação do progresso nos demais livros e que o retry de capa não repete busca.
- [x] Implementar como cliente que acumula tokens/seleções individuais, exibe uma revisão coletiva e uma confirmação única; após confirmar, envia uma request por livro em sequência. Não criar request de lote no backend e não aplicar automaticamente candidates sem seleção.
- [x] Exibir fontes/campos por livro, 429/Retry-After e interrupção de host; não iniciar novamente chamada limitada antes do prazo. Cancelamento para novas requests preserva resultados já confirmados.
- [x] Confirmar acessibilidade, responsividade, isolamento do estado do livro e nenhum dado de outro library visível.
- [x] Executar `npm test --prefix frontend -- --run tests/enrich-books-page.test.ts` e `npm run build --prefix frontend`.

### Task 9: schema de API e testes browser

**Arquivos:** usar `make schema` para atualizar `frontend/src/generated/schema.d.ts` (OpenAPI em `.superpowers/openapi.json`, ignorado); criar `frontend/e2e/book-enrichment.spec.ts`; ampliar `frontend/e2e/api-enrichment.spec.ts` e `frontend/e2e/book-details.spec.ts`.

**Interfaces:** contratos definidos em `backend/library/schemas.py` e rotas no `backend/library/api.py`; tipos frontend gerados com o alvo existente `make schema`; browser automatizado usa DB descartável, APIs externas em fixtures e nenhum storage remoto.

- [x] Testar isolamento da sessão/cookie sandbox, badge inequivocamente sandbox, catálogo autorizado, preview por livro, recusa de campos alterados e sucesso parcial sem serviço externo.
- [x] Gerar schema/types e confirmar diff limitado aos novos contratos, sem editar tipos manualmente se o projeto os gera.
- [x] Não rodar Playwright contra `julib`, `julib_sandbox` ou qualquer banco persistente com dados reais. Usar API fixtures/stubs e Vite em porta de teste dedicada; confirmar por URL/porta que o browser não está conectado a serviços já ativos.
- [x] Se for indispensável E2E com API real, exigir banco PostgreSQL local descartável com nome novo e único; abortar se já existir, nunca reutilizar nem excluir um banco. Configurar servidor explicitamente e isolado, sem chamar `scripts/e2e.sh` contra DB existente. (API real não foi necessária.)
- [x] Executar Playwright apenas depois de iniciar explicitamente os serviços de teste/fixtures na origem dedicada e definir `E2E_BASE_URL`; não depender de servidor padrão 5173/8000.

### Task 10: documentação de versão e operação

**Arquivos:** modificar `docs/backlog.md`, `docs/operations.md`, README e guias de provedores/changelog somente onde o design identifica fatos desatualizados; não alterar documentação não relacionada.

- [x] Corrigir fases 1–4, distinção entre v0.7.0 publicada e integrada na main, PR #36, versões frontend/backend em produção como fatos históricos documentados, prioridade antiga vs nova e itens duplicados; manter estudo comparativo no backlog e preparar CHANGELOG/notas de release conforme o pedido de 09/12.
- [x] Documentar papéis/autorização, dados lidos/escritos, controles/429/Retry-After/deadline/relatórios/retention, prioridade fixa por ISBN, limites de quota Google e capa URL com dependência de disponibilidade do provedor.
- [x] Documentar configuração e validação local do sandbox sem conteúdo de segredo, passos de iniciar/parar serviços, confirmação visual e uso somente de base `julib_sandbox`.
- [x] Declarar limites: zero consultas Google na validação atual sem prova da quota; capas externas não são espelhadas; nenhuma escrita Cloudinary no sandbox; `enrich_books --apply` segue bloqueado.

### Task 11: validação no sandbox local e revisão de dados

**Arquivos:** `.env.sandbox` (somente leitura; não imprimir valores); snapshots e relatórios privados fora do repo; sem alterar arquivos locais não relacionados.

- [x] Antes de qualquer migration, validar host loopback, `current_database() = julib_sandbox`, modo sandbox, snapshots/backups de referência e estado das tabelas/roles. Executar migration em DB descartável e depois `julib_sandbox`; comparar integridade e ACL. Abort em qualquer divergência.
- [x] Executar testes, `make check-sandbox`, `make guard-sandbox`; provar Cloudinary negado com/sem credenciais e Google suprimido antes do cache/rede. Não tocar banco principal.
- [x] Iniciar backend/frontend sandbox nas portas dedicadas e confirmar readiness, badge, autenticação local e acesso ao catálogo/cópias de livros. Manter autenticação manual; não expor sessão/cookies.
- [x] Criar snapshot/fingerprint antes e relatório privado; usar UI para prévias reais de até dez livros, Google zero requests e demais provedores permitidos de modo sequencial. Comparar livros após preview e provar nenhuma alteração bibliográfica antes do apply.
- [x] Rever candidatos e registrar antes/candidato/fonte/campos em relatório privado `0600`; escolher explicitamente apenas valores seguros com edição/ISBN compatível e campos ainda vazios. Fazer uma confirmação coletiva única na interface e aplicar até dez livros via requests individuais sequenciais.
- [x] Exportar relatório JSON e CSV da mesma execução sem repetir consultas; diretório privado `0700`, arquivos `0600`, fora do repo. Limitação: a UI não persiste a prévia completa após sair da página; o relatório registra resultados/seleções e campos aplicados, e anota os detalhes indisponíveis.
- [x] Recuperar contagem efetiva por provider/host a partir do estado vazio imediatamente anterior ao run; total da execução: 12 requests BrasilAPI e 4 Open Library; Google zero. A UI devolveu `usage_summary`, mas o backend não persistiu os valores individuais por operação/nonce nem histórico HTTP/429; a limitação está no relatório privado e no ledger, sem inferência de 429.
- [x] Confirmar campo a campo somente as alterações selecionadas, integridade dos dados pessoais/administrativos/tags/cópias/loans e controls separados; comprovar `julib` original inalterado.
- [x] Conferir visualmente sem salvar dados privados da sessão; deixar aplicação disponível somente em sandbox e livros incompletos para avaliação manual. Parar antes de integração/publish; o apply sandbox já estava autorizado.

### Task 12: verificação final e ponto de parada

**Arquivos:** revisão read-only do diff e relatórios de validação; sem commits ou integração.

- [x] Executar `make check-local`, `make e2e-local`, `make guard-sandbox` e `make check-sandbox`. Pytest usou o banco isolado `test_julib`; o E2E usou a base dedicada `julib_e2e`; nenhum teste usou a base original `julib` ou a produção. O fingerprint agregado de `julib` antes/depois coincidiu.
- [x] Revisar rotas de fuga para host/DB não local, banco `julib`, env de produção, Google com orçamento zero, Supabase, `--apply`, Cloudinary, URL de capa não validada, logs/tokens e limites por host; corrigir achados da revisão independente via testes RED→GREEN.
- [x] Revisão independente read-only inicial encontrou um problema importante de encaminhamento de `Retry-After` fracionário/suprimido. O código e dois testes de regressão foram atualizados; uma segunda revisão independente confirmou a correção sem outros achados.
- [x] Preservar a branch de trabalho, os serviços sandbox existentes e arquivos operacionais locais; `julib` não foi alterado e `enrich_books --apply` não foi executado nesta sessão.
- [x] Apresentar registro de validação e atualizar documentação. A autorização de integração/publicação agora está explícita no pedido de 09/12; backup, integração, deployment e release ainda dependem dos gates operacionais.

## Handoff de execução

Plano revisado e aprovado para implementação. A etapa de avaliação manual no sandbox foi concluída pelo responsável do projeto. O pedido de 09/12 autoriza agora seguir com integração e publicação manual, sujeito à revisão independente, backup validado e gates documentados. Permanecem proibidas alterações aos dados de produção para fins de teste, enriquecimento em massa, escrita Cloudinary pelo fluxo de enriquecimento, uso de `enrich_books --apply` em sandbox e reativação automática de Actions.

### Marcos de execução

1. Tasks 1–3: baseline, controles e limites compartilhados; checkpoint interno inclui revisão independente dos testes e confirmação de nenhum atraso artificial em busca normal.
2. Tasks 4–6: serviço, endpoints e aplicação segura de URL de capa; checkpoint inclui revisão independente de identidade, replay, RLS e falha parcial.
3. Tasks 7–9: fluxo individual/lote, contratos gerados e validação browser isolada; checkpoint inclui revisão independente de autorização e progresso parcial.
4. Tasks 10–12: documentação, validação persistente somente no sandbox aprovado e revisão final; parar para avaliação manual, sem integração/publicação.

As tarefas de implementação foram concluídas e verificadas localmente. A revisão final independente e o `Retry-After` fix estão registrados acima. `DEPLOY_ENABLED` e os estados pausados dos workflows devem permanecer inalterados durante a publicação manual.
