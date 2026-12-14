-- 106: número sequencial da OS por oficina (só para exibição e busca; o id uuid segue sendo a única referência interna).
-- Plano: docs/backlog/TO DO/PLANO_NUMERO_OS.md. Aplicar em homologação primeiro; em produção só com OK explícito.
-- Rollback (no fim do arquivo, comentado).
BEGIN;

ALTER TABLE public.empresas
  ADD COLUMN IF NOT EXISTS proximo_numero_os integer NOT NULL DEFAULT 1;

ALTER TABLE public.ordens_servico ADD COLUMN IF NOT EXISTS numero integer;

-- Histórico: numera por empresa na ordem de abertura, continuando do maior número já gravado (reexecutável).
WITH ordem AS (
  SELECT o.id,
         coalesce(max(o.numero) OVER (PARTITION BY o.empresa_id), 0)
           + row_number() OVER (PARTITION BY o.empresa_id ORDER BY o.data_abertura, o.id) AS n
    FROM public.ordens_servico o
   WHERE o.numero IS NULL
)
UPDATE public.ordens_servico o SET numero = ordem.n FROM ordem WHERE ordem.id = o.id;

UPDATE public.empresas e
   SET proximo_numero_os = coalesce((SELECT max(o.numero) FROM public.ordens_servico o WHERE o.empresa_id = e.id), 0) + 1;

ALTER TABLE public.ordens_servico ALTER COLUMN numero SET NOT NULL;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ordens_servico_empresa_numero_key') THEN
    ALTER TABLE public.ordens_servico ADD CONSTRAINT ordens_servico_empresa_numero_key UNIQUE (empresa_id, numero);
  END IF;
END $$;

-- O UPDATE trava a linha da empresa: duas OS simultâneas (balcão + bot) recebem números distintos. Número enviado pelo cliente é ignorado.
CREATE OR REPLACE FUNCTION public.atribuir_numero_os() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = public
AS $$
BEGIN
  UPDATE public.empresas SET proximo_numero_os = proximo_numero_os + 1
   WHERE id = NEW.empresa_id
  RETURNING proximo_numero_os - 1 INTO NEW.numero;
  RETURN NEW;
END $$;

REVOKE ALL ON FUNCTION public.atribuir_numero_os() FROM PUBLIC, anon, authenticated;

DROP TRIGGER IF EXISTS trg_numero_os ON public.ordens_servico;
CREATE TRIGGER trg_numero_os BEFORE INSERT ON public.ordens_servico
  FOR EACH ROW EXECUTE FUNCTION public.atribuir_numero_os();

-- Busca: numero entra no fim da lista de colunas (CREATE OR REPLACE VIEW não aceita coluna nova no meio).
CREATE OR REPLACE VIEW public.os_busca WITH (security_invoker = true) AS
SELECT o.id, o.empresa_id, o.cliente_id, o.veiculo_id, o.km_atual, o.status, o.data_abertura,
       o.total_geral, o.descricao_problema,
       c.nome AS cliente_nome, c.telefone AS cliente_telefone,
       v.placa AS veiculo_placa, v.modelo AS veiculo_modelo,
       concat_ws(' ', c.nome, v.placa, v.modelo, o.id::text, o.descricao_problema) AS busca,
       regexp_replace(coalesce(v.placa, ''), '[^a-zA-Z0-9]', '', 'g') AS placa_limpa,
       o.numero
  FROM public.ordens_servico o
  LEFT JOIN public.clientes c ON c.id = o.cliente_id
  LEFT JOIN public.veiculos v ON v.id = o.veiculo_id;

REVOKE ALL ON public.os_busca FROM anon, authenticated;
GRANT SELECT ON public.os_busca TO service_role;

COMMIT;

-- Rollback:
--   BEGIN;
--   DROP TRIGGER IF EXISTS trg_numero_os ON public.ordens_servico;
--   DROP FUNCTION IF EXISTS public.atribuir_numero_os();
--   CREATE OR REPLACE VIEW public.os_busca ... (versão da 100_esquema_sp.sql, sem o.numero: exige DROP VIEW antes)
--   ALTER TABLE public.ordens_servico DROP CONSTRAINT ordens_servico_empresa_numero_key, DROP COLUMN numero;
--   ALTER TABLE public.empresas DROP COLUMN proximo_numero_os;
--   COMMIT;
