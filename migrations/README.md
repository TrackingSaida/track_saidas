# Migrações

## seller_onboarding_progresso.sql

**Obrigatória antes** do deploy deste ajuste do onboarding do seller.
Aditiva e idempotente. Adiciona `cadastro_em`, `dados_pulado`, `portal_pulado` e `cep_informado`
em `seller_convite_uso`. Sem ela a API pode responder **500** ao consultar o convite, porque o modelo já lê as colunas novas.
Não aplicar no banco compartilhado de homologação/produção.

```bash
psql "$DATABASE_URL" -f migrations/seller_onboarding_progresso.sql
```

## base_parceira_repasse.sql

**Obrigatória antes** do deploy da base parceira no modo Ambos.
Aditiva e idempotente. Adiciona `base.entrega_pedidos`, `saidas.repasse_base_id`, o check de destino único
e as tabelas `base_preco_pagar`, `base_repasse_fechamento` e itens.
Sem ela a API pode responder **500** na listagem de saídas e no cadastro de clientes, porque o modelo já lê as colunas novas.
Não aplicar no banco compartilhado de homologação/produção.

```bash
psql "$DATABASE_URL" -f migrations/base_parceira_repasse.sql
```

## seller_clientes_modo.sql

**Obrigatória antes** do deploy de sellers por configuração, cadastro mínimo e cobertura entre owners.
Aditiva e idempotente. Cria `owner.clientes_modo`, torna opcionais os campos de `base_seller_dados`
e `base.base`, adiciona `seller_convite_uso.cobertura_confirmada_em` e unique `(shop_id, sub_base)`.
Não aplicar em produção nem na homologação atual, que compartilha o banco de produção.

```bash
psql "$DATABASE_URL" -f migrations/seller_clientes_modo.sql
```

## seller_onboarding_mapa.sql

**Obrigatória antes** do deploy do onboarding do seller e do mapa de cobertura.
Aditiva e idempotente. Cria `seller_convite`, `seller_convite_uso` e `cobertura_mapa_regiao`.

```bash
psql "$DATABASE_URL" -f migrations/seller_onboarding_mapa.sql
```

## hub_pacote_dois_owners.sql

**Obrigatória antes** do deploy do pacote em dois Owners, mesmo com as flags do Hub desligadas.
Sem ela a API pode responder **500** em `/auth/me`, políticas e cadastro de sub-base, porque o modelo já lê a coluna e a tabela novas.
Aditiva e idempotente. Troca o unique global de `saidas.hub_shipment_id` por unique `(sub_base, hub_shipment_id)`.
Aplicar **depois** de `hub_integracoes.sql`.

```bash
psql "$DATABASE_URL" -f migrations/hub_pacote_dois_owners.sql
```

As flags `HUB_SYNC_ENABLED` e `HUB_DISTRIBUTION_ENABLED` continuam desligadas até a homologação.

## hub_integracoes.sql

**Obrigatória antes** do deploy deste código, mesmo com as flags do Hub desligadas.
O modelo `Saida` já lê `hub_shipment_id`; sem a coluna, bipagem, coleta, consulta e
fechamento podem responder **500**. Sem as tabelas novas, as rotas `/hub` também falham.
Aditiva e idempotente. Não remove `ml_conexoes` nem `shopee_tokens`.

```bash
psql "$DATABASE_URL" -f migrations/hub_integracoes.sql
```

As flags `HUB_ACCOUNTS_ENABLED`, `HUB_SYNC_ENABLED`, `HUB_DISTRIBUTION_ENABLED` e
`HUB_FLEX_STAGES_ENABLED` nascem desligadas.

## owner_criado_em.sql

**Obrigatória antes** do deploy da data de criação do owner, da felicitação de parceria e dos alertas do root.
Sem ela a API responde **500** em `/auth/me` e na listagem de owners, porque o modelo já lê `owner.criado_em`.
Aditiva e idempotente. Não preenche datas do legado.

```bash
psql "$DATABASE_URL" -f migrations/owner_criado_em.sql
```

A carga inicial fica em `migrations/owner_criado_em_backfill.sql`. Só executar com autorização, depois de conferir o `SELECT` das sub-bases.

## staff_inbox_itens.sql

**Obrigatória antes** do deploy da inbox de Avisos para staff (admin/root/operador/coletador).
Sem ela a API responde **500** ao listar, marcar ou limpar os avisos do staff no app.
Aditiva e idempotente.

```bash
psql "$DATABASE_URL" -f migrations/staff_inbox_itens.sql
```

