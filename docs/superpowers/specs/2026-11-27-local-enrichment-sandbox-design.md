# Sandbox local para enriquecimento bibliográfico

## Intenção

Manter uma cópia local e isolada do acervo de desenvolvimento para experimentar o enriquecimento bibliográfico e inspecionar os resultados pela interface. O fluxo deve impedir que os comandos sandbox apontem para bancos remotos ou para a base de desenvolvimento original, bloquear escritas Cloudinary e manter a prévia como único modo oferecido por `make enrich-sandbox`.

## Objetivos

- Clonar a base PostgreSQL local `julib` para uma nova base `julib_sandbox`, sem modificar nem reutilizar bancos ou volumes existentes.
- Criar configuração privada `.env.sandbox` e exemplo versionado `.env.sandbox.example`, sem carregar `.env` de produção.
- Rejeitar explicitamente hosts que não sejam loopback e bancos cujo nome não seja exatamente `julib_sandbox` antes de iniciar, migrar, verificar ou enriquecer; validar também o nome retornado por `current_database()`.
- Isolar autenticação Google e a chave de consulta Google Books no ambiente sandbox; não carregar credenciais Supabase ou Cloudinary.
- Bloquear de forma explícita emissão e verificação de uploads Cloudinary em modo sandbox, mesmo se credenciais Cloudinary forem definidas acidentalmente.
- Disponibilizar `backend-sandbox`, `frontend-sandbox`, `migrate-sandbox`, `check-sandbox` e `enrich-sandbox` em portas dedicadas. `enrich-sandbox` não aceitará nem encaminhará `--apply`, e `enrich_books` rejeitará `--apply` sempre que `SANDBOX_MODE` estiver ativo.
- Exibir “AMBIENTE SANDBOX” no cabeçalho somente quando o modo sandbox for ativado explicitamente.
- O frontend sandbox deve validar, antes de carregar a sessão ou o catálogo, a URL de API loopback configurada e a confirmação explícita de modo sandbox informada pelo backend.
- Executar, após aprovação deste design, uma prévia real limitada a dez livros elegíveis da biblioteca clonada, com JSON privado e CSV derivado offline do mesmo JSON.
- Relatar candidatos por campo/provedor, estados de preenchimento, falhas e limitações, sem fazer uma avaliação comparativa definitiva de provedores.

## Não objetivos e restrições

- Não acessar ou migrar Supabase, produção ou qualquer banco remoto.
- Não baixar nem restaurar o backup remoto nesta etapa; a origem escolhida é a base local `julib`.
- Não executar enriquecimento com gravação, inclusive por argumento variável ou fallback oculto.
- Não alterar ou excluir dados da origem, outros bancos, containers, volumes ou arquivos privados existentes.
- Não executar upload, assinatura ou verificação remota de mídia Cloudinary a partir do sandbox.
- Não automatizar login/consentimento Google, publicar, criar release, integrar a branch ou reativar Actions.
- Não corrigir dependências, executar `npm audit fix`, nem adicionar filas, paralelismo, cache distribuído ou retentativas automáticas.
- Preservar em `main` e em produção o comportamento atual das consultas de provedores. O limitador só será ativado pelo fluxo `enrich-sandbox`.

## Abordagens consideradas e escolhidas

### Clonagem PostgreSQL

1. **`CREATE DATABASE julib_sandbox TEMPLATE julib` (escolhida):** cópia no mesmo cluster PostgreSQL 17.11. Evita arquivos intermediários e replica tabelas, dados, índices, constraints e sequências diretamente. A criação deve falhar se `julib_sandbox` já existir; não usar `DROP`, `--clean` ou substituição.
2. **Dump/restore local, somente como fallback:** `pg_dump` da base `julib` e `pg_restore` para uma base nova e vazia `julib_sandbox`, ambos no container local. Usar somente se conexões ativas impedirem o template ou houver incompatibilidade técnica demonstrada. Não copiar o dump ao repositório.

Em ambos os caminhos, uma verificação deve comparar as migrations, contagens das tabelas de domínio, constraints e estado de validação, sequências, ACLs e integridade entre origem e clone. As diferenças aceitáveis de identidade da base (OID/owner) serão documentadas. Qualquer divergência encerra o preparo sem remover a base criada; a decisão de reparo fica para revisão.

### Isolamento de configuração e execução

