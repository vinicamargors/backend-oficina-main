-- Backoffice (admin.mecanify.com.br): equipe interna, auditoria imutável e leituras agregadas. Só aditiva.
-- Tudo aqui é exclusivo do service_role (Worker do admin e API); anon/authenticated não enxergam nada.
BEGIN;

-- 1. Equipe interna ----------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.admin_equipe (
  user_id    uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
  email      text NOT NULL UNIQUE,
  nome       text NOT NULL,
  perfil     text NOT NULL CHECK (perfil IN ('SUPER_ADMIN', 'FINANCEIRO', 'SUPORTE', 'COMERCIAL')),
  ativo      boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Quem já é master ativo tem hoje o mesmo poder: entra como SUPER_ADMIN.
INSERT INTO public.admin_equipe (user_id, email, nome, perfil)
SELECT u.id, lower(u.email), u.nome, 'SUPER_ADMIN'
  FROM public.usuarios u JOIN auth.users a ON a.id = u.id
 WHERE u.cargo = 'master' AND u.ativo
ON CONFLICT DO NOTHING;

-- 2. Auditoria (só INSERT e SELECT) --------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.admin_audit_logs (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  admin_user_id uuid NOT NULL,
  admin_email   text NOT NULL,
  admin_perfil  text NOT NULL,
  acao          text NOT NULL,
  alvo_tipo     text,
  alvo_id       text,
  detalhes      jsonb NOT NULL DEFAULT '{}'::jsonb,
  ip_origem     text,
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_admin_audit_data ON public.admin_audit_logs (created_at DESC);

CREATE OR REPLACE FUNCTION public.admin_audit_imutavel() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  RAISE EXCEPTION 'admin_audit_logs é imutável';
END $$;
DROP TRIGGER IF EXISTS trg_admin_audit_imutavel ON public.admin_audit_logs;
CREATE TRIGGER trg_admin_audit_imutavel BEFORE UPDATE OR DELETE ON public.admin_audit_logs
  FOR EACH ROW EXECUTE FUNCTION public.admin_audit_imutavel();
DROP TRIGGER IF EXISTS trg_admin_audit_sem_truncate ON public.admin_audit_logs;
CREATE TRIGGER trg_admin_audit_sem_truncate BEFORE TRUNCATE ON public.admin_audit_logs
  FOR EACH STATEMENT EXECUTE FUNCTION public.admin_audit_imutavel();

ALTER TABLE public.admin_equipe ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.admin_audit_logs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.admin_equipe, public.admin_audit_logs FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT, UPDATE ON public.admin_equipe TO service_role;
GRANT SELECT, INSERT ON public.admin_audit_logs TO service_role;

-- 3. Uso por oficina no mês (fuso de Brasília) ---------------------------------------------------------------
-- shortcut: subconsulta por oficina; trocar por agregados em JOIN se passar de algumas centenas de oficinas.
CREATE OR REPLACE FUNCTION public.admin_uso_empresas(p_mes date DEFAULT NULL)
RETURNS TABLE (
  empresa_id uuid, nome text, cnpj text, email text, telefone text, ativo boolean, empresa_teste boolean, criada_em timestamptz,
  plano_slug text, plano_nome text, status text, status_efetivo text, ciclo text, valor numeric, mrr numeric, fim date,
  cancelamento_agendado boolean, limites_override jsonb,
  os_mes bigint, max_os_mes int, notas_mes bigint, max_notas_mes int, funcionarios bigint, max_funcionarios int,
  ia_chamadas bigint, ia_tokens bigint, ultima_os timestamptz, itens_estoque bigint
)
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = public AS $$
  WITH m AS (
    SELECT (ini::timestamp AT TIME ZONE 'America/Sao_Paulo') AS de,
           ((ini + interval '1 month')::timestamp AT TIME ZONE 'America/Sao_Paulo') AS ate,
           (now() AT TIME ZONE 'America/Sao_Paulo')::date AS hoje
      FROM (SELECT date_trunc('month', COALESCE(p_mes, (now() AT TIME ZONE 'America/Sao_Paulo')::date))::date AS ini) x
  ), a AS (
    SELECT s.*, p.slug AS p_slug, p.nome AS p_nome,
           -- a chave presente no override vale mesmo quando é null (= sem limite)
           CASE WHEN s.limites_override ? 'max_os_mes' THEN (s.limites_override->>'max_os_mes')::int ELSE p.max_os_mes END AS l_os,
           CASE WHEN s.limites_override ? 'max_notas_mes' THEN (s.limites_override->>'max_notas_mes')::int ELSE p.max_notas_mes END AS l_notas,
           CASE WHEN s.limites_override ? 'max_funcionarios' THEN (s.limites_override->>'max_funcionarios')::int ELSE p.max_funcionarios END AS l_func
      FROM public.assinaturas s
      LEFT JOIN public.planos p ON p.id = s.plano_id OR (s.plano_id IS NULL AND p.slug = s.plano)
  )
  SELECT e.id, e.nome_fantasia, e.cnpj, e.email, e.telefone, e.ativo, e.empresa_teste, e.created_at,
         COALESCE(a.p_slug, a.plano), COALESCE(a.p_nome, a.plano), a.status,
         CASE WHEN a.status = 'TESTE' AND a.fim < m.hoje THEN 'ATRASADA' ELSE a.status END,
         a.ciclo, a.valor_mensal,
         -- no ciclo ANUAL, `valor_mensal` guarda o valor do ano inteiro
         CASE WHEN a.status = 'ATIVA' AND NOT e.empresa_teste
              THEN round(COALESCE(a.valor_mensal, 0) / CASE WHEN a.ciclo = 'ANUAL' THEN 12 ELSE 1 END, 2) ELSE 0 END,
         a.fim, a.cancelamento_agendado, a.limites_override,
         (SELECT count(*) FROM public.ordens_servico o WHERE o.empresa_id = e.id AND o.data_abertura >= m.de AND o.data_abertura < m.ate),
         a.l_os,
         (SELECT count(*) FROM public.notas_fiscais n WHERE n.empresa_id = e.id AND n.status = 'AUTORIZADA' AND n.autorizada_em >= m.de AND n.autorizada_em < m.ate),
         a.l_notas,
         (SELECT count(*) FROM public.usuarios u WHERE u.empresa_id = e.id AND u.ativo),
         a.l_func,
         (SELECT count(*) FROM public.bot_consumo_ia b WHERE b.empresa_id = e.id AND b.created_at >= m.de AND b.created_at < m.ate),
         (SELECT COALESCE(sum(COALESCE(b.tokens_entrada, 0) + COALESCE(b.tokens_saida, 0)), 0) FROM public.bot_consumo_ia b
           WHERE b.empresa_id = e.id AND b.created_at >= m.de AND b.created_at < m.ate),
         (SELECT max(o.data_abertura) FROM public.ordens_servico o WHERE o.empresa_id = e.id),
         (SELECT count(*) FROM public.estoque s WHERE s.empresa_id = e.id)
    FROM public.empresas e CROSS JOIN m LEFT JOIN a ON a.empresa_id = e.id
   ORDER BY e.empresa_teste, e.nome_fantasia
$$;

-- 4. Telemetria do banco -------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.admin_db_telemetria() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT jsonb_build_object(
    'tamanho_bytes', pg_catalog.pg_database_size(pg_catalog.current_database()),
    'conexoes_ativas', (SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE state = 'active'),
    'conexoes_ociosas', (SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE state = 'idle'),
    'conexoes_max', pg_catalog.current_setting('max_connections')::int,
    'cache_hit_pct', (SELECT round(100.0 * sum(blks_hit) / NULLIF(sum(blks_hit) + sum(blks_read), 0), 2) FROM pg_catalog.pg_stat_database),
    'tabelas', (SELECT jsonb_agg(t) FROM (
      SELECT relname AS tabela, pg_catalog.pg_total_relation_size(relid) AS bytes, n_live_tup AS linhas
        FROM pg_catalog.pg_stat_user_tables WHERE schemaname = 'public'
       ORDER BY pg_catalog.pg_total_relation_size(relid) DESC LIMIT 16) t),
    'lentas', (SELECT jsonb_agg(q) FROM (
      SELECT left(s.query, 300) AS query, s.calls AS chamadas, round(s.mean_exec_time::numeric, 1) AS media_ms, round(s.total_exec_time::numeric) AS total_ms
        FROM extensions.pg_stat_statements s
       WHERE s.calls >= 5 AND s.dbid = (SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database())
       ORDER BY s.mean_exec_time DESC LIMIT 10) q)
  )
$$;

-- 5. Console SQL somente leitura -----------------------------------------------------------------------------
-- A proteção é o papel: `admin_leitura` só tem SELECT nas tabelas do public. Mesmo que a consulta escape do
-- subselect, ela roda sem permissão de escrita, numa função STABLE (o Postgres recusa comando que grava) e em
-- transação READ ONLY. Auth, Vault e a senha dos usuários ficam fora do alcance.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'admin_leitura') THEN
    CREATE ROLE admin_leitura NOLOGIN NOINHERIT BYPASSRLS;
  END IF;
END $$;
GRANT USAGE ON SCHEMA public TO admin_leitura;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO admin_leitura;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO admin_leitura;

CREATE OR REPLACE FUNCTION public.admin_sql_leitura(p_sql text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = public SET statement_timeout = '5s' AS $$
DECLARE
  v jsonb;
BEGIN
  PERFORM set_config('transaction_read_only', 'on', true);  -- não dá para desligar depois da primeira consulta
  -- json (não jsonb) nas linhas preserva a ordem das colunas; o texto vai como string para o jsonb não reordenar.
  EXECUTE 'SELECT coalesce(jsonb_agg(row_to_json(_q)::text), ''[]''::jsonb) FROM (SELECT * FROM (' || p_sql || E'\n) _s LIMIT 101) _q' INTO v;
  RETURN v;
END $$;

-- Trocar o dono exige ser membro do papel e que ele possa criar no schema: concede só durante a troca.
GRANT admin_leitura TO CURRENT_USER;
GRANT CREATE ON SCHEMA public TO admin_leitura;
ALTER FUNCTION public.admin_sql_leitura(text) OWNER TO admin_leitura;
REVOKE CREATE ON SCHEMA public FROM admin_leitura;

-- 6. Permissões das funções ----------------------------------------------------------------------------------
REVOKE ALL ON FUNCTION public.admin_audit_imutavel(), public.admin_uso_empresas(date), public.admin_db_telemetria(), public.admin_sql_leitura(text)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_uso_empresas(date), public.admin_db_telemetria(), public.admin_sql_leitura(text) TO service_role;

COMMIT;

-- ROLLBACK:
--   DROP FUNCTION IF EXISTS public.admin_sql_leitura(text), public.admin_db_telemetria(), public.admin_uso_empresas(date);
--   DROP TABLE IF EXISTS public.admin_audit_logs, public.admin_equipe; DROP FUNCTION IF EXISTS public.admin_audit_imutavel();
--   ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE SELECT ON TABLES FROM admin_leitura;
--   DROP OWNED BY admin_leitura; DROP ROLE IF EXISTS admin_leitura;
