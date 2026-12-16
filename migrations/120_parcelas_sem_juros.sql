-- Parcelas sem juros (oficina paga a taxa) x com juros (cliente paga a taxa). Só aditiva.
BEGIN;

-- Até quantas parcelas a oficina oferece sem juros. Padrão 12 = comportamento anterior (oficina sempre paga a taxa).
ALTER TABLE public.configuracoes_empresa
  ADD COLUMN IF NOT EXISTS parcelas_sem_juros integer NOT NULL DEFAULT 12 CHECK (parcelas_sem_juros BETWEEN 0 AND 12);

-- true = a taxa foi repassada ao cliente (pagou com juros): não sai do lucro.
ALTER TABLE public.ordens_servico
  ADD COLUMN IF NOT EXISTS taxa_paga_pelo_cliente boolean NOT NULL DEFAULT false;

COMMIT;