## motoboy_inbox_itens.sql

**Obrigatória antes** do deploy da inbox unificada em Avisos (comunicados, transferências,
carga e atribuições). Sem ela a API responde **500** ao gravar ou listar o feed.
Aditiva e idempotente.

```bash
psql "$DATABASE_URL" -f migrations/motoboy_inbox_itens.sql
```

## motoboy_rota_carga_eventos.sql

**Obrigatória antes** do deploy do aviso de pedidos que entram/saem da carga em entrega.
Sem ela a API responde **500** ao reatribuir em entrega iniciada ou ao listar o histórico.
Aditiva e idempotente.

- Tabela `motoboy_rota_carga_eventos`.
- Colunas `peer_key` / `peer_label` em `push_digest` e unique por peer.

```bash
psql "$DATABASE_URL" -f migrations/motoboy_rota_carga_eventos.sql
```

## mobile_telemetry_user_id.sql

**Obrigatória antes** do deploy que aceita telemetria de operador (admin/coletador) além de motoboy.
Sem ela a API responde **500** ao gravar evento com `user_id` / `motoboy_id` nulo. Aditiva e idempotente.

- `motoboy_id` passa a nullable.
- Coluna `user_id` para staff/coletador.
- CHECK `ck_mobile_telemetry_actor`: exige `motoboy_id` ou `user_id`.

```bash
psql "$DATABASE_URL" -f migrations/mobile_telemetry_user_id.sql
```

## leitura_remocoes.sql

**Obrigatória antes** do deploy da remoção unificada de leitura (entrada/saída). Sem ela a API
responde **500** ao apagar um registro criado pela leitura, porque o modelo grava auditoria em
`leitura_remocoes`. Aditiva e idempotente (`CREATE TABLE IF NOT EXISTS`).

- Tabela `leitura_remocoes`: trilha de remoção quando a saída é apagada.
- Coleta continua usando `coleta_leitura_remocoes`.

```bash
psql "$DATABASE_URL" -f migrations/leitura_remocoes.sql
```

## coleta_transferida_data_operacional.sql

Correção de dados, não de estrutura. Rode no banco que já teve transferência de base
antes do ajuste de `coletas.timestamp`. Sem ela, o fechamento da quinzena continua
sem o volume transferido. Idempotente. Não altera quantidade nem valor.

```bash
psql "$DATABASE_URL" -f migrations/coleta_transferida_data_operacional.sql
```

O primeiro SELECT lista o que será corrigido. O UPDATE recoloca a coleta no dia
operacional dos pacotes. O último SELECT lista coleta com pacotes de mais de um dia,
que o script não mexe.

## pix_receber_tipo_chave.sql

**Obrigatória antes** do deploy do tipo da chave PIX a receber. Sem ela a API responde **500**
em Políticas gerais, no cadastro da base e no fechamento de coletas, porque o modelo já usa
as colunas. Aditiva e idempotente.

- `owner.pix_receber_tipo` e `base_seller_dados.chave_pix_tipo`: `cpf`, `cnpj`, `telefone`, `email`, `aleatoria` ou nulo.

```bash
psql "$DATABASE_URL" -f migrations/pix_receber_tipo_chave.sql
```

## pix_receber_e_periodo_fechamento_base.sql

**Obrigatória antes** do deploy do PIX a receber e do período de fechamento da base (PRD-009).
Sem ela a API responde **500** em Políticas gerais, no cadastro da base e no fechamento de coletas,
porque o modelo já usa as colunas. Aditiva e idempotente.

- `owner.pix_receber`: chave global impressa no PDF de coletas quando a base não tem PIX.
- `base.periodo_fechamento`: `semanal`, `quinzenal`, `mensal` ou nulo (Nenhum).

```bash
psql "$DATABASE_URL" -f migrations/pix_receber_e_periodo_fechamento_base.sql
```

## entregador_fechamento_contagem_apps.sql

**Obrigatória antes** do deploy da contagem nos apps no fechamento do motoboy. Sem ela a API
responde **500** no fechamento, no A Pagar e no resumo, porque o modelo já usa as colunas.
Aditiva e idempotente.

- `qtd_app_flex`, `qtd_app_shopee`: quantidade que o app mostra no período (nulo = não informado).
- `qtd_sistema_*`, `preco_acerto_*`: quantidade do sistema e preço usados quando o operador salvou.
- `valor_acerto_apps`: diferença em reais, com sinal, somada ao valor final.

