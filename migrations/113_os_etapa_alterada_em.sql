-- 113: tempo na etapa. ordens_servico.etapa_alterada_em guarda quando a OS entrou na etapa (status) atual;
-- o Radar e a TV mostram "parada há X em <etapa>" a partir dela. Histórico de etapa não existe, então as
-- OS que já existem recebem updated_at (a melhor aproximação). Aditiva. Rollback no fim.
-- O backfill roda com os gatilhos de usuário desligados: senão cada OS ganharia um registro de auditoria
-- (trg_audit) e um updated_at novo, que é justamente o dado que estamos aproveitando.
BEGIN;

ALTER TABLE public.ordens_servico ADD COLUMN IF NOT EXISTS etapa_alterada_em timestamptz;

ALTER TABLE public.ordens_servico DISABLE TRIGGER USER;
UPDATE public.ordens_servico
   SET etapa_alterada_em = COALESCE(updated_at, data_abertura, now())
 WHERE etapa_alterada_em IS NULL;
ALTER TABLE public.ordens_servico ENABLE TRIGGER USER;

ALTER TABLE public.ordens_servico ALTER COLUMN etapa_alterada_em SET DEFAULT now();
ALTER TABLE public.ordens_servico ALTER COLUMN etapa_alterada_em SET NOT NULL;

CREATE OR REPLACE FUNCTION public.marcar_etapa_alterada() RETURNS trigger
  LANGUAGE plpgsql
  SET search_path = public
  AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    NEW.etapa_alterada_em := now();
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS trg_etapa_alterada ON public.ordens_servico;
CREATE TRIGGER trg_etapa_alterada BEFORE UPDATE OF status ON public.ordens_servico
  FOR EACH ROW EXECUTE FUNCTION public.marcar_etapa_alterada();

-- Busca do Radar: as colunas novas (etapa_alterada_em e o mecânico, para a visão por mecânico) entram no fim (CREATE OR REPLACE VIEW não aceita coluna nova no meio).
CREATE OR REPLACE VIEW public.os_busca WITH (security_invoker = true) AS
SELECT o.id, o.empresa_id, o.cliente_id, o.veiculo_id, o.km_atual, o.status, o.data_abertura,
       o.total_geral, o.descricao_problema,
       c.nome AS cliente_nome, c.telefone AS cliente_telefone,
       v.placa AS veiculo_placa, v.modelo AS veiculo_modelo,
       concat_ws(' ', c.nome, v.placa, v.modelo, o.id::text, o.descricao_problema) AS busca,
       regexp_replace(coalesce(v.placa, ''), '[^a-zA-Z0-9]', '', 'g') AS placa_limpa,
       o.numero,
       o.etapa_alterada_em,
       o.mecanico_responsavel_id
  FROM public.ordens_servico o
  LEFT JOIN public.clientes c ON c.id = o.cliente_id
  LEFT JOIN public.veiculos v ON v.id = o.veiculo_id;

REVOKE ALL ON public.os_busca FROM anon, authenticated;
GRANT SELECT ON public.os_busca TO service_role;

COMMIT;

-- Rollback:
--   BEGIN;
--   DROP TRIGGER IF EXISTS trg_etapa_alterada ON public.ordens_servico;
--   DROP FUNCTION IF EXISTS public.marcar_etapa_alterada();
--   (recriar os_busca como na 106, sem o.etapa_alterada_em: exige DROP VIEW antes)
--   ALTER TABLE public.ordens_servico DROP COLUMN etapa_alterada_em;
--   COMMIT;
