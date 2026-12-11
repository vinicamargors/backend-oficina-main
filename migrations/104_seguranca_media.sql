-- Migration 104: Segurança média (RLS de tabelas backend-only e RPCs atômicas)
-- Remove acesso direto via PostgREST às tabelas administrativas/RH/auditoria.

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['audit_logs','configuracoes_empresa','pontos_eletronicos','escalas_folgas'] LOOP
    IF to_regclass(format('public.%I', t)) IS NOT NULL THEN
      EXECUTE format('DROP POLICY IF EXISTS tenant_all ON public.%I', t);
      EXECUTE format('REVOKE ALL ON public.%I FROM anon, authenticated', t);
    END IF;
  END LOOP;
END $$;

-- RPC atômica para reservar vaga de usuário respeitando max_funcionarios (evita race TOCTOU)
CREATE OR REPLACE FUNCTION public.verificar_vaga_usuario_lock(p_empresa uuid, p_max integer)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_ativos integer;
BEGIN
  PERFORM 1 FROM public.empresas WHERE id = p_empresa FOR UPDATE;
  SELECT count(*)::integer INTO v_ativos
    FROM public.usuarios
   WHERE empresa_id = p_empresa AND ativo = true;
  RETURN v_ativos < p_max;
END;
$$;

REVOKE ALL ON FUNCTION public.verificar_vaga_usuario_lock(uuid, integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.verificar_vaga_usuario_lock(uuid, integer) TO service_role;

-- Unicidade de telefone não vazio entre usuários ativos de oficinas (evita colisão cross-tenant no Bot)
CREATE UNIQUE INDEX IF NOT EXISTS usuarios_telefone_uidx
  ON public.usuarios (telefone)
  WHERE ativo = true AND empresa_id IS NOT NULL AND telefone IS NOT NULL AND telefone <> '';
