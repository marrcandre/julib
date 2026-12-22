# Melhorias solicitadas

## Manutenção do ambiente de desenvolvimento local — 27/11/2026

Três investigações independentes, não executadas nesta preparação do sandbox:

### Atualizar Node.js para uma versão LTS compatível

- [ ] Conferir a matriz de suporte do Node e a versão mínima exigida pelas dependências de frontend antes de atualizar a versão local.
- [ ] Validar testes/build do frontend sem alteração automática de dependências ou publicação.

### Investigar vulnerabilidades de dependências de desenvolvimento do frontend

- [x] Identificar a cadeia de dependências afetada (incluindo Vitest/tinypool) e confirmar os avisos e a correção com `npm audit` e `uv audit`.
- [x] Planejar atualização mínima compatível e validar testes/build; não executar `npm audit fix` indiscriminadamente.

Auditoria em 09/12/2026: `npm audit --omit=dev` encontrou zero vulnerabilidades. A auditoria completa encontrou 11 no grafo de desenvolvimento (8 moderadas, 1 alta e 2 críticas), incluindo Vitest/`@vitest/mocker`/`tinypool`, `glob`/`minimatch` e `ws`. A atualização sugerida para Vitest é major; a atualização permanece pendente de análise de compatibilidade e não foi aplicada nesta release. `uv audit --locked` e `uv audit --locked --no-dev` não encontraram vulnerabilidades conhecidas.

Atualização local em 22/12/2026: Django foi atualizado para 5.2.20 e as ferramentas frontend para Vite 6.4.6, Vitest 4.1.12, jsdom 31.3.0 e vue-tsc 3.4.4. A suíte frontend e o build passaram após as atualizações; `npm audit` completo e `uv audit --locked` reportaram zero vulnerabilidades conhecidas. A atualização Node.js não faz parte desta correção; inventário de bancos e volumes segue pendente.

### Inventariar bancos e volumes PostgreSQL locais

- [ ] Fazer inventário de bases, containers e volumes, identificando finalidade, proprietário e último uso.
- [ ] Propor descarte individual com cópia/backup quando necessário; não remover bancos ou volumes sem autorização explícita.

## Avaliação bibliográfica futura — 27/11/2026

- [ ] Configurar uma chave Google Books de forma independente e segura em `.env.sandbox`; não reutilizar credenciais OAuth.
- [ ] Verificar no Google Cloud as quotas disponíveis antes de novas execuções; não alterar cotas sem autorização.
- [ ] Validar prévias com todos os provedores operacionais, respeitando limites e sem `--apply` até aprovação específica.
- [ ] Comparar cobertura dos provedores no acervo completo, preservando amostras e limites de requisição.
- [ ] Medir cobertura por idioma, país, editora e gênero bibliográfico.
- [ ] Avaliar qualidade por campo, idioma, edição, ISBN e provedor.
- [ ] Avaliar a qualidade das descrições com revisão bibliográfica qualitativa.
- [ ] Normalizar e avaliar semanticamente os assuntos bibliográficos, mantendo-os separados das tags pessoais.
- [ ] Identificar subtítulos redundantes ou divergentes em relação aos títulos cadastrados.
- [ ] Avaliar o enriquecimento de capas com salvaguardas e revisão explícita.
- [ ] Executar uma amostra representativa e, depois de revisar os resultados, considerar a cobertura completa apenas no sandbox.
- [ ] Rever a política de prioridade somente com evidência comparativa mais abrangente.

## Observabilidade do enriquecimento bibliográfico

Registrar o `usage_summary` por operação e o histórico bounded dos status HTTP, incluindo 429, cooldowns, falhas e timeouts. Avaliar duração e taxa de sucesso por provedor, candidatos e campos encontrados/sugeridos/aplicados, razões de rejeição e relatórios agregados por perfil de livro. Definir retenção, privacidade, expurgo e impacto em armazenamento/desempenho/limites do Supabase antes de implementar. A v0.8.0 não persiste esse histórico completo.

## Automatizar backups de produção e validar recuperação periódica

