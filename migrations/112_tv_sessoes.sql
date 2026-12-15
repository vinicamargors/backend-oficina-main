-- 112: Modo TV por pareamento. A TV abre /tv, recebe um código de 4 dígitos (vale 10 min) e um token secreto
-- (só o hash fica aqui); alguém logado digita o código e a sessão passa a pertencer à oficina. Revogar = revogado_em.
-- Aditiva; sem acesso para anon/authenticated (só o backend, via service_role). Rollback no fim.
BEGIN;

CREATE TABLE IF NOT EXISTS public.agenda_tv_sessoes (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  token_hash     text NOT NULL UNIQUE,
  codigo         text CHECK (codigo ~ '^[0-9]{4}$'),
  codigo_expira  timestamptz,
  empresa_id     uuid REFERENCES public.empresas(id) ON DELETE CASCADE,
  pareado_por    uuid REFERENCES public.usuarios(id) ON DELETE SET NULL,
  pareado_em     timestamptz,
  ultimo_acesso  timestamptz,
  revogado_em    timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS agenda_tv_sessoes_codigo_idx ON public.agenda_tv_sessoes (codigo) WHERE empresa_id IS NULL;
CREATE INDEX IF NOT EXISTS agenda_tv_sessoes_empresa_idx ON public.agenda_tv_sessoes (empresa_id) WHERE revogado_em IS NULL;

ALTER TABLE public.agenda_tv_sessoes ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.agenda_tv_sessoes FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.agenda_tv_sessoes TO service_role;

COMMIT;

-- ROLLBACK: DROP TABLE IF EXISTS public.agenda_tv_sessoes;