```bash
psql "$DATABASE_URL" -f migrations/entregador_fechamento_contagem_apps.sql
```

## saidas_data_venda.sql

**Obrigatória antes** do deploy da data da venda no detalhe. Sem ela a API responde **500**
nas listagens e no detalhe de saídas, porque o modelo já usa a coluna. Aditiva e idempotente.

- `saidas.data_venda`: data da venda no ML/Shopee (horário de Brasília), gravada pelo sync na
  importação e completada em pedidos pendentes já importados.

```bash
psql "$DATABASE_URL" -f migrations/saidas_data_venda.sql
```

## saidas_plataforma_cancelado_em.sql

**Obrigatória antes** do deploy da baixa automática de pedidos sincronizados. Sem ela a API
responde **500** nas listagens e no detalhe de saídas, porque o modelo já usa a coluna.
Aditiva e idempotente.

- `saidas.plataforma_cancelado_em`: quando o Mercado Livre/Shopee cancelou um pedido já
  coletado. O status não muda; a web mostra o aviso para o operador verificar a devolução.

```bash
psql "$DATABASE_URL" -f migrations/saidas_plataforma_cancelado_em.sql
```

## shopee_sync_pedidos.sql

**Obrigatória antes** do deploy do sync de pedidos Shopee. Sem ela a API responde **500**
no detalhe de saídas e nas rotas `/shopee`, porque os modelos já usam `shopee_tokens.id_base`
e `saidas.shopee_order_sn`. Aditiva e idempotente.

- `shopee_tokens.id_base`: vínculo da loja Shopee com o seller cadastrado; loja sem vínculo
  não é importada pelo sync.
- `saidas.shopee_order_sn`: nº do pedido Shopee (o código do pacote é o rastreio `BR…`).

```bash
psql "$DATABASE_URL" -f migrations/shopee_sync_pedidos.sql
```

## saidas_ml_pack_id.sql e ml_conexoes_id_base.sql

**Obrigatórias antes** do deploy dos ajustes da integração Mercado Livre. Sem elas a API
responde **500** no detalhe de saídas e nas rotas `/ml-int`, porque os modelos já usam
`saidas.ml_pack_id` e `ml_conexoes.id_base`. Aditivas e idempotentes.

- `saidas_ml_pack_id.sql`: Pack ID do ML na saída importada.
- `ml_conexoes_id_base.sql`: vínculo da conta ML com o seller cadastrado (`base.id_base`);
  conta sem vínculo não é importada pelo sync.

```bash
psql "$DATABASE_URL" -f migrations/saidas_ml_pack_id.sql
psql "$DATABASE_URL" -f migrations/ml_conexoes_id_base.sql
```

## pacote_g_categorias.sql

**Obrigatória antes** do deploy das categorias de pacote grande (G1, G2…). Sem ela a API
responde **500** em Registros (`/saidas/listar`), Preços de Entrega, Fechamento de Motoboys,
A Pagar e Fechamento de Bases, porque o modelo já usa `saidas.categoria_g_id`.

Cria `pacote_g_categoria` por `sub_base`, colunas `categoria_g_id` / `categoria_g_atualizado_*`
em `saidas`, `g_categorias` em `coletas`, `coleta_execucao_participantes` e
`base_fechamento_itens`, e `valor_g` em `base_fechamentos`. Backfill: cria a categoria "G"
para cada `sub_base` e liga os pacotes `is_grande` existentes a ela. Aditiva e idempotente.

```bash
psql "$DATABASE_URL" -f migrations/pacote_g_categorias.sql
```

## entregador_fechamento_unicidade.sql

Obrigatória no deploy do Fechamento de Motoboys v2 (geração em lote). Cria índices únicos
parciais que impedem dois fechamentos do mesmo motoboy/entregador no mesmo período
(a constraint antiga não protegia por causa do NULL). Aditiva e idempotente.
Se existirem duplicatas, a migration falha e lista os `id_fechamento` para correção manual.

```bash
psql "$DATABASE_URL" -f migrations/entregador_fechamento_unicidade.sql
```

Rollback (remove só os índices): `migrations/entregador_fechamento_unicidade_rollback.sql`.

## owner_cobranca_modulo.sql

Obrigatória antes do deploy de **Financeiro → Cobrança de Owners** (somente root).
Cria configuração comercial, preço por vigência, aceite de conferência, decisões,
fechamento versionado (snapshot, composição, itens, ajustes, histórico) e a trava
de unidade faturada. Aditiva e idempotente; não altera `owner_cobranca_itens`.

