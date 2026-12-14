-- 109: convites de equipe por link aleatório (uso único, 72 h). O token nunca é guardado: só o hash SHA-256.
-- Aditiva; sem acesso para anon/authenticated (só o backend, via service_role). Rollback no fim.
BEGIN;

CREATE TABLE IF NOT EXISTS public.convites_equipe (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_id  uuid NOT NULL REFERENCES public.empresas(id) ON DELETE CASCADE,
  token_hash  text NOT NULL UNIQUE,
  cargo       text NOT NULL CHECK (cargo IN ('DONO','MECANICO','ATENDENTE','FINANCEIRO')),
  nome        text NOT NULL,
  email       text,
  telefone    text,
  criado_por  uuid,
  criado_em   timestamptz NOT NULL DEFAULT now(),
  expira_em   timestamptz NOT NULL,
  usado_em    timestamptz
);
CREATE INDEX IF NOT EXISTS convites_equipe_empresa_idx ON public.convites_equipe (empresa_id, criado_em DESC);

ALTER TABLE public.convites_equipe ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.convites_equipe FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.convites_equipe TO service_role;

COMMIT;

-- ROLLBACK: DROP TABLE IF EXISTS public.convites_equipe;