Registrada em 19/11/2026 após a [validação operacional do backup](operations.md#validação-operacional--19112026). Status: proposta futura, com requisitos sujeitos a revisão; nenhuma automação implementada ou ativada por este registro. O workflow de backup permanece `disabled_manually` e `DEPLOY_ENABLED=false`. A implementação e a ativação exigem autorização própria.

- [ ] Backup diário, inicialmente às 03h no horário de Brasília (`America/Sao_Paulo`), com confirmação do horário e de sua conversão para a agenda do provedor na revisão.
- [ ] Retenção de 30 dias no GitHub.
- [ ] Cópia externa criptografada em armazenamento independente.
- [ ] Verificação automática de integridade do artifact.
- [ ] Notificação em caso de falha ou ausência de backup esperado.
- [ ] Teste mensal de restauração em PostgreSQL descartável.
- [ ] Política documentada de retenção, custos e recuperação.
- [ ] Avaliação do consumo do GitHub Actions e das cotas Cloudinary.
- [ ] Monitoramento do crescimento do pacote e do limite de 50 MiB.
- [ ] Procedimento de recuperação de desastres documentado e testável.

## Investigações e interface futuras — 20/11/2026

### Avaliação comparativa dos provedores bibliográficos utilizando o acervo real do Julib

Pré-requisito: conclusão do cadastro e da importação de todos os livros pessoais. Comparar cobertura, correspondência de edição, completude e qualidade por campo, idioma, capas, limites/quotas e desempenho. Respeitar os termos e limites das APIs; não tomar a prioridade global provisória atual como evidência de superioridade.

## Roadmap aprovado — 17/11/2026

Histórico do roadmap aprovado em 17/11/2026. A Fase 3 (metadados bibliográficos) e a Fase 4 (prévia/enriquecimento do acervo existente) foram publicadas em `v0.7.0` em 20/11/2026. O PR #36 integrou a atualização da prioridade de provedores à `main`; a prioridade alterada e o sandbox local são mudanças posteriores e ainda não publicadas nesta etapa v0.8.0. Uma branch integrada à `main` não significa que a mesma versão esteja ao vivo: consulte o registro operacional abaixo para os SHAs e deployments históricos.

### Fase 1 — Convites para criação de bibliotecas (publicada em v0.3.0)

- [x] Permitir que o proprietário da aplicação convide pessoas para criar novas bibliotecas.
- [x] O convidado autentica-se com Google e cria a biblioteca; torna-se automaticamente administrador dela.
- [x] O novo administrador pode convidar outras pessoas para participar da própria biblioteca.
- [x] Preservar o fluxo atual de convites para ingresso em bibliotecas existentes.

### Fase 2 — Importação de coleções do Libib (publicada em v0.5.0)

- [x] Investigar e documentar os formatos de exportação disponíveis e mapear seus campos para o modelo atual do Julib.
- [x] Apresentar uma prévia antes de importar e identificar duplicidades, especialmente por ISBN.
- [x] Nunca sobrescrever ou excluir registros existentes; considerar importações repetidas e preservar os dados originais sempre que possível.
- [x] Apresentar relatório dos registros importados, ignorados e com erros.

### Fase 3 — Enriquecimento bibliográfico (publicada em v0.7.0)

- [x] Adicionar aos livros `subtitle` (subtítulo), `description` (sinopse ou descrição) e `subjects` (assuntos bibliográficos obtidos das APIs). Assuntos são metadados bibliográficos, não tags: não haverá gerenciamento manual nem filtros específicos para assuntos nesta versão. As tags existentes continuam funcionando como hoje.

- [x] Preservar dados preenchidos manualmente e aproveitar as integrações existentes com BrasilAPI, Open Library e Google Books. Exibir sinopse expansível e assuntos na ficha do livro.

### Fase 4 — Enriquecimento do acervo existente (publicada em v0.7.0)

- [x] Ampliar o comando atual de enriquecimento para oferecer prévia, preencher somente campos vazios e executar apenas após confirmação explícita. Manter a separação entre bibliotecas.

No lançamento `v0.7.0`, a prioridade publicada para ISBN brasileiro era CBL → Mercado Editorial → Open Library → Google Books; para ISBN internacional/desconhecido era Open Library → Google Books → CBL → Mercado Editorial. Após o PR #36, a prioridade integrada à `main` passou a CBL → Open Library → Mercado Editorial → Google Books para ISBN brasileiro, mantendo a ordem internacional/desconhecida. Essa regra classifica ISBNs, não bibliotecas, e não é conclusão de uma comparação abrangente. Os relatos e datas de versões em produção são históricos e estão em [docs/operations.md](operations.md#publicação-das-fases-3-e-4--v070) e na seção de publicação da `v0.7.1`; não representam o estado ao vivo atual sem nova verificação.

### Enriquecimento pela interface — preparado para v0.8.0

- [x] Catálogo de livros incompletos e filtros; prévia individual/de lote para candidatos e descoberta de edição sem ISBN.
- [x] Seleção por campo com proveniência, fallback independente e assuntos separados das tags pessoais.
- [x] Aplicação sequencial de até dez livros, com cancelamento de itens seguintes e preservação de resultados concluídos.
- [x] Revalidação de autorização/identidade, proteção de alterações concorrentes e recibos idempotentes.
- [x] Limites compartilhados entre instâncias, cooldown e retomada após `Retry-After`, com RLS nas tabelas operacionais.
- [x] Capas externas validadas por URL/digest e sem upload Cloudinary.

Implementação, revisão independente e validação local concluídas no candidato. A aplicação em produção e a publicação da release permanecem pendentes até o registro de `docs/operations.md` ser atualizado com evidências operacionais.

## Edição e notificações — 06/11/2026

Registradas pelo usuário junto da aprovação da paginação; pendentes de implementação nesta próxima etapa:

- [x] Tornar Salvar/Cancelar acessíveis no início da edição, mantendo as ações no final, bloqueio enquanto salva e proteção contra perda de alterações.
- [x] Mover os toasts para o topo à direita, mantendo desaparecimento automático e tamanho compacto no celular.
- [x] Permitir iniciar a edição clicando na capa por um botão acessível por teclado; livros sem capa ou com imagem quebrada recebem ação equivalente. A imagem selecionada continua sendo prévia até salvar.