Seed: cada Owner recebe o modelo **sugerido** pelas flags (`ignorar_coleta`,
`entrada_obrigatoria_habilitada`) como `pendente_confirmacao`, e uma vigência de
preço aberta copiada de `owner.valor`. Nada é confirmado nem fechado sozinho.

```bash
psql "$DATABASE_URL" -f migrations/owner_cobranca_modulo.sql
# índice de leitura (CONCURRENTLY, fora de transação)
psql "$DATABASE_URL" -f migrations/owner_cobranca_indexes.sql
```

Rollback (apaga fechamentos de cobrança; só com confirmação explícita):
`migrations/owner_cobranca_modulo_rollback.sql`.

## owner_cobranca_v2.sql

Obrigatória antes do deploy da Cobrança de Owners v2. Permite desconto (R$ ou %),
acréscimo e isenção lançados dentro do período, antes do fechamento: colunas
`periodo_inicio`, `periodo_fim`, `percentual`, `removido_em`, `removido_por_username`
e tipo `isencao`. Aditiva e idempotente; requer `owner_cobranca_modulo.sql`.

```bash
psql "$DATABASE_URL" -f migrations/owner_cobranca_v2.sql
```

Rollback (apaga ajustes do período; só com confirmação explícita):
`migrations/owner_cobranca_v2_rollback.sql`.

## motoboy_convite_cadastro.sql

Obrigatória antes do deploy do autocadastro de motoboy por link de convite (PRD-004).
Cria `motoboy_convite` e `motoboy_cadastro_convite` (log). Aditiva e idempotente.

```bash
psql "$DATABASE_URL" -f migrations/motoboy_convite_cadastro.sql
```

## portal_seller_etiquetas.sql

Obrigatória para o Portal do Seller (PRD-001): área de cobertura, auditoria de envio próprio, limites e `seller_portal_access`.

```bash
psql "$DATABASE_URL" -f migrations/portal_seller_etiquetas.sql
```

## portal_seller_regioes_cobertura.sql

Aditiva ao Portal do Seller: tabela `cobertura_regiao` e coluna opcional `cobertura_cep_prefixo.id_regiao`.
Prefixos sem região continuam válidos no match (`CEP.startswith(prefixo)`). Lista vazia = atende qualquer CEP.

```bash
psql "$DATABASE_URL" -f migrations/portal_seller_regioes_cobertura.sql
```

## portal_seller_pedido_loja.sql

Coluna opcional `envio_proprio.pedido_loja` para o número do pedido do site (impresso na etiqueta).

```bash
psql "$DATABASE_URL" -f migrations/portal_seller_pedido_loja.sql
```

## coleta_flexivel.sql

Obrigatória antes do deploy da coleta flexível. Adiciona agenda por base, calendário de
exceções, execução/participantes de coleta, permissão canônica do motoboy, diária de
coleta e snapshots imutáveis no fechamento.
Também adiciona a baixa financeira `recebido_em/recebido_por` dos fechamentos de bases,
usada pela visão **A Receber**.

```bash
psql "$DATABASE_URL" -f migrations/coleta_flexivel.sql
```

O script preserva permissões existentes copiando `pode_ler_coleta=true` para
`pode_realizar_coleta=true`. Bases existentes começam com segunda a sábado, mas com a
agenda não confirmada; por isso não bloqueiam fechamento até revisão do administrador.

Execute no **banco do Render** (e em qualquer ambiente) após deploy que inclua a coluna correspondente no modelo.

## coleta_operacao_em_andamento.sql

Obrigatória após `coleta_flexivel.sql`. Adiciona os estados `em_coleta` e
`finalizado`, usados para reservar uma base, exibir quem está coletando e permitir
que outro motoboy ajude na mesma execução.

```bash
psql "$DATABASE_URL" -f migrations/coleta_operacao_em_andamento.sql
```

## motoboy_refresh_tokens.sql + rotas_motoboy_continuidade.sql

**Obrigatório** após deploy da sessão estável + continuidade de rota (PR backend).

1. `migrations/motoboy_refresh_tokens.sql` — tabela de refresh tokens mobile
2. `migrations/rotas_motoboy_continuidade.sql` — colunas `sub_base`, `updated_at`, índice UNIQUE parcial

Ordem sugerida no Render Shell:

```bash
psql "$DATABASE_URL" -f migrations/motoboy_refresh_tokens.sql
psql "$DATABASE_URL" -f migrations/rotas_motoboy_continuidade.sql
```

