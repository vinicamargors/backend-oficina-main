-- Fase 10:
-- 1. os_itens.custo_unitario pode ser NULL (custo não informado != 0 gratuito).
-- 2. configuracoes_empresa.margem_padrao_pct para cálculo automático do preço de venda na OS.

ALTER TABLE public.os_itens ALTER COLUMN custo_unitario DROP NOT NULL;
ALTER TABLE public.os_itens ALTER COLUMN custo_unitario DROP DEFAULT;

ALTER TABLE public.configuracoes_empresa
  ADD COLUMN IF NOT EXISTS margem_padrao_pct numeric DEFAULT NULL;
