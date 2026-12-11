-- Migration 103: Correções de segurança de criticidade ALTA
-- 1. Garante que helpers RLS (quando presentes) bloqueiem usuários de empresas desativadas (empresas.ativo = false).
-- 2. Garante unicidade de CNPJ normalizado (somente dígitos) entre empresas não nulas.

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = 'public' AND p.proname = 'minha_empresa'
  ) THEN
    EXECUTE $fn$
      CREATE OR REPLACE FUNCTION public.minha_empresa() RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public
        AS $body$
          SELECT u.empresa_id
            FROM public.usuarios u
            JOIN public.empresas e ON e.id = u.empresa_id
           WHERE u.id = auth.uid() AND u.ativo AND e.ativo
        $body$;
    $fn$;
  END IF;

  IF EXISTS (
    SELECT 1 FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = 'public' AND p.proname = 'meu_cargo'
  ) THEN
    EXECUTE $fn$
      CREATE OR REPLACE FUNCTION public.meu_cargo() RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public
        AS $body$
          SELECT u.cargo::text
            FROM public.usuarios u
            JOIN public.empresas e ON e.id = u.empresa_id
           WHERE u.id = auth.uid() AND u.ativo AND e.ativo
        $body$;
    $fn$;
  END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS empresas_cnpj_digitos_uidx
  ON public.empresas (regexp_replace(cnpj, '\D', '', 'g'))
  WHERE cnpj IS NOT NULL AND regexp_replace(cnpj, '\D', '', 'g') <> '';