Se o índice UNIQUE falhar com duplicatas, rode antes `scripts/fix_rotas_motoboy_duplicadas_abertas.sql` e tente o `CREATE UNIQUE INDEX` novamente.

Variáveis de ambiente novas (`.env.example`):

- `MOTOBOY_ACCESS_TOKEN_EXPIRE_DAYS=30`
- `MOTOBOY_REFRESH_TOKEN_EXPIRE_DAYS=90`

Auditar em produção: `ACCESS_TOKEN_EXPIRE_MINUTES` e estabilidade de `SECRET_KEY`.


Adiciona a coluna opcional `nome_fantasia` na tabela `owner` para o campo institucional "Emitido por" no relatório de fechamento. Não afeta registros nem índices existentes.

```sql
ALTER TABLE owner ADD COLUMN IF NOT EXISTS nome_fantasia TEXT NULL;
```

## add_tipo_owner_to_owner.sql

**Obrigatório** após o deploy que adicionou "tipo do owner" (BASE/SUBBASE).

Se não rodar, a API pode retornar **500** em login, listagem de owners, `/api/owner/me` e `/api/ui/menu` (quando o token for renovado), pois o modelo espera a coluna `owner.tipo_owner`.

**No Render:**

1. Dashboard do serviço → aba **Shell** (ou use um cliente PostgreSQL com a connection string do Render).
2. Conecte ao banco e execute o conteúdo de `add_tipo_owner_to_owner.sql`:

```sql
ALTER TABLE owner
ADD COLUMN IF NOT EXISTS tipo_owner TEXT NOT NULL DEFAULT 'subbase';
```

Ou, se o Render não tiver Shell, use a **connection string** em um cliente (DBeaver, psql, etc.) e rode o arquivo `.sql`.

## history_cleanup_state.sql

Cria as tabelas da rotina de limpeza de histórico D-60:

- `maintenance_job_state`: checkpoint de execução para retomada automática por janela.
- `history_retention_policy`: política de retenção (v1 global em 60 dias com chave `__global__`, preparada para futuro por `sub_base`).

Executar:

```sql
-- arquivo: migrations/history_cleanup_state.sql
```

## cleanup_v2_optional_indexes.sql

**Opcional** após deploy da limpeza D-60 v2. Acelera deletes por data na Fase B (`logs_leitura`, `rotas_motoboy`).

```sql
-- arquivo: migrations/cleanup_v2_optional_indexes.sql
```

## pedido_campos_obrigatorios_config.sql

Cria a tabela de configuração por sub-base para campos obrigatórios na conclusão de pedido:

- serviço (`Shopee`, `Mercado Livre`, `Avulso`);
- contexto (`ENTREGUE`, `AUSENTE`, `AMBOS`);
- lista de campos obrigatórios (`campos_obrigatorios` em JSON texto);
- status ativo/inativo.

Executar:

```sql
-- arquivo: migrations/pedido_campos_obrigatorios_config.sql
```

## Busca inteligente de endereços (mobile — sugestões Google)

**Obrigatório** após deploy da PR #19 (`mobile/enderecos/sugestoes`). Sem estas tabelas o endpoint responde, mas com sugestões degradadas/vazias.

Executar **nesta ordem** no Postgres (Render Shell ou cliente externo):

1. `geocode_cache.sql`
2. `suggestion_cache.sql`
3. `enderecos_conhecidos.sql`
4. `address_telemetry.sql`
5. `geocode_metadata.sql`
6. `coord_precision.sql`

**Variáveis de ambiente no Render (recomendado):**

- `GOOGLE_PLACES_API_KEY` — fallback Google Places para autocomplete

**Validar deploy da API:**

```bash
./scripts/verify_openapi.sh
# ou:
curl -s https://track-saidas-api.onrender.com/api/openapi.json | grep enderecos/sugestoes
```

Deve aparecer `/api/mobile/enderecos/sugestoes`. Se não aparecer, o Render ainda está em versão antiga — faça **Manual Deploy → Deploy latest commit** na branch `main`.

## saidas_listar_performance_indexes.sql

**Recomendado** para performance da tela **Registros** (`GET /saidas/listar`), especialmente busca exata por código (`codigo_exato=true`).

Inclui índice composto `(sub_base, codigo)` usado pelo fast path do endpoint.

Antes de criar índice **UNIQUE** em `(sub_base, codigo)`, rodar a auditoria de duplicados em [`scripts/saidas_codigo_index_audit.sql`](../scripts/saidas_codigo_index_audit.sql).