1. **Alvos Make com `.env.sandbox` dedicado e guarda de runtime (escolhida):** carregar somente o arquivo sandbox, remover variáveis herdadas capazes de redirecionar conexão/integrações e executar uma guarda compartilhada antes dos comandos. A guarda exige `DEBUG=true`, modo sandbox explícito, backend PostgreSQL, `NAME=julib_sandbox` e host loopback. `.env.sandbox` fica ignorado; `.env.sandbox.example` será exceção explícita ao padrão de ignore de `.env.*`.
2. **Continuar usando `.env.local` e validar somente o hostname:** rejeitada porque compartilha valores com desenvolvimento e não distingue `julib` de `julib_sandbox` com a mesma clareza.
3. **Usar uma base remota ou Supabase como sandbox:** rejeitada pelas restrições e pelo requisito de cópia estritamente local.

`migrate-sandbox`, `check-sandbox`, `backend-sandbox` e `enrich-sandbox` executam a mesma guarda. A verificação deve testar a conexão atual e confirmar `current_database()` no servidor, não confiar somente no texto da URL. `check-sandbox` executará os checks do Django e verificações de migrations/schema, sem iniciar pytest, E2E ou qualquer suíte contra os dados clonados.

`.env.sandbox.example` documentará apenas chaves necessárias: DSNs loopback de `julib_sandbox`, `DEBUG`, flag sandbox, segredo local gerado, allowlist/admin necessários ao login, credenciais OAuth Google e `GOOGLE_BOOKS_API_KEY`. A configuração real será criada com permissões privadas, preenchida sem imprimir valores e sem copiar variáveis Supabase ou Cloudinary. A interface pode continuar exibindo capas remotas já registradas, mas não poderá assinar nem confirmar novos uploads.

### Limitador de provedores

1. **Limitador reutilizável por host, compartilhado dentro do processo `enrich-sandbox` (escolhido):** componente independente do Makefile, com intervalo mínimo padrão de 1 segundo, estado por host e relógio monotônico. O comando cria um limitador por execução e o injeta em cada `Lookup` usado pelos livros selecionados. O limitador não é instalado nos caminhos de busca usados pela API.
2. **Limitador global de todas as consultas:** rejeitado porque alteraria latência e comportamento das buscas interativas/produção fora do escopo.
3. **Aumentar somente `--delay` entre livros:** insuficiente. Uma consulta Open Library pode fazer chamadas consecutivas `data`, `details` e dados de obra dentro de um mesmo livro; o atraso entre livros não espaça essas requisições.

O tempo mínimo entre chamadas é configurável por `--host-delay`, com default de 1 segundo no alvo sandbox. O alvo também conserva `--delay` (default existente de 1,1 segundo) entre livros; o primeiro regula chamadas ao mesmo host e o segundo espaça o início do processamento dos livros. Intervalos inferiores a 1 segundo devem ser rejeitados. Hosts distintos não se bloqueiam. A mesma instância do limitador abrange cada requisição HTTP do fluxo de enriquecimento, incluindo `Lookup.json`, consultas de obra complementares e `Lookup.image`/validações de imagens.

Em HTTP 429, o limitador identifica o host, registra a ocorrência e interpreta `Retry-After` em segundos ou como data HTTP, convertendo a espera para deadline monotônico. O máximo de espera é 60 segundos. Se o provedor solicitar mais de 60 segundos, encerrar a prévia controladamente com relatório parcial; nunca antecipar uma chamada encurtando o prazo solicitado. Nenhuma chamada subsequente ao mesmo host pode ocorrer antes do prazo respeitado. Não haverá repetição automática da chamada que recebeu 429. A segunda limitação do mesmo host na mesma execução é considerada persistente e encerra novos trabalhos do comando, preservando e finalizando o relatório parcial. Três falhas consecutivas de transporte/HTTP por host interrompem a prévia; 404 e ausência normal de resultado não contam como falha. O relatório registra host, quantidade de 429, `Retry-After` observado, consultas suprimidas e falhas; não inclui headers de autenticação.

O componente aceitará relógio monotônico e função de espera injetáveis. A interpretação de `Retry-After` em formato de data pode usar relógio de parede somente para converter a data absoluta em duração; todos os deadlines e comparações subsequentes permanecem monotônicos.

### Interface e relatório

