# Julib v0.9.0 — Cadastro bibliográfico assistido — Implementation Plan

> **Execução aprovada:** branch dedicada, T1–T6 sequenciais, TDD e revisão técnica independente ao fim de cada tarefa. Não criar worktree, não integrar em main e não publicar. T7 é homologação local pelo usuário; parar antes de T8.

**Goal:** permitir que usuários revisem metadados enriquecidos antes de cadastrar livros e recuperar com segurança uma operação de resultado incerto após recarga.

**Architecture:** reutilizar `GET /search`, `providers.enrich_book()`, controles atuais e `register_copy()`. Tipar o contrato de candidatos, manter estado de revisão por campo apenas no frontend, validar proveniência no backend e persistir uma outbox transitória em `sessionStorage` antes do POST, sem migration ou endpoint.

**Tech Stack:** Django 5.2, Django Ninja, Python 3.13, Vue 3, TypeScript, Vite, Vitest, Playwright, pytest e PostgreSQL local descartável.

**Spec:** [Diagnóstico e evidências do cadastro bibliográfico](https://chatgpt.com/space/page_7c3b9ead87c08191a14d58c9f8096e85)

## Restrições globais

- Preservar a ordem de provedores brasileira/internacional, fallback por campo, controles externos e validação dos candidatos.
- Manter câmera, pesquisa textual e busca por ISBN compatíveis.
- Não criar endpoint, migration, dependência, abstração ampla ou fluxo paralelo sem necessidade técnica comprovada.
- Não modificar importadores Goodreads/Libib, criar entidade Author, fazer auditoria ampla de performance nem comparar amplamente provedores nesta versão.
- Nunca usar banco de produção nos testes; não escrever em Supabase de produção nem enviar capas ao Cloudinary.
- Preservar dados manuais, isolamento de bibliotecas, tags pessoais e assuntos bibliográficos.
- Proteger arquivos locais não relacionados, incluindo `ops/provision_backup_role.psql`.
- Não fazer merge, tag final, release ou deployment. Aguardar homologação T7 antes de considerar T8.

## Review Focus

1. Uma resposta antiga, duplicada ou já abortada nunca altera o formulário ou dispara uma busca externa redundante.
2. Proveniência recebida no cadastro precisa corresponder a valores e URLs válidos; o frontend não é a autoridade de validação.
3. Alteração de ISBN que não muda a identidade preserva dados; mudança efetiva remove fontes antigas, restaura baselines manuais e não persiste valores obsoletos.
4. Operação pendente sobrevive a reload sem retry automático e nunca é mostrada ou repetida sob outra conta/biblioteca.
5. Resposta perdida após commit, fingerprint conflitante, tombstone, storage corrompido/indisponível e recibo indisponível não causam duplicação ou perda silenciosa da pendência.

## Tarefas

### Task 1: T1 — Contrato de busca e ISBN

**Arquivos:** `backend/library/schemas.py`, `backend/library/api.py`, `backend/library/providers.py` se a intenção ISBN precisar de validação explícita, `frontend/src/isbn.ts`, tipos OpenAPI gerados, testes de schema/lookup/ISBN.

**Interfaces:** criar schema de candidato para a resposta-lista de `GET /search`, preservando formato e campos consumidos por câmera, ISBN e texto. Fornecer normalização/validação frontend ISBN-10/13 equivalente ao backend.

- [x] Escrever testes de contrato/lista e ISBN-10, ISBN-13, checksum inválido e ISBN explicitamente inválido que não cai em busca textual.
- [x] Ver cada teste falhar pela lacuna correspondente.
- [x] Implementar schemas/tipos e validação mínima compartilhada sem segunda chamada a `/search/enrich` após busca ISBN.
- [x] Executar testes direcionados, schema export/generation e build TypeScript.
- [x] Na revisão independente, evitar POST redundante de enriquecimento em resultados ISBN, descartar proveniência de capa acima do limite sem falhar a lista e alinhar normalização de whitespace/dígitos entre frontend e backend.
- [x] Verificar por E2E que candidatos textuais continuam usando exatamente uma chamada a `/search/enrich`.
- [x] Manter a intenção de enriquecimento associada aos candidatos da última busca bem-sucedida; cobrir as duas ordens de consulta quando a busca seguinte falha.
- [x] Usar e testar o mesmo conjunto explícito de separadores ISBN no frontend e backend.
- [x] Reusar a normalização ao classificar consultas GET com e sem prefixo, incluindo trim do prefixo, e rejeitar ISBN malformado antes de consultar provedores.
- Compatibility note: `/search/enrich` accepts `tag_ids` but its typed candidate response omits them; the current frontend retains personal tags while applying enrichment. Keep this contract distinction in mind for future API consumers.

### Task 2: T2 — Controle compartilhado de consultas

**Arquivos:** `frontend/src/api.ts`, `frontend/src/pages/Books.vue`, utilitário compartilhado apenas se reduzir duplicação concreta, testes frontend e E2E de busca/câmera.

**Interfaces:** controle de consulta com `AbortController` e geração monotônica/sessão de diálogo; `find()` recebe intenção explícita e sinaliza obsolescência. Cancelar em nova consulta, mudança de identidade, candidato selecionado, fechamento/reabertura, troca de biblioteca e desmontagem. Coalescer submissões idênticas em andamento, usando ISBN normalizado para reconhecer formatações e pares ISBN-10/13 equivalentes.

- [x] Testar resposta fora de ordem, abort, clique repetido, troca ISBN, novo scan, modal fechado/reaberto, seleção de candidato e desmontagem.
- [x] Implementar guard de geração/identidade mesmo que transporte ignore AbortSignal.
- [x] Confirmar que consulta idêntica em andamento é coalescida/bloqueada antes de atingir provedores; não adicionar cache/banco sem medição.
- [x] Executar testes direcionados de busca, câmera, API e build.
- [x] Revisão técnica independente aprova o ciclo compartilhado e os achados corrigidos.

### Task 3: T3 — Estado transitório por campo e proveniência

**Arquivos:** `frontend/src/pages/Books.vue`, tipos de cadastro, `backend/library/schemas.py`, `backend/library/services.py`, testes de proveniência/cadastro e testes de interface.

**Interfaces:** sidecar transitório por campo para origem, proveniência, identidade da consulta, baseline manual e sugestão pendente; um único valor atual no formulário. Backend rejeita chaves de proveniência desconhecidas e valida forma, valores e associação de URL/campo, permitindo apenas os campos externos compatíveis.

- [x] Escrever testes backend para proveniência incoerente, chave/shape desconhecido e proveniência válida.
- [x] Escrever testes frontend para campo vazio, valor manual, sugestão, aceitar/manter/desfazer e edição manual que remove fonte externa.
- [x] Deduplicar autores por trim/espaços/casefold conservando ordem e primeira grafia; não unir listas conflitantes nem tocar tags.
- [x] Executar pytest de proveniência/schema e Vitest do formulário.
- [x] Revisão técnica independente final aprovada em `5191a3e..a275dc8`, sem achados pendentes.

### Task 4: T4 — Busca e revisão no cadastro

**Arquivos:** `frontend/src/pages/Books.vue`, componente de sugestão somente se for reutilizado por mais de um fluxo, testes frontend e E2E.

**Interfaces:** ação “Buscar metadados” junto ao ISBN, apenas para ISBN válido; consulta explícita; preencher campos vazios; sugestões divergentes por campo com fonte e aceite/rejeição/undo; preview de capa validada sem upload.

- [x] Testar consulta bem-sucedida, parcial, vazia, falha/timeout/limite, edição de valores e consulta não automática em digitação/blur.
- [x] Testar que campos manuais não são sobrescritos e nenhuma consulta cria registros ou upload.
- [x] Implementar revisão inline mantendo cadastro manual utilizável se não houver resultado.
- [x] Verificar teclado, foco, leitores de tela, mensagens de status e layout móvel.
- [x] Executar Vitest, E2E direcionado e build; revisão independente final aprovada em `5fee3ce..753e6a6`, sem achados pendentes.

### Task 5: T5 — Identidade ISBN e recuperação idempotente

**Arquivos:** `frontend/src/pages/Books.vue`, `frontend/src/api.ts`, módulo utilitário focalizado de estado local se necessário, testes de cadastro/retry e E2E multi-biblioteca. Nenhuma migration ou rota nova no plano-base.

**Interfaces:** chave de `sessionStorage` versionada e delimitada por usuário/biblioteca; envelope contém só IDs de contexto, chave UUID e JSON exato de `RegistrationIn`. Persistir e validar antes do POST. Exibir pendência depois de reload, sem retry automático; ação explícita repete body e chave idênticos.

- [x] Testar sucesso, falha final sem gravação, 5xx, timeout, desconexão, commit com resposta perdida, reload durante request e recuperação posterior.
- [x] Testar fechar/reabrir formulário, ausência de retry automático, payload/chave idênticos, nenhum duplicado, bloqueio de edição/lookup e uso do restante do app.
- [x] Testar user/library/logout/switch, storage indisponível, versão inválida/corrupta, tombstone/fingerprint conflict/recibo indisponível.
- [x] Reconciliar ISBN equivalente, formatação, identidade diferente, ISBN vazio/inválido/incompleto, trocas sucessivas, busca/save e resposta antiga. Preservar edições manuais e capas manuais; descartar sugestões antigas.
- [x] Não limpar em resultado desconhecido ou genericamente por status <500. Conflito/tombstone/recibo suspeito impede chave nova e exige conferência do catálogo; storage indisponível impede o primeiro POST.
- [x] Executar testes backend/frontend e E2E isolado; provar nenhuma gravação/upload antes de confirmação. Revisão independente final aprovada de `4f62a94..84e8564`, sem achados pendentes.

### Task 6: T6 — Regressões, revisão e documentação

**Arquivos:** testes existentes de ISBN, câmera, enriquecimento, imports, proveniência, schema, idempotência e interface; `docs/backlog.md`, `docs/implementation-status.md`, `docs/operations.md`, changelog/notas de release apenas quando apropriado; atualizar brief/evidências vinculados.

- [x] Executar suíte backend completa, Vitest, build e Playwright local isolado; nunca reutilizar banco persistente com dados reais.
- [x] Fazer revisão independente, corrigir achados críticos/importantes com TDD e repetir verificações pertinentes.
- [x] Registrar medições apenas se a execução dos fluxos revelar duplicidade/custo; não ampliar auditoria de performance.
- [x] Atualizar documentação com arquitetura, limite de sessionStorage ao ciclo da aba, retry/recibo e lista de testes executados.
- [x] Parar para homologação local do usuário; T7/T8 não são executados nesta etapa.

## T7 — Homologação local — aprovada

- [x] Subir serviços locais isolados e fornecer os endereços de homologação.
- [x] Receber aprovação explícita do usuário em 22/12/2026.

## T8 — Preparação e integração da release — aprovada

- [x] Preparar e validar o candidato SemVer `0.9.0` nos metadados frontend/backend.
- [x] Integrar por squash o PR #38 à `main` no commit `e9607ef5ea7febaf514a876bae90fccd4bc6171e`.
- [x] Manter CI/Deploy pausados e `DEPLOY_ENABLED=false`; seguir publicação manual documentada.

## T9 — Publicação — concluída

- [x] Publicar backend e frontend Vercel e confirmar ambos `READY` no commit integrado.
- [x] Confirmar página, readiness direta e proxy do frontend com HTTP 200; nenhuma migration ou alteração de dados de produção.
- [x] Finalizar tag anotada e GitHub Release `v0.9.0` no mesmo commit implantado.
- [x] Registrar deployments, verificações e diferença ambiental dos testes Node 26 no status operacional.