```sql
-- arquivo: migrations/saidas_listar_performance_indexes.sql
```

## logs_leitura_dedup_index.sql

**Recomendado** após bipagem concorrente: acelera o SELECT de dedup em `registrar_log_leitura_critico` (janela de poucos segundos).

```sql
-- arquivo: migrations/logs_leitura_dedup_index.sql
-- Rodar no Postgres (fora de transação, CONCURRENTLY):
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_logs_leitura_dedup_critico
    ON logs_leitura (sub_base, username, tipo, resultado, codigo, id_saida, motoboy_id, created_at DESC);
```

## create_push_notifications.sql

**Obrigatório** após deploy das notificações push mobile (tokens, preferências, digest, avisos da base, PDF de fechamento).

Cria:

- `device_push_tokens`
- `notif_prefs`
- `push_digest`
- `push_envio_log`
- `avisos_base` / `aviso_destinatarios`
- colunas `pdf_object_key` / `pdf_gerado_em` em `entregador_fechamentos`

```bash
psql "$DATABASE_URL" -f migrations/create_push_notifications.sql
```

Configuração dos Cron Jobs no Render: ver seção **Notificações push (mobile)** em [`README.md`](../README.md).

## ml_conexoes_unique_user_sub_base.sql

**Obrigatório** após deploy do fix de autenticação ML (invalid_grant + duplicatas).

1. Remove conexões duplicadas do mesmo seller na mesma `sub_base` (mantém a mais recente).
2. Cria índice único `(user_id_ml, sub_base)`.

```bash
psql "$DATABASE_URL" -f migrations/ml_conexoes_unique_user_sub_base.sql
```

Após o deploy, sellers com `invalid_grant` passam a aparecer como **Requer nova autorização** na tela de Autenticação.

## mobile_telemetry_events.sql

**Obrigatória antes** do piloto PRD-018 (telemetria de funil mobile / closed testing GG FLEX).
Sem ela o `POST /api/mobile/telemetry/events` responde 500 ao gravar.

Tabela `mobile_telemetry_events` + índices por sub_base/event/device. Retenção via cleanup (30 dias).

```bash
psql "$DATABASE_URL" -f migrations/mobile_telemetry_events.sql
```

## add_owner_transferencia_aceite_origem.sql

**Obrigatória antes** do deploy do aceite configurável na transferência entre motoboys.
Sem ela a API responde **500** em Políticas gerais e ao reatribuir pedido de outro motoboy,
porque o modelo já lê `owner.transferencia_aceite_origem_habilitada`.
Aditiva e idempotente. O padrão é desligado: a transferência entre motoboys fica imediata
até a base ligar a opção em Políticas gerais.

```bash
psql "$DATABASE_URL" -f migrations/add_owner_transferencia_aceite_origem.sql
```

## prd020_coleta_client_actions.sql

**Obrigatória antes** do deploy da idempotência do lote de coleta (PRD-020). Sem ela o `POST /coletas/lote` com `X-Client-Action-Id` responde **500** ao persistir. Aditiva e idempotente.

```bash
psql "$DATABASE_URL" -f migrations/prd020_coleta_client_actions.sql
```

## base_cobranca_seller.sql

**Obrigatória antes** do deploy da classificação seller/base na cobrança do owner.
Aditiva e idempotente. Cria `base.cobranca_seller` e o backfill por `clientes_modo`.
Não aplicar no banco compartilhado de homologação/produção sem autorização.

```bash
psql "$DATABASE_URL" -f migrations/base_cobranca_seller.sql
```

## owner_cobranca_preco_sellers.sql

**Obrigatória antes** do deploy dos dois preços da cobrança do owner.
Aditiva e idempotente. Adiciona escopo na vigência, snapshot dual no fechamento
e o preço aplicado em cada item. Fechamento antigo permanece com um preço.
Não aplicar no banco compartilhado de homologação/produção sem autorização.

```bash
psql "$DATABASE_URL" -f migrations/owner_cobranca_preco_sellers.sql
```

## owner_cobranca_faturamento.sql

**Obrigatória antes** do deploy do prazo de faturamento da cobrança do owner.
Aditiva e idempotente. Adiciona `owner_configuracao_cobranca.dias_faturamento` e `owner_fechamento.data_faturamento`.
Não aplicar no banco compartilhado de homologação/produção sem autorização.

```bash
psql "$DATABASE_URL" -f migrations/owner_cobranca_faturamento.sql
```