O modo sandbox será explicitado pelo ambiente de execução. O cabeçalho exibirá um badge visual contrastante e discreto “AMBIENTE SANDBOX”, com texto acessível. `backend-sandbox` usará `127.0.0.1:8001`; `frontend-sandbox` usará `127.0.0.1:5174` e proxy para `http://127.0.0.1:8001`. O proxy valida esquema HTTP, host loopback e porta esperada na inicialização. O endpoint existente `/api/v1/health/ready` inclui um identificador de ambiente somente quando `SANDBOX_MODE=true`, preservando o corpo normal de produção. O frontend sandbox chama readiness antes de `/session`; se a URL não for a configurada ou o backend não confirmar sandbox, apresenta erro de isolamento e não carrega sessão/catálogo. O frontend normal não exige esse campo nem altera seu fluxo. Testes provam o modo normal e o sandbox com backend incompatível.

`enrich-sandbox` fornece parâmetros explícitos para ID da biblioteca, limite, atraso entre livros, intervalo mínimo por host e destino do relatório. O formato original será JSON. O comando chama `enrich_books` sem `--apply`; o alvo não terá argumento livre de encaminhamento que possa introduzi-lo, e o próprio comando recusará `--apply` em modo sandbox. O JSON original e o CSV convertido serão armazenados fora do repositório, em diretório de usuário com permissão `0700` e arquivos `0600`. Nomes padrão serão únicos, sem sobrescrever relatórios anteriores. O conversor CSV lerá o JSON local e não consultará provedores; terá uma linha por livro e campo bibliográfico.

O JSON é a fonte original, versionada com `report_schema_version`. Inclui UUID da execução, data/hora/duração, commit e versão do Julib, parâmetros efetivos, prioridades dos provedores, IDs selecionados e processados, estado final/motivo de interrupção, eventos de limite e detalhes por livro/campo. Os detalhes registram valor existente, candidato, provedor selecionado e motivo de rejeição, quando disponíveis. O resumo por campo distingue existentes preservados, candidatos que seriam preenchidos, não encontrados e erros, além de contagem por provedor. O agregado por provedor contará chamadas, correspondências, ausência de resultado, ISBN divergente, falhas e limites. Os detalhes preservam ISBN, título e dados bibliográficos; por isso relatórios são privados. A saída do terminal durante a prévia será reduzida a totais, caminho dos artefatos e tempo, evitando despejar registros bibliográficos completos nos logs do processo.

## Validação e execução prevista

1. Capturar a referência real da base `julib` imediatamente antes da clonagem; não codificar os totais históricos no validador. Caso os totais de referência sejam diferentes dos descritos neste documento, investigar e registrar antes de prosseguir.
2. Copiar `julib` para uma base nova, abortando se `julib_sandbox` já existir. Não fechar ou terminar conexões do usuário automaticamente.
3. Comparar migrations, contagens obtidas da origem no momento do clone, constraints/validação, sequências e ACLs; executar Django check e conferir integridade do schema. Investigar diferenças em vez de substituir ou “corrigir” dados. O clone deve refletir a mesma referência no ponto da cópia.
4. Rodar `check-sandbox`; iniciar backend e frontend nas portas 8001/5174; confirmar `current_database()=julib_sandbox`, API apontando para `127.0.0.1:8001`, readiness e confirmação de modo pelo backend. Não automatizar o OAuth Google. Se a verificação de catálogo exigir sessão, solicitar que o usuário conclua login manual na interface.
5. Antes da prévia, abrir uma transação e executar `SET TRANSACTION READ ONLY` antes de qualquer consulta. Manter todas as leituras de elegibilidade/dados dos livros nessa transação; fechar a transação antes das chamadas externas. `enrich_books` recusa `--apply` no sandbox. A conexão de prévia não pode executar nenhuma operação de escrita no PostgreSQL.
6. Selecionar até dez livros pelo critério de elegibilidade atual, ordenados por ID ascendente; registrar IDs selecionados/processados e parâmetros. Executar uma única prévia com limitador compartilhado e atraso entre livros. Salvar JSON original e converter o mesmo relatório para CSV offline. Interromper por 429 persistente, `Retry-After` acima de 60 segundos, três falhas consecutivas por host ou perda do isolamento; preservar relatório parcial. Nunca passar `--apply`.
7. Comparar fingerprints antes/depois das tabelas de dados e relacionamentos e estado das sequências no sandbox. Nenhum campo, relacionamento ou sequência deve mudar. Analisar correspondência ISBN/edição, idioma, relevância, limites de tamanho e valores existentes.
8. Rodar testes unitários do limitador (relógio/espera simulados, múltiplos hosts, Retry-After, falhas e 429), guarda de banco/configuração, bloqueio Cloudinary, transação somente leitura, relatório parcial e versão, conversão offline, confirmação de backend e badge da interface. Rodar checks e testes direcionados do backend/frontend; nunca a suíte de testes contra os dados clonados.

