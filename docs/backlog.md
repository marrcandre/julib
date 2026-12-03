# Melhorias solicitadas

## Manutenção do ambiente de desenvolvimento local — 27/11/2026

Três investigações independentes, não executadas nesta preparação do sandbox:

### Atualizar Node.js para uma versão LTS compatível

- [ ] Conferir a matriz de suporte do Node e a versão mínima exigida pelas dependências de frontend antes de atualizar a versão local.
- [ ] Validar testes/build do frontend sem alteração automática de dependências ou publicação.

### Investigar vulnerabilidades de dependências de desenvolvimento do frontend

- [ ] Identificar a cadeia de dependências afetada (incluindo Vitest/tinypool) e confirmar avisos e versões corrigidas por fontes oficiais.
- [ ] Planejar atualização mínima compatível e validar testes/build; não executar `npm audit fix` indiscriminadamente.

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
- [ ] Planejar enriquecimento pela interface como fase funcional futura; não faz parte do sandbox atual.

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

### Interface para enriquecimento dos livros cadastrados

Planejar uma interface futura com prévia não destrutiva, seleção explícita da biblioteca, confirmação antes da gravação e acompanhamento dos resultados por livro/campo. Esta entrega não inclui interface gráfica.

## Roadmap aprovado — 17/11/2026

Ordem aprovada para as próximas evoluções. Este registro define o escopo planejado; não indica que as fases foram implementadas nem autoriza publicação automática ao concluí-las.

### Fase 1 — Convites para criação de bibliotecas (implementada; publicação pendente)

- [x] Permitir que o proprietário da aplicação convide pessoas para criar novas bibliotecas.
- [x] O convidado autentica-se com Google e cria a biblioteca; torna-se automaticamente administrador dela.
- [x] O novo administrador pode convidar outras pessoas para participar da própria biblioteca.
- [x] Preservar o fluxo atual de convites para ingresso em bibliotecas existentes.

### Fase 2 — Importação de coleções do Libib

- Investigar e documentar os formatos de exportação disponíveis e mapear seus campos para o modelo atual do Julib.
- Apresentar uma prévia antes de importar e identificar duplicidades, especialmente por ISBN.
- Nunca sobrescrever ou excluir registros existentes; considerar importações repetidas e preservar os dados originais sempre que possível.
- Apresentar relatório dos registros importados, ignorados e com erros.

### Fase 3 — Enriquecimento bibliográfico (implementada; publicação pendente)

- [x] Adicionar aos livros `subtitle` (subtítulo), `description` (sinopse ou descrição) e `subjects` (assuntos bibliográficos obtidos das APIs). Assuntos são metadados bibliográficos, não tags: não haverá gerenciamento manual nem filtros específicos para assuntos nesta versão. As tags existentes continuam funcionando como hoje.

- [x] Preservar dados preenchidos manualmente e aproveitar as integrações existentes com BrasilAPI, Open Library e Google Books. Exibir sinopse expansível e assuntos na ficha do livro.

### Fase 4 — Enriquecimento do acervo existente (implementada; publicação pendente)

- [x] Ampliar o comando atual de enriquecimento para oferecer prévia, preencher somente campos vazios e executar apenas após confirmação explícita. Manter a separação entre bibliotecas.

## Edição e notificações — 06/11/2026

Registradas pelo usuário junto da aprovação da paginação; pendentes de implementação nesta próxima etapa:

- [x] Tornar Salvar/Cancelar acessíveis no início da edição, mantendo as ações no final, bloqueio enquanto salva e proteção contra perda de alterações.
- [x] Mover os toasts para o topo à direita, mantendo desaparecimento automático e tamanho compacto no celular.
- [x] Permitir iniciar a edição clicando na capa por um botão acessível por teclado; livros sem capa ou com imagem quebrada recebem ação equivalente. A imagem selecionada continua sendo prévia até salvar.
