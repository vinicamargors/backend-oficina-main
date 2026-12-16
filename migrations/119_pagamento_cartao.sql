-- Pagamento com cartão: parcelas e taxa da maquininha na OS; taxas configuráveis por oficina.
-- Só aditiva (colunas novas com default) + troca do CHECK de estados do bot para incluir o novo estado.
BEGIN;

-- Débito: um % só. Crédito: % por número de parcelas, ex.: {"1": 3.19, "2": 4.59, ..., "12": 12.9}.
ALTER TABLE public.configuracoes_empresa
  ADD COLUMN IF NOT EXISTS taxa_debito_pct  numeric CHECK (taxa_debito_pct IS NULL OR (taxa_debito_pct >= 0 AND taxa_debito_pct <= 100)),
  ADD COLUMN IF NOT EXISTS taxas_credito_pct jsonb NOT NULL DEFAULT '{}'::jsonb;

-- Gravado no momento do pagamento (a taxa configurada pode mudar depois; a OS guarda a que valeu).
ALTER TABLE public.ordens_servico
  ADD COLUMN IF NOT EXISTS parcelas          integer CHECK (parcelas IS NULL OR (parcelas BETWEEN 1 AND 12)),
  ADD COLUMN IF NOT EXISTS taxa_cartao_pct   numeric NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS valor_taxa_cartao numeric NOT NULL DEFAULT 0;

ALTER TABLE public.bot_sessoes DROP CONSTRAINT IF EXISTS bot_sessoes_estado_check;
ALTER TABLE public.bot_sessoes ADD CONSTRAINT bot_sessoes_estado_check CHECK (estado IN (
  'OCIOSO', 'AGUARDANDO_ESCOLHA_CLIENTE', 'AGUARDANDO_DADOS_ABERTURA', 'AGUARDANDO_CONFIRMACAO_OS',
  'AGUARDANDO_ESCOLHA_OS', 'AGUARDANDO_CONFIRMACAO_ITENS', 'AGUARDANDO_CONFIRMACAO_STATUS', 'AGUARDANDO_DADOS_PAGAMENTO'
));

COMMIT;
