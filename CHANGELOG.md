# Changelog

## [0.8.0] — preparada em 2026-12-09; publicação pendente

### Adicionado

- Enriquecimento bibliográfico pela interface, individualmente ou em lotes de até dez livros.
- Catálogo de livros incompletos, prévia de edições/candidatos e seleção explícita dos campos a aplicar.
- Prioridade por perfil de ISBN: CBL → Open Library → Mercado Editorial → Google Books para ISBN brasileiro; Open Library → Google Books → CBL → Mercado Editorial para ISBN internacional ou desconhecido.
- Descoberta e confirmação de edição para livros sem ISBN, com correspondência por edição e fallback independente por campo.
- Proveniência por campo e assuntos bibliográficos separados das tags pessoais.
- Recibos idempotentes e controles de concorrência/limites compartilhados entre instâncias.
- Capas como URLs HTTPS validadas por host, formato, tamanho e digest; o fluxo não faz upload ao Cloudinary.

### Corrigido

- Revalidação de autorização e membership imediatamente antes da aplicação persistente.
- Proveniência de campos para edições sem ISBN e distinção entre ausência de candidato e consulta inconclusiva.
- Retomada da fila de itens pendentes após `Retry-After`, sem retry automático de chamadas ao provedor.
- Resposta da prévia encaminha cooldowns finitos de `Retry-After` também para prazos fracionários e operações suprimidas.
- Fechar a página interrompe o início de novos applies; aplicações já iniciadas continuam sendo reportadas individualmente.

### Banco e segurança

- Migration aditiva `0020_enrichment_controls_and_apply_receipts` cria tabelas operacionais sem persistir candidatos ou valores bibliográficos.
- RLS é ativado desde a criação; grants de runtime são configurados separadamente para `julib_app`, sem acesso de `anon` ou `authenticated`.

### Limitações conhecidas

- As capas permanecem hospedadas nos provedores externos e dependem da disponibilidade futura da URL.
- O sandbox bloqueia chamadas reais ao Google Books enquanto quota, restrições e consumo compartilhado com produção não estiverem confirmados.
- O resumo de utilização por operação e o histórico completo de status HTTP ainda não são persistidos; há uma tarefa futura de observabilidade em `docs/backlog.md`.
- A versão pública permanece `v0.7.1` até a publicação e validação em produção.