Comandos previstos: `make db`; em terminais separados `make backend-sandbox` e `make frontend-sandbox`; interromper cada servidor com `Ctrl-C`; parar o PostgreSQL com `docker compose stop db`. `make migrate-sandbox` será reservado a alterações futuras de schema e sempre exigirá a guarda. `make check-sandbox` não executará testes sobre dados. `make enrich-sandbox` permanecerá somente prévia.

## Estado observado e investigações fora de escopo

- Na inspeção anterior, a base `julib` local continha 1 biblioteca, 374 livros, 375 exemplares e 52 migrations aplicadas; a migration mais recente é `0019`. Esses valores são contexto, não constantes para o clone. Recontar imediatamente antes da cópia; a cópia e a prévia ainda não foram executadas.
- O cluster contém outras bases de E2E/ensaio e nenhuma será removida nesta mudança: `julib_before_restore`, `julib_creation_20261117_e2e`, `julib_e2e`, `julib_e2e_creation_20261117`, `julib_publication_e2e` e `julib_release_e2e`.
- Node local está em `22.16.0`; `abbrev@5` e `nopt@10` reportam requisito mínimo `22.22.2`. Node 22.23.5 LTS está disponível e atende esse requisito. Atualizar Node é recomendação operacional, fora do diff.
- `npm audit` observou 10 vulnerabilidades no grafo de desenvolvimento (8 moderadas, 2 críticas); `npm audit --omit=dev` observou zero. Os críticos estão no caminho Vitest/tinypool e os avisos moderados incluem Vitest mocker, Vue tooling e dependências transitivas. Os advisories de tinypool descrevem gadget de prototype pollution com potencial de execução de código sob condições envolvendo opções de worker/controláveis; a correção indicada atualiza Vitest para major posterior. Nenhuma dependência será atualizada neste escopo.
- Volumes Docker adicionais e bancos de ensaio permanecem preservados. Qualquer limpeza futura requer inventário separado e aprovação; esta tarefa não remove recursos locais.

## Arquivos previstos para implementação

- `backend/library/rate_limit.py` (ou módulo equivalente focado): espaçamento/cooldown por host, Retry-After e limites de falha com relógio e espera injetáveis.
- `backend/library/providers.py`: encaminhar cada requisição de `Lookup.json` e `Lookup.image` pelo limitador opcional, mantendo o caminho sem limitador idêntico fora do comando sandbox.
- `backend/library/management/commands/enrich_books.py`: rejeitar `--apply` em modo sandbox, proteger seleção com transação read-only, injetar limitador por execução e registrar relatório detalhado/versionado.
- novos comandos Django/utilitários: validar sandbox, clonar e comparar bases, fingerprint antes/depois, converter JSON em CSV offline e resumir prévia sem conteúdo integral no terminal.
- `backend/library/media.py` e testes/API: negar emissão e verificação Cloudinary no modo sandbox.
- `backend/config/settings.py`, `.gitignore`, `.env.sandbox.example` e Makefile: configuração isolada, proteção e alvos dedicados.
- `backend/library/api.py`: acrescentar confirmação de ambiente somente no readiness em sandbox, mantendo o corpo da resposta normal.
- `frontend/vite.config.ts`, `frontend/src/api.ts`, `frontend/src/App.vue` e testes: API loopback dedicada, handshake fail-closed, indicador explícito de sandbox ausente no modo normal.
- `docs/operations.md`: documentar criação segura, configuração privada, comandos, credenciais permitidas, parada dos serviços, relatórios e limites.

## Decisões do builder

- Usar `CREATE DATABASE ... TEMPLATE ...` quando possível; o helper não termina conexões e não exclui uma base criada se a validação falhar.
- Usar uma guarda compartilhada antes de qualquer operação sandbox que conecte ao banco.
- Definir o intervalo mínimo por host em 1 segundo por padrão e mantê-lo independente de `--delay`.
- Considerar a segunda resposta HTTP 429 do mesmo host numa execução persistente e terminar a prévia com relatório parcial.
- Não alterar as consultas de produção nem corrigir as dependências npm neste trabalho.
